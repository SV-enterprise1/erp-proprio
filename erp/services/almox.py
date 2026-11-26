"""Almoxarifado e produção: ordens de serviço (OS) com diário de bordo, saída de material com responsável, troca
(o item novo só sai com o gasto devolvido), matéria-prima fracionada (aço longo em metros, chapa em m² ou kg) com
retalhos, resumo de materiais por OS e auditoria do estoque (saldos negativos, kardex divergente, valores fora do
normal)."""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from erp.models import (Colaborador, Compra, MovimentoEstoque, OrdemServico, OSEvento, Produto, ReservaMaterial,
                        Retalho, agora_utc, db, proximo_numero)
from erp.services import estoque
from erp.util import CENTAVO, MILESIMO, ZERO

TIPOS_PRODUTO = {"materia_prima": "Matéria-prima", "consumivel": "Consumível", "mercadoria": "Mercadoria / outros"}
FORMATOS = {"": "Item comum (peça, unidade)", "longo": "Aço longo: perfil, cantoneira, barra, tubo (estoque em metros)",
            "plano": "Aço plano: chapa (estoque em m² ou kg)"}
STATUS_OS = {"aberta": "Aberta", "encerrada": "Encerrada", "cancelada": "Cancelada"}
DENSIDADE_ACO = Decimal("7.85")  # kg por m² para cada mm de espessura
# unidades de "peça inteira" que aparecem nas notas (barra, vara, chapa, peça)
PECAS = {"BR", "BARRA", "BARR", "VR", "VARA", "PC", "PÇ", "PCA", "PECA", "PEÇA", "UN", "UND", "UNID", "CH", "CHAPA",
         "FL", "FOLHA", "TB", "TUBO"}
METROS = {"M", "MT", "MTS", "METRO", "ML"}
QUILOS = {"KG", "KGS", "QUILO", "K"}


class ErroAlmox(Exception):
    pass


# ---------- OS ----------
def nova_os(descricao, autor="", cliente_id=None, responsavel="", interna=False, previsao=None, observacoes=""):
    descricao = " ".join((descricao or "").split())[:300]
    if not descricao:
        raise ErroAlmox("Descreva a OS (ex.: Estrutura metálica do galpão).")
    o = OrdemServico(numero=proximo_numero("os"), descricao=descricao, cliente_id=cliente_id,
                     responsavel=(responsavel or "").strip()[:120], interna=bool(interna), previsao=previsao,
                     observacoes=(observacoes or "").strip()[:4000], autor=(autor or "")[:120])
    db.session.add(o)
    db.session.flush()
    registrar(o, "abertura", "OS aberta" + (" (interna)" if interna else ""), autor)
    return o


def registrar(o, tipo, texto, autor=""):
    ev = OSEvento(os_id=o.id, tipo=tipo, texto=(texto or "")[:500], autor=(autor or "")[:120])
    db.session.add(ev)
    return ev


def abertas():
    return OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.numero.desc()).all()


def exigir_aberta(o):
    if o is None:
        raise ErroAlmox("Escolha a OS.")
    if o.status != "aberta":
        raise ErroAlmox(f"A OS {o.numero} está {STATUS_OS.get(o.status, o.status).lower()}: reabra para lançar.")


def encerrar(o, autor=""):
    exigir_aberta(o)
    pendentes = Compra.query.filter(Compra.os_id == o.id, Compra.status.in_(("rascunho", "enviada"))).count()
    r = resumo_os(o)
    o.status, o.encerrada_em = "encerrada", agora_utc()
    liberar_reservas(o, autor)
    registrar(o, "encerramento",
              f"OS encerrada. Consumo de material: R$ {r['custo_consumo']:.2f}".replace(".", ",")
              + (f". Atenção: {pendentes} pedido(s) de compra ainda em aberto." if pendentes else ""), autor)
    return r


def reabrir(o, autor=""):
    if o.status == "aberta":
        return
    o.status, o.encerrada_em = "aberta", None
    registrar(o, "reabertura", "OS reaberta", autor)


# ---------- colaboradores ----------
def colaborador(nome):
    nome = " ".join((nome or "").split())[:120]
    if len(nome) < 2:
        raise ErroAlmox("Informe quem está retirando o material.")
    c = Colaborador.query.filter(db.func.lower(Colaborador.nome) == nome.lower()).first()
    if not c:
        c = Colaborador(nome=nome)
        db.session.add(c)
        db.session.flush()
    return c


