"""Cotação de compra de uma OS: lista de materiais, preços de vários fornecedores, matriz com o menor preço de cada
item e geração dos pedidos de compra (um por fornecedor vencedor), todos ligados à OS."""
import re
from decimal import ROUND_HALF_UP, Decimal

from erp.models import Cotacao, CotacaoFornecedor, CotacaoItem, CotacaoPreco, Produto, db, proximo_numero
from erp.services import almox, compras, correspondencia
from erp.util import CEM, CENTAVO, MILESIMO, ZERO, ler_prazos, numero

STATUS = {"aberta": "Aberta", "fechada": "Pedidos gerados", "cancelada": "Cancelada"}


class ErroCotacao(Exception):
    pass


def nova(o, autor=""):
    almox.exigir_aberta(o)
    c = Cotacao(numero=proximo_numero("cotacao"), os_id=o.id, autor=(autor or "")[:120])
    db.session.add(c)
    db.session.flush()
    almox.registrar(o, "cotacao", f"Cotação #{c.numero} aberta", autor)
    return c


def incluir(c, p, quantidade):
    item = next((i for i in c.itens if i.produto is p or (p.id and i.produto_id == p.id)), None)
    if item:
        item.quantidade = Decimal(item.quantidade) + Decimal(quantidade)
    else:
        item = CotacaoItem(produto=p, quantidade=Decimal(quantidade))
        c.itens.append(item)
    return item


LINHA = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(?:x\s+|un\s+|unid\s+|pc\s+|p[çc]s?\s+|m\s+|kg\s+)?(.+)$",
                   re.IGNORECASE)


def ler_lista(c, texto):
    """Lista colada (planilha de orçamento, e-mail): uma linha por item, "quantidade descrição" ou
    "descrição ; quantidade". Liga cada linha ao produto pela descrição técnica. Devolve (incluídos, não achados)."""
    produtos = Produto.query.filter(Produto.ativo.is_(True)).all()
    incluidos, faltando = 0, []
    for linha in (texto or "").splitlines()[:300]:
        linha = linha.strip().strip(";\t")
        if not linha:
            continue
        partes = re.split(r"[;\t]", linha)
        if len(partes) >= 2 and re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*", partes[-1]):
            desc, qtd = " ".join(partes[:-1]), partes[-1]
        else:
            m = LINHA.match(linha)
            if not m:
                faltando.append(linha)
                continue
            qtd, desc = m.group(1), m.group(2)
        try:
            q = numero(qtd, MILESIMO)
        except ValueError:
            faltando.append(linha)
            continue
        cands = correspondencia.candidatos(desc, produtos=produtos)
        p = correspondencia.automatico(cands) or (cands[0][0] if cands and cands[0][1] >= 0.6 else None)
        if not p or q <= 0:
            faltando.append(linha)
            continue
        incluir(c, p, q)
        incluidos += 1
    return incluidos, faltando


def adicionar_fornecedor(c, f):
    if any(x.fornecedor_id == f.id for x in c.fornecedores):
        return None
    x = CotacaoFornecedor(fornecedor=f)
    c.fornecedores.append(x)
    # já traz o último preço conhecido deste fornecedor (cadastro do produto), para comparar
    db.session.flush()
    for i in c.itens:
        link = next((l for l in i.produto.custos if l.fornecedor_id == f.id), None)
        if link and not any(pr.fornecedor_id == f.id for pr in i.precos):
            i.precos.append(CotacaoPreco(fornecedor_id=f.id, preco=link.preco_compra, ipi_pct=link.ipi_pct))
    return x


