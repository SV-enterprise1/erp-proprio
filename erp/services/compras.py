"""Compras: sugestão de reposição, pedido ao fornecedor e recebimento (estoque, custo médio e contas a pagar)."""
import math
from datetime import timedelta
from decimal import Decimal

from erp.models import (Compra, CompraItem, Lancamento, Produto, ProdutoFornecedor, Venda, VendaItem, agora_utc, db,
                        proximo_numero)
from erp.services import estoque
from erp.util import CEM, CENTAVO, ZERO, hoje, ler_prazos, numero, parcelas

STATUS = {"rascunho": "Rascunho", "enviada": "Enviada ao fornecedor", "recebida": "Recebida", "cancelada": "Cancelada"}
ABERTAS = ("rascunho", "enviada")
DIAS_VENDAS = 90


def vendas_por_mes(dias=DIAS_VENDAS):
    """Consumo médio por mês: vendas e saídas para OS (menos cancelamentos e devoluções), pelo kardex."""
    from erp.models import MovimentoEstoque
    desde = agora_utc() - timedelta(days=dias)
    linhas = (db.session.query(MovimentoEstoque.produto_id, db.func.sum(MovimentoEstoque.quantidade))
              .filter(MovimentoEstoque.tipo.in_(("venda", "cancelamento", "retirada", "devolucao_os")),
                      MovimentoEstoque.quando >= desde)
              .group_by(MovimentoEstoque.produto_id).all())
    return {pid: max(-Decimal(q or 0), ZERO) * 30 / dias for pid, q in linhas}


def em_compra():
    linhas = (db.session.query(CompraItem.produto_id, db.func.sum(CompraItem.quantidade))
              .join(Compra, Compra.id == CompraItem.compra_id).filter(Compra.status.in_(ABERTAS))
              .group_by(CompraItem.produto_id).all())
    return {pid: Decimal(n or 0) for pid, n in linhas}


def fornecedor_principal(p):
    fonte = next((c for c in p.custos if c.principal), None) or (p.custos[0] if p.custos else None)
    return fonte


def sugestao(cobertura_meses=1):
    """{fornecedor (ou None): [linhas]}: o que repor para cobrir o mínimo + `cobertura_meses` de vendas."""
    vendas, pedidos = vendas_por_mes(), em_compra()
    grupos = {}
    for p in Produto.query.filter(Produto.ativo.is_(True)).order_by(Produto.nome).all():
        mensal = vendas.get(p.id, ZERO)
        alvo = Decimal(p.estoque_minimo or 0) + mensal * Decimal(cobertura_meses)
        falta = alvo - Decimal(p.estoque) - pedidos.get(p.id, ZERO)
        if falta <= 0 or (not mensal and not p.estoque_minimo):
            continue
        fonte = fornecedor_principal(p)
        grupos.setdefault(fonte.fornecedor if fonte else None, []).append(
            {"p": p, "mensal": mensal, "em_compra": pedidos.get(p.id, ZERO), "sugerido": Decimal(math.ceil(falta)),
             "preco": Decimal(fonte.preco_compra) if fonte else None})
    return grupos


def nova(fornecedor, itens=(), autor="", os=None):
    """Pedido de compra. Pelas telas, `os` é obrigatória: todo material comprado fica ligado a uma OS."""
    c = Compra(numero=proximo_numero("compra"), fornecedor=fornecedor, status="rascunho", autor=(autor or "")[:120],
               os_id=os.id if os else None)
    db.session.add(c)
    db.session.flush()
    for p, q in itens:
        incluir(c, p, q)
    if os is not None:
        from erp.services import almox
        almox.registrar(os, "compra", f"Pedido de compra #{c.numero} · {fornecedor.nome}", autor)
    return c


def incluir(c, p, quantidade):
    item = next((i for i in c.itens if i.produto_id == p.id), None)
    if item:
        item.quantidade = Decimal(item.quantidade) + Decimal(quantidade)
        return item
    link = next((x for x in p.custos if x.fornecedor_id == c.fornecedor_id), None)
    if link:
        preco, ipi, st = Decimal(link.preco_compra), Decimal(link.ipi_pct), Decimal(link.st_pct)
    else:
        preco, ipi, st = Decimal(p.custo_medio or 0), ZERO, ZERO
    item = CompraItem(produto=p, quantidade=Decimal(quantidade), preco=preco, ipi_pct=ipi, st_pct=st)
    c.itens.append(item)
    return item


def totais(c, recebido=False):
    produtos = impostos = ZERO
    for i in c.itens:
        q = Decimal(i.recebido or 0) if recebido else Decimal(i.quantidade)
        base = Decimal(i.preco) * q
        produtos += base
        impostos += base * (Decimal(i.ipi_pct or 0) + Decimal(i.st_pct or 0)) / CEM
    frete = Decimal(c.frete or 0)
    return {"produtos": produtos.quantize(CENTAVO), "impostos": impostos.quantize(CENTAVO), "frete": frete,
            "total": (produtos + impostos + frete).quantize(CENTAVO)}