# ---------- medidas e conversão ----------
def quantidade_da_medida(p, comprimento, largura=None):
    """Quanto um pedaço (comprimento em m, e largura em m se for chapa) vale na unidade do estoque do produto."""
    comprimento = Decimal(comprimento or 0)
    largura = Decimal(largura or 0)
    if p.formato == "plano":
        base = comprimento * largura  # m²
    else:
        base = comprimento  # m
    if p.unidade == "KG":
        if not p.peso_unitario:
            raise ErroAlmox(f"Cadastre o peso por {'m²' if p.formato == 'plano' else 'metro'} de {p.nome}.")
        base *= Decimal(p.peso_unitario)
    return base.quantize(MILESIMO, ROUND_HALF_UP)


def _embalagem(descricao, nossa):
    """Quanto vem na embalagem, lido da descrição: "CX C/25" = 25 un.; "LATA 5KG" = 5 kg."""
    import re
    t = (descricao or "").upper().replace(",", ".")
    if nossa in ("UN", "PC", "PAR", "JG", "KIT"):
        m = re.search(r"\bC\s*/\s*(\d+)\b|\bCOM\s+(\d+)\s*(?:UN|PC|PCS|UNID)|\b(?:CX|CAIXA|PCT|PACOTE)\s*(?:C/|COM)?\s*(\d+)\b", t)
        if m:
            return Decimal(next(g for g in m.groups() if g))
    if nossa == "KG":
        m = re.search(r"\b(\d+(?:\.\d+)?)\s*KGS?\b", t)
        if m:
            return Decimal(m.group(1))
    return None


EMBALAGENS = {"CX", "CAIXA", "PCT", "PACOTE", "LT", "LATA", "RL", "ROLO", "CARRETEL", "BD", "BALDE", "GL", "FD", "SC"}
PARES = {"PR", "PAR", "PARES"}


def fator_sugerido(p, unidade_fornecedor, descricao=""):
    """Quantas unidades do nosso estoque vale 1 unidade da nota do fornecedor (ex.: 1 barra = 6 m; 1 kg de
    cantoneira = 1/peso por metro; 1 caixa "C/25" = 25). Devolve (fator, explicação) ou (None, motivo)."""
    u = (unidade_fornecedor or "").strip().upper().rstrip(".")
    nossa = (p.unidade or "UN").upper()
    if u == nossa or (u in METROS and nossa == "M") or (u in QUILOS and nossa == "KG") or (
            u in PECAS and nossa in ("UN", "PC")) or (u in PARES and nossa in PARES):
        return Decimal(1), "mesma unidade"
    if u in EMBALAGENS or (u in PECAS and nossa == "KG"):
        n = _embalagem(descricao, nossa)
        if n:
            return n, f"1 {u.lower()} = {n.normalize():f} {nossa.lower()} (pela descrição)"
        return None, f"quantos {nossa} vêm em 1 {u}?"
    peso = Decimal(p.peso_unitario) if p.peso_unitario else None
    comp = Decimal(p.comprimento_padrao) if p.comprimento_padrao else None
    larg = Decimal(p.largura_padrao) if p.largura_padrao else None
    if u in QUILOS:
        if nossa in ("M", "M2") and peso:
            return (Decimal(1) / peso).quantize(Decimal("0.000001")), f"1 kg ÷ {peso.normalize():f} kg/{nossa.lower()}"
        return None, f"cadastre o peso por {'m²' if nossa == 'M2' else 'metro'} do produto"
    if u in METROS and nossa == "KG" and peso:
        return peso, f"{peso.normalize():f} kg por metro"
    if u in PECAS and p.formato in ("longo", "plano"):
        if not comp or (p.formato == "plano" and not larg):
            return None, "cadastre o tamanho da barra/chapa inteira"
        try:
            q = quantidade_da_medida(p, comp, larg)
        except ErroAlmox as e:
            return None, str(e)
        return q, f"1 {u.lower()} = {q.normalize():f} {nossa.lower()}"
    return None, f"converta {u or '?'} para {nossa}"


def peso_chapa(espessura_mm):
    """kg por m² de chapa de aço."""
    return (Decimal(espessura_mm) * DENSIDADE_ACO).quantize(Decimal("0.0001"))