def salvar(c, f):
    """Grava preços, IPI, frete, condição, prazo e a escolha de cada item. Devolve erro ou None."""
    try:
        for i in list(c.itens):
            q = numero(f.get(f"qtd_{i.id}"), MILESIMO, Decimal(i.quantidade))
            if q <= 0:
                c.itens.remove(i)
                continue
            i.quantidade = q
            for x in c.fornecedores:
                texto = (f.get(f"preco_{i.id}_{x.fornecedor_id}") or "").strip()
                atual = next((pr for pr in i.precos if pr.fornecedor_id == x.fornecedor_id), None)
                if not texto:
                    if atual:
                        i.precos.remove(atual)
                    continue
                preco = numero(texto, Decimal("0.0001"))
                ipi = numero(f.get(f"ipi_{i.id}_{x.fornecedor_id}"), CENTAVO, ZERO)
                if not (0 < preco < 100_000_000 and 0 <= ipi <= 100):
                    raise ValueError
                if atual:
                    if (Decimal(atual.preco), Decimal(atual.ipi_pct)) != (preco, ipi):
                        atual.origem = ""  # mudou aqui: deixa de ser o que o fornecedor/IA mandou
                    atual.preco, atual.ipi_pct = preco, ipi
                else:
                    i.precos.append(CotacaoPreco(fornecedor_id=x.fornecedor_id, preco=preco, ipi_pct=ipi))
            esc = f.get(f"escolha_{i.id}", type=int)
            i.escolhido_id = esc if esc and any(x.fornecedor_id == esc for x in c.fornecedores) else None
        for x in c.fornecedores:
            x.frete = numero(f.get(f"frete_{x.fornecedor_id}"), CENTAVO, ZERO)
            x.condicao = "/".join(map(str, ler_prazos(f.get(f"condicao_{x.fornecedor_id}"))))
            prazo = (f.get(f"prazo_{x.fornecedor_id}") or "").strip()
            x.prazo_entrega = int(prazo) if prazo else None
        c.observacoes = (f.get("observacoes") or c.observacoes or "").strip()[:4000]
    except (ValueError, ArithmeticError):
        return "Confira os preços (por unidade do estoque), IPI %, frete, condição (30/60) e prazo (dias)."
    return None


def matriz(c):
    forn = [x.fornecedor for x in c.fornecedores]
    linhas = []
    tot = {f.id: {"itens": ZERO, "cotados": 0} for f in forn}
    melhor_total = ZERO
    for i in c.itens:
        q = Decimal(i.quantidade)
        precos = {}
        for pr in i.precos:
            total = (Decimal(pr.preco) * q * (CEM + Decimal(pr.ipi_pct)) / CEM).quantize(CENTAVO, ROUND_HALF_UP)
            precos[pr.fornecedor_id] = {"preco": Decimal(pr.preco), "ipi": Decimal(pr.ipi_pct), "total": total,
                                        "origem": pr.origem or "", "obs": pr.obs or ""}
            if pr.fornecedor_id in tot:
                tot[pr.fornecedor_id]["itens"] += total
                tot[pr.fornecedor_id]["cotados"] += 1
        validos = {k: v for k, v in precos.items() if k in tot}
        menor = min(validos, key=lambda k: validos[k]["total"]) if validos else None
        escolhido = i.escolhido_id if i.escolhido_id in validos else menor
        if menor:
            melhor_total += validos[menor]["total"]
        valores = [v["total"] for v in validos.values()]
        linhas.append({"i": i, "precos": precos, "menor": menor, "escolhido": escolhido,
                       "diferenca": (max(valores) - min(valores)) if len(valores) > 1 else ZERO})
    for x in c.fornecedores:
        tot[x.fornecedor_id]["frete"] = Decimal(x.frete or 0)
        tot[x.fornecedor_id]["total"] = tot[x.fornecedor_id]["itens"] + Decimal(x.frete or 0)
        tot[x.fornecedor_id]["completo"] = tot[x.fornecedor_id]["cotados"] == len(c.itens)
    vencedores = {l["escolhido"] for l in linhas if l["escolhido"]}
    escolhido_total = sum((l["precos"][l["escolhido"]]["total"] for l in linhas if l["escolhido"]), ZERO) + \
        sum((Decimal(x.frete or 0) for x in c.fornecedores if x.fornecedor_id in vencedores), ZERO)
    completos = [x for x in c.fornecedores if tot[x.fornecedor_id]["completo"]]
    um_so = min(completos, key=lambda x: tot[x.fornecedor_id]["total"]) if completos else None
    return {"fornecedores": forn, "linhas": linhas, "totais": tot, "escolhido_total": escolhido_total,
            "melhor_itens": melhor_total, "um_so": um_so, "sem_preco": [l for l in linhas if not l["escolhido"]]}


def gerar_pedidos(c, autor=""):
    """Um pedido de compra (rascunho) por fornecedor escolhido, com os preços da cotação, ligado à OS."""
    if c.status != "aberta":
        raise ErroCotacao("Esta cotação já foi fechada.")
    almox.exigir_aberta(c.os)
    m = matriz(c)
    if m["sem_preco"]:
        raise ErroCotacao("Há itens sem nenhum preço: " + ", ".join(l["i"].produto.nome_tecnico
                                                                     for l in m["sem_preco"][:5]) + ".")
    grupos = {}
    for l in m["linhas"]:
        grupos.setdefault(l["escolhido"], []).append(l)
    pedidos = []
    for fid, linhas in grupos.items():
        x = next(x for x in c.fornecedores if x.fornecedor_id == fid)
        pedido = compras.nova(x.fornecedor, autor=autor, os=c.os)
        for l in linhas:
            item = compras.incluir(pedido, l["i"].produto, l["i"].quantidade)
            item.preco, item.ipi_pct, item.st_pct = l["precos"][fid]["preco"], l["precos"][fid]["ipi"], ZERO
        pedido.frete, pedido.condicao = Decimal(x.frete or 0), x.condicao or ""
        pedido.observacoes = f"Gerado da cotação #{c.numero} (OS {c.os.numero})."
        x.compra_id = pedido.id
        pedidos.append(pedido)
    c.status = "fechada"
    almox.registrar(c.os, "cotacao", f"Cotação #{c.numero} fechada: {len(pedidos)} pedido(s) gerado(s)", autor)
    return pedidos