def ler_rascunho(c, f):
    """Grava itens, frete, condição, previsão e observações. Devolve erro ou None."""
    from erp.util import data
    try:
        for i in list(c.itens):
            q = numero(f.get(f"qtd_{i.id}"), padrao=Decimal(i.quantidade))
            preco = numero(f.get(f"preco_{i.id}"), Decimal("0.0001"), Decimal(i.preco))
            ipi = numero(f.get(f"ipi_{i.id}"), CENTAVO, Decimal(i.ipi_pct))
            st = numero(f.get(f"st_{i.id}"), CENTAVO, Decimal(i.st_pct))
            if not (0 <= q < 10_000_000 and 0 <= preco < 100_000_000 and 0 <= ipi <= 100 and 0 <= st <= 100):
                raise ValueError
            if q == 0:
                c.itens.remove(i)
                continue
            i.quantidade, i.preco, i.ipi_pct, i.st_pct = q, preco, ipi, st
        frete = numero(f.get("frete"), CENTAVO, ZERO)
        dias = ler_prazos(f.get("condicao"))
        previsao = data(f.get("previsao"))
    except (ValueError, ArithmeticError):
        return "Confira quantidades, preços, IPI/ST (%), frete, condição (ex.: 30/60) e previsão."
    if frete < 0:
        return "Frete inválido."
    c.frete, c.condicao, c.previsao = frete, "/".join(map(str, dias)), previsao
    c.observacoes = (f.get("observacoes") or "").strip()[:2000]
    return None


def texto_para_fornecedor(c):
    linhas = [f"Pedido de compra #{c.numero}", ""]
    for i in c.itens:
        cod = next((x.codigo for x in i.produto.custos if x.fornecedor_id == c.fornecedor_id and x.codigo), "")
        linhas.append(f"- {Decimal(i.quantidade).normalize():f} {i.produto.unidade} · {i.produto.nome}"
                      + (f" (cód. {cod})" if cod else "") + f" · R$ {Decimal(i.preco):.2f}".replace(".", ","))
    t = totais(c)
    linhas += ["", f"Total dos produtos: R$ {t['produtos']:.2f}".replace(".", ",")]
    if c.condicao:
        linhas.append(f"Pagamento: {c.condicao} dias")
    if c.previsao:
        linhas.append(f"Entrega desejada até {c.previsao:%d/%m/%Y}")
    if c.observacoes:
        linhas += ["", c.observacoes]
    return "\n".join(linhas)


def custo_da_unidade(c, i, total_produtos):
    """Preço + IPI + ST + frete (o desta compra rateado pelo valor; sem ele, a % do fornecedor)."""
    preco = Decimal(i.preco)
    custo = preco * (CEM + Decimal(i.ipi_pct or 0) + Decimal(i.st_pct or 0)) / CEM
    if c.frete and total_produtos:
        custo += Decimal(c.frete) * preco / total_produtos
    else:
        custo += preco * Decimal(c.fornecedor.frete_pct or 0) / CEM
    return custo


def receber(c, f, autor="", duplicatas=None, emissao=None):
    """Dá entrada no estoque, atualiza custo médio e cria as contas a pagar. Devolve (ok, mensagem).
    `duplicatas` = [(rótulo, vencimento, valor)] da nota fiscal (senão, divide pela condição de pagamento)."""
    if c.status not in ABERTAS:
        return False, "Esta compra já foi recebida ou cancelada."
    try:
        for i in c.itens:
            i.recebido = numero(f.get(f"recebido_{i.id}"), padrao=Decimal(i.quantidade))
            i.preco = numero(f.get(f"preco_{i.id}"), Decimal("0.0001"), Decimal(i.preco))
            if not (0 <= i.recebido < 10_000_000 and 0 <= i.preco < 100_000_000):
                raise ValueError
        c.frete = numero(f.get("frete"), CENTAVO, Decimal(c.frete or 0))
        dias = ler_prazos(f.get("condicao", c.condicao))
    except (ValueError, ArithmeticError):
        db.session.rollback()
        return False, "Confira as quantidades recebidas, os preços, o frete e a condição."
    if not any(i.recebido for i in c.itens):
        db.session.rollback()
        return False, "Nenhum item chegou: para desistir da compra, cancele."
    c.condicao = "/".join(map(str, dias))
    c.nota = (f.get("nota") or "").strip()[:60]
    total_produtos = sum((Decimal(i.preco) * Decimal(i.recebido or 0) for i in c.itens), ZERO)
    atualizar = bool(f.get("atualizar_precos"))
    n = 0
    for i in c.itens:
        if not i.recebido:
            continue
        p = i.produto
        if atualizar:
            link = next((x for x in p.custos if x.fornecedor_id == c.fornecedor_id), None)
            if link:
                link.preco_compra, link.ipi_pct, link.st_pct = i.preco, i.ipi_pct, i.st_pct
            else:
                p.custos.append(ProdutoFornecedor(fornecedor=c.fornecedor, preco_compra=i.preco, ipi_pct=i.ipi_pct,
                                                  st_pct=i.st_pct, principal=not p.custos))
        estoque.entrada_compra(p, i.recebido, custo_da_unidade(c, i, total_produtos), c.id, autor, os_id=c.os_id)
        n += 1
    c.status, c.recebida_em = "recebida", agora_utc()
    total = totais(c, recebido=True)["total"]
    if duplicatas is None:
        duplicatas = parcelas(total, dias, hoje()) if total > 0 else []
    for rotulo, venc, valor in duplicatas:
        db.session.add(Lancamento(tipo="pagar", compra=c, fornecedor_id=c.fornecedor_id,
                                  categoria="Compra de mercadoria", parcela=rotulo, vencimento=venc, valor=valor,
                                  documento=c.nota or "", data_emissao=emissao,
                                  descricao=f"Compra #{c.numero} · {c.fornecedor.nome}" +
                                  (f" · NF {c.nota}" if c.nota else "")))
    if c.os is not None:
        from erp.services import almox
        almox.registrar(c.os, "recebimento", f"Compra #{c.numero} recebida ({n} item(ns))"
                        + (f", NF {c.nota}" if c.nota else ""), autor)
    return True, f"Compra #{c.numero} recebida: {n} produto(s) entraram no estoque."