# ---------- saída, devolução e retalhos ----------
def _ler_retalho_novo(p, sobra):
    """sobra = {"comprimento", "largura", "localizacao"} -> (comprimento, largura, quantidade) ou None."""
    if not sobra or not sobra.get("comprimento"):
        return None
    if p.formato not in ("longo", "plano"):
        raise ErroAlmox("Retalho só para aço longo ou chapa.")
    comp = Decimal(sobra["comprimento"])
    larg = Decimal(sobra["largura"]) if sobra.get("largura") else None
    if comp <= 0 or (p.formato == "plano" and (not larg or larg <= 0)):
        raise ErroAlmox("Informe as medidas do retalho (comprimento" + (" e largura" if p.formato == "plano" else "")
                        + ", em metros).")
    return comp, larg, quantidade_da_medida(p, comp, larg)


def retirar(o, p, quantidade, quem, autor, gasto_devolvido=None, retalho=None, sobra=None, obs=""):
    """Saída de material para a OS. `retalho` = Retalho usado; `sobra` = medidas do pedaço que voltou para a
    prateleira (vira um retalho novo). Levanta ErroAlmox."""
    exigir_aberta(o)
    quantidade = Decimal(quantidade).quantize(MILESIMO, ROUND_HALF_UP)
    if quantidade <= 0:
        raise ErroAlmox("A quantidade precisa ser maior que zero.")
    if not p.ativo:
        raise ErroAlmox(f"{p.nome} está inativo.")
    if quantidade > Decimal(p.estoque or 0):
        raise ErroAlmox(f"Saldo insuficiente de {p.nome}: há {Decimal(p.estoque or 0).normalize():f} "
                        f"{p.unidade}. Se o saldo está errado, faça o ajuste (com motivo) antes.")
    if retalho is None and quantidade > disponivel(p, o):
        outras = (ReservaMaterial.query.filter(ReservaMaterial.produto_id == p.id, ReservaMaterial.os_id != o.id)
                  .all())
        donos = ", ".join(f"OS {r.os.numero} ({Decimal(r.quantidade).normalize():f})" for r in outras)
        raise ErroAlmox(f"Só há {max(disponivel(p, o), ZERO).normalize():f} {p.unidade} livres de {p.nome}: "
                        f"o resto está reservado para {donos}. Libere a reserva na outra OS, se for o caso.")
    if p.exige_troca:
        dev = Decimal(gasto_devolvido or 0)
        if dev < quantidade:
            raise ErroAlmox(f"{p.nome} só é entregue com a devolução do item gasto: informe e confira "
                            f"{quantidade.normalize():f} devolvido(s).")
    pessoa = colaborador(quem)
    novo = _ler_retalho_novo(p, sobra)
    if retalho is not None:
        if retalho.produto_id != p.id or retalho.status != "disponivel":
            raise ErroAlmox("Esse retalho não está disponível para este produto.")
        sobra_q = novo[2] if novo else ZERO
        if quantidade + sobra_q > Decimal(retalho.quantidade) + MILESIMO:
            raise ErroAlmox("O consumo mais a sobra passam do tamanho do retalho.")
        retalho.status, retalho.usado_em, retalho.usado_os_id = "usado", agora_utc(), o.id
        consumo_extra = Decimal(retalho.quantidade) - quantidade - sobra_q  # perda no corte (cavaco, serra)
        if consumo_extra > MILESIMO:
            quantidade += consumo_extra.quantize(MILESIMO)
    texto = f"{p.nome_tecnico}: {quantidade.normalize():f} {p.unidade}"
    if retalho is not None:
        texto += f" (do retalho {retalho.medida})"
    m = estoque.movimentar(p, -quantidade, "retirada", autor, (obs or "")[:200] or f"Retirado por {pessoa.nome}",
                           custo=estoque.custo_atual(p), os_id=o.id, colaborador=pessoa,
                           gasto_devolvido=Decimal(gasto_devolvido) if p.exige_troca else None)
    if novo:
        comp, larg, q = novo
        db.session.add(Retalho(produto=p, comprimento=comp, largura=larg, quantidade=q, os_origem_id=o.id,
                               localizacao=(sobra.get("localizacao") or "")[:60], autor=(autor or "")[:120]))
        texto += f"; sobrou retalho de {comp.normalize():f} m" + (f" × {larg.normalize():f} m" if larg else "")
    if p.exige_troca:
        texto += "; item gasto devolvido"
    r = reserva_de(o, p)
    if r is not None:  # a retirada consome a reserva da própria OS
        resta = Decimal(r.quantidade) - quantidade
        if resta > 0:
            r.quantidade = resta
        else:
            db.session.delete(r)
        texto += "; da reserva da OS"
    registrar(o, "retirada", f"{texto} · retirado por {pessoa.nome}", autor)
    return m