def texto_pedido_de_preco(c, x):
    """Mensagem para pedir preço ao fornecedor (WhatsApp/e-mail)."""
    linhas = [f"Solicitação de cotação #{c.numero}", "", "Por favor, cotar:"]
    for i in c.itens:
        p = i.produto
        linhas.append(f"- {Decimal(i.quantidade).normalize():f} {p.unidade} · {p.nome_tecnico}"
                      + (f" ({p.norma})" if p.norma and p.norma not in p.nome_tecnico else ""))
    linhas += ["", "Informar preço por unidade, IPI, frete, condição de pagamento e prazo de entrega."]
    return "\n".join(linhas)


def texto_para_ia(c):
    m = matriz(c)
    nomes = {f.id: f.nome for f in m["fornecedores"]}
    linhas = [f"Cotação #{c.numero} da OS {c.os.numero} ({c.os.descricao})", "Fornecedores:"]
    for x in c.fornecedores:
        linhas.append(f"- {x.fornecedor.nome}: frete R$ {Decimal(x.frete or 0):.2f}, pagamento "
                      f"{x.condicao or 'à vista'}, entrega {x.prazo_entrega if x.prazo_entrega is not None else '?'} dias")
    linhas.append("Itens (preço por unidade do estoque; total já com IPI):")
    for l in m["linhas"]:
        i = l["i"]
        ofertas = "; ".join(f"{nomes.get(fid, fid)} R$ {v['preco']:.4f}/{i.produto.unidade} IPI {v['ipi']}% total "
                            f"R$ {v['total']:.2f}" for fid, v in l["precos"].items() if fid in nomes) or "sem preço"
        linhas.append(f"- {Decimal(i.quantidade).normalize():f} {i.produto.unidade} {i.produto.nome_tecnico}: {ofertas}")
    return "\n".join(linhas)


def do_orcamento(o, autor="", so_falta=True):
    """Cotação de compra a partir das linhas de material do orçamento da OS.

    Linha ligada a produto entra direto; sem produto, o sistema tenta achar pela descrição (como na lista colada).
    Com so_falta, compra só o que falta: a quantidade orçada menos o que está disponível no estoque para esta OS.
    Devolve (cotação, incluídos, avisos). Levanta ErroCotacao se nada entrar."""
    from erp.services import almox as svc_almox
    linhas = [i for i in o.orcamento if i.grupo == "material" and Decimal(i.quantidade) > 0]
    if not linhas:
        raise ErroCotacao("O orçamento desta OS não tem linhas de material.")
    produtos = Produto.query.filter(Produto.ativo.is_(True)).all()
    pedir, avisos = {}, []
    for i in linhas:
        p = i.produto
        if p is None:
            cands = correspondencia.candidatos(i.descricao, produtos=produtos)
            p = correspondencia.automatico(cands) or (cands[0][0] if cands and cands[0][1] >= 0.6 else None)
            if p is None:
                avisos.append(f"\"{i.descricao}\": sem produto no cadastro (escolha o produto na linha do orçamento).")
                continue
        pedir[p] = pedir.get(p, Decimal(0)) + Decimal(i.quantidade)
    itens = []
    for p, q in pedir.items():
        if so_falta:
            livre = max(svc_almox.disponivel(p, o), Decimal(0))
            if livre >= q:
                avisos.append(f"{p.nome_tecnico}: o estoque disponível ({livre.normalize():f} {p.unidade}) já cobre.")
                continue
            q = q - livre
        itens.append((p, q))
    if not itens:
        raise ErroCotacao("Nada a comprar: " + " ".join(avisos) if avisos else "Nada a comprar.")
    c = nova(o, autor)
    for p, q in itens:
        incluir(c, p, q)
    svc_almox.registrar(o, "cotacao", f"Cotação #{c.numero} gerada do orçamento ({len(itens)} item(ns))", autor)
    return c, len(itens), avisos