def devolver(o, p, quantidade, quem, autor, sobra=None, obs=""):
    """Material que voltou da OS para o estoque (sobrou). Com medidas, vira um retalho."""
    exigir_aberta(o)
    novo = _ler_retalho_novo(p, sobra)
    if novo:
        quantidade = novo[2]
    quantidade = Decimal(quantidade or 0).quantize(MILESIMO, ROUND_HALF_UP)
    if quantidade <= 0:
        raise ErroAlmox("Informe a quantidade devolvida (ou as medidas do retalho).")
    retirado = -(db.session.query(db.func.sum(MovimentoEstoque.quantidade))
                 .filter(MovimentoEstoque.os_id == o.id, MovimentoEstoque.produto_id == p.id,
                         MovimentoEstoque.tipo.in_(("retirada", "devolucao_os"))).scalar() or 0)
    if quantidade > Decimal(retirado) + MILESIMO:
        raise ErroAlmox(f"A OS {o.numero} só retirou {Decimal(retirado).normalize():f} {p.unidade} de {p.nome}.")
    pessoa = colaborador(quem)
    m = estoque.movimentar(p, quantidade, "devolucao_os", autor, (obs or "")[:200] or f"Devolvido por {pessoa.nome}",
                           custo=estoque.custo_atual(p), os_id=o.id, colaborador=pessoa)
    texto = f"{p.nome_tecnico}: {quantidade.normalize():f} {p.unidade} voltou ao estoque"
    if novo:
        comp, larg, q = novo
        db.session.add(Retalho(produto=p, comprimento=comp, largura=larg, quantidade=q, os_origem_id=o.id,
                               localizacao=(sobra.get("localizacao") or "")[:60], autor=(autor or "")[:120]))
        texto += " como retalho"
    registrar(o, "devolucao", f"{texto} · por {pessoa.nome}", autor)
    return m


def retalhos(p):
    return (Retalho.query.filter_by(produto_id=p.id, status="disponivel")
            .order_by(Retalho.comprimento.desc()).all())


def situacao_fracionada(p):
    """Para aço: quanto do saldo está em retalhos e quantas barras/chapas inteiras sobram."""
    if p.formato not in ("longo", "plano"):
        return None
    em_retalho = sum((Decimal(r.quantidade) for r in retalhos(p)), ZERO)
    inteiro = Decimal(p.estoque or 0) - em_retalho
    peca = None
    if p.comprimento_padrao and (p.formato == "longo" or p.largura_padrao):
        try:
            peca = quantidade_da_medida(p, p.comprimento_padrao, p.largura_padrao)
        except ErroAlmox:
            peca = None
    return {"em_retalho": em_retalho, "inteiro": inteiro,
            "pecas": (inteiro / peca).quantize(Decimal("0.1")) if peca else None,
            "peso": (Decimal(p.estoque or 0) * Decimal(p.peso_unitario)).quantize(CENTAVO)
            if p.peso_unitario and p.unidade != "KG" else None}


# ---------- resumo da OS ----------
# ---------- reserva de material ----------
def reservado(p, exceto_os=None):
    """Quanto do produto está reservado (para todas as OS, ou para as outras que não `exceto_os`)."""
    q = db.session.query(db.func.coalesce(db.func.sum(ReservaMaterial.quantidade), 0)).filter(
        ReservaMaterial.produto_id == p.id)
    if exceto_os is not None:
        q = q.filter(ReservaMaterial.os_id != exceto_os.id)
    return Decimal(q.scalar() or 0)


def disponivel(p, para_os=None):
    """Saldo do produto que pode ir para `para_os`: o estoque menos o que está reservado para outras OS
    (sem OS: o estoque menos todas as reservas)."""
    return Decimal(p.estoque or 0) - reservado(p, para_os)


def reserva_de(o, p):
    return ReservaMaterial.query.filter_by(os_id=o.id, produto_id=p.id).first()


def reservar(o, p, quantidade, autor=""):
    """Define quanto do produto fica reservado para a OS (0 = libera). Só reserva o que está livre no estoque."""
    exigir_aberta(o)
    quantidade = Decimal(quantidade).quantize(MILESIMO, ROUND_HALF_UP)
    if quantidade < 0:
        raise ErroAlmox("A reserva não pode ser negativa.")
    livre = disponivel(p, o)  # o estoque menos as reservas das outras OS (a desta pode ser refeita)
    if quantidade > livre:
        raise ErroAlmox(f"Só há {max(livre, ZERO).normalize():f} {p.unidade} livres de {p.nome_tecnico} "
                        f"(estoque {Decimal(p.estoque or 0).normalize():f}, reservado para outras OS "
                        f"{reservado(p, o).normalize():f}).")
    r = reserva_de(o, p)
    if quantidade == 0:
        if r:
            db.session.delete(r)
            registrar(o, "reserva", f"Reserva liberada: {p.nome_tecnico}", autor)
        return None
    if r is None:
        r = ReservaMaterial(os_id=o.id, produto_id=p.id, quantidade=quantidade, autor=(autor or "")[:120])
        db.session.add(r)
    else:
        r.quantidade = quantidade
    registrar(o, "reserva", f"Reservado: {p.nome_tecnico} · {quantidade.normalize():f} {p.unidade}", autor)
    return r


def liberar_reservas(o, autor=""):
    reservas = ReservaMaterial.query.filter_by(os_id=o.id).all()
    for r in reservas:
        db.session.delete(r)
    if reservas:
        registrar(o, "reserva", f"Reservas liberadas ({len(reservas)} produto(s))", autor)
    return len(reservas)


def reservar_do_orcamento(o, autor=""):
    """Reserva o material do orçamento (linhas com produto) que ainda não foi retirado, até o que estiver livre.
    Devolve (reservados, avisos)."""
    exigir_aberta(o)
    pedir = {}
    for i in o.orcamento:
        if i.grupo == "material" and i.produto is not None:
            pedir[i.produto] = pedir.get(i.produto, ZERO) + Decimal(i.quantidade)
    if not pedir:
        raise ErroAlmox("O orçamento não tem material ligado a produto do cadastro.")
    feitos, avisos = 0, []
    for p, q in pedir.items():
        ja_retirado = -(db.session.query(db.func.coalesce(db.func.sum(MovimentoEstoque.quantidade), 0))
                        .filter(MovimentoEstoque.os_id == o.id, MovimentoEstoque.produto_id == p.id,
                                MovimentoEstoque.tipo.in_(("retirada", "devolucao_os"))).scalar() or 0)
        falta = Decimal(q) - Decimal(ja_retirado)
        if falta <= 0:
            continue
        livre = max(disponivel(p, o), ZERO)
        quanto = min(falta, livre)
        if quanto < falta:
            avisos.append(f"{p.nome_tecnico}: reservado {quanto.normalize():f} de {falta.normalize():f} "
                          f"{p.unidade} (o resto precisa ser comprado).")
        if quanto > 0:
            reservar(o, p, quanto, autor)
            feitos += 1
    return feitos, avisos


def reservas_da_os(o):
    return (ReservaMaterial.query.filter_by(os_id=o.id).join(Produto)
            .order_by(Produto.nome).all())


def resumo_os(o):
    """Materiais da OS: comprado para ela, retirado, devolvido, consumo líquido, custo e o saldo (o que sobrou no
    estoque do que foi comprado para a OS; negativo = veio do estoque geral)."""
    linhas = {}
    movs = (MovimentoEstoque.query.filter_by(os_id=o.id)
            .order_by(MovimentoEstoque.quando, MovimentoEstoque.id).all())
    for m in movs:
        l = linhas.setdefault(m.produto_id, {"p": m.produto, "comprado": ZERO, "retirado": ZERO, "devolvido": ZERO,
                                              "custo": ZERO})
        q = Decimal(m.quantidade)
        custo = Decimal(m.custo_unitario or 0)
        if m.tipo == "compra":
            l["comprado"] += q
        elif m.tipo == "retirada":
            l["retirado"] += -q
            l["custo"] += -q * custo
        elif m.tipo == "devolucao_os":
            l["devolvido"] += q
            l["custo"] -= q * custo
    for l in linhas.values():
        l["consumo"] = l["retirado"] - l["devolvido"]
        l["saldo"] = l["comprado"] - l["consumo"]
        l["custo"] = l["custo"].quantize(CENTAVO)
    itens = sorted(linhas.values(), key=lambda l: l["p"].nome)
    compras = Compra.query.filter_by(os_id=o.id).order_by(Compra.id).all()
    from erp.services import compras as svc_compras
    total_compras = sum((svc_compras.totais(c, recebido=True)["total"] for c in compras if c.status == "recebida"),
                        ZERO)
    return {"itens": itens, "compras": compras, "total_compras": total_compras,
            "custo_consumo": sum((l["custo"] for l in itens), ZERO),
            "retalhos": Retalho.query.filter_by(os_origem_id=o.id).all()}


def diario(o):
    """Eventos da OS em ordem: os anotados e as movimentações de estoque."""
    linhas = [{"quando": e.quando, "tipo": e.tipo, "texto": e.texto, "autor": e.autor} for e in o.eventos]
    return sorted(linhas, key=lambda x: x["quando"], reverse=True)


# ---------- auditoria do estoque ----------
def auditoria():
    produtos = Produto.query.filter(Produto.ativo.is_(True)).all()
    soma = dict(db.session.query(MovimentoEstoque.produto_id, db.func.sum(MovimentoEstoque.quantidade))
                .group_by(MovimentoEstoque.produto_id).all())
    ultimo = dict(db.session.query(MovimentoEstoque.produto_id, db.func.max(MovimentoEstoque.quando))
                  .group_by(MovimentoEstoque.produto_id).all())
    limite_parado = agora_utc() - timedelta(days=180)
    r = {"negativos": [], "divergentes": [], "parados": [], "custo_estranho": [], "maiores": [], "por_tipo": {},
         "total": ZERO}
    valores = []
    for p in produtos:
        saldo = Decimal(p.estoque or 0)
        custo = estoque.custo_atual(p) or ZERO
        valor = (saldo * custo).quantize(CENTAVO) if saldo > 0 else ZERO
        r["total"] += valor
        r["por_tipo"][p.tipo] = r["por_tipo"].get(p.tipo, ZERO) + valor
        if saldo < 0:
            r["negativos"].append(p)
        kardex = Decimal(soma.get(p.id) or 0)
        if abs(kardex - saldo) > MILESIMO:
            r["divergentes"].append({"p": p, "kardex": kardex, "saldo": saldo})
        if saldo > 0 and (ultimo.get(p.id) is None or ultimo[p.id] < limite_parado):
            r["parados"].append({"p": p, "valor": valor, "ultimo": ultimo.get(p.id)})
        fonte = next((c for c in p.custos if c.principal), None) or (p.custos[0] if p.custos else None)
        if p.custo_medio and fonte and Decimal(fonte.preco_compra) > 0:
            razao = Decimal(p.custo_medio) / Decimal(fonte.preco_compra)
            if razao > 3 or razao < Decimal("0.33"):
                r["custo_estranho"].append({"p": p, "medio": Decimal(p.custo_medio),
                                            "fornecedor": Decimal(fonte.preco_compra)})
        if valor:
            valores.append({"p": p, "valor": valor, "custo": custo})
    valores.sort(key=lambda x: -x["valor"])
    r["maiores"] = valores[:20]
    r["parados"].sort(key=lambda x: -x["valor"])
    return r


def acertar_pelo_kardex(p, autor=""):
    """O saldo gravado não bate com a soma das movimentações: volta para a soma do kardex (que tem quem e quando).
    Grava uma linha de 0 no kardex com a explicação, para ficar registrado."""
    kardex = Decimal(db.session.query(db.func.sum(MovimentoEstoque.quantidade))
                     .filter(MovimentoEstoque.produto_id == p.id).scalar() or 0)
    antes = Decimal(p.estoque or 0)
    p.estoque = kardex
    db.session.add(MovimentoEstoque(produto=p, tipo="ajuste", quantidade=ZERO, saldo=kardex, autor=(autor or "")[:120],
                                    observacao=f"Saldo acertado pelo kardex (era {antes.normalize():f})"[:200]))
    return antes, kardex
