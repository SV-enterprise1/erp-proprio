"""Financeiro: contas a pagar e a receber, baixa, fluxo de caixa e DRE simplificada."""
from datetime import timedelta
from decimal import Decimal

from erp.models import Empresa, Lancamento, Venda, db
from erp.util import CEM, CENTAVO, ZERO, data, hoje, mais_meses, numero

CATEGORIAS = {"pagar": ["Compra de mercadoria", "Frete", "Aluguel", "Salários e pró-labore", "Impostos",
                        "Energia, água e internet", "Marketing", "Manutenção", "Tarifas bancárias",
                        "Despesas de viagem (reembolso)", "Despesas de obra (reembolso)", "Outros"],
              "receber": ["Venda", "Serviço", "Outros"]}
FORMAS = {"dinheiro": "Dinheiro", "pix": "Pix", "debito": "Débito", "credito": "Crédito", "boleto": "Boleto",
          "transferencia": "Transferência", "prazo": "Crediário"}


def ler_lancamento(f):
    """Devolve (dados, repetir, erro)."""
    tipo = f.get("tipo")
    if tipo not in CATEGORIAS:
        return None, 0, "Escolha se é a pagar ou a receber."
    desc = " ".join((f.get("descricao") or "").split())[:160]
    if not desc:
        return None, 0, "Descreva a conta (ex.: Aluguel da loja)."
    try:
        valor = numero(f.get("valor"), CENTAVO)
        venc = data(f.get("vencimento"))
        repetir = int(f.get("repetir") or 1)
    except (ValueError, ArithmeticError):
        return None, 0, "Confira valor (como 1.500,00), vencimento e repetições."
    if not venc:
        return None, 0, "Informe o vencimento."
    if not 0 < valor < 100_000_000:
        return None, 0, "O valor precisa ser maior que zero."
    if not 1 <= repetir <= 60:
        return None, 0, "Repita de 1 a 60 meses."
    cat = f.get("categoria") if f.get("categoria") in CATEGORIAS[tipo] else "Outros"
    try:
        emissao = data(f.get("data_emissao"))
    except ValueError:
        return None, 0, "Data de emissão inválida."
    dados = {"tipo": tipo, "descricao": desc, "valor": valor, "vencimento": venc, "categoria": cat,
             "observacao": (f.get("observacao") or "").strip()[:300], "data_emissao": emissao,
             "documento": (f.get("documento") or "").strip()[:60]}
    for campo in ("cliente_id", "fornecedor_id"):
        if (f.get(campo) or "").isdigit():
            dados[campo] = int(f[campo])
    return dados, repetir, None


def criar(dados, repetir=1, pago=False):
    criados = []
    for n in range(repetir):
        l = Lancamento(**{**dados, "vencimento": mais_meses(dados["vencimento"], n),
                          "parcela": f"{n + 1}/{repetir}" if repetir > 1 else ""})
        if pago and n == 0:
            l.pago_em, l.valor_pago = min(l.vencimento, hoje()), l.valor
        db.session.add(l)
        criados.append(l)
    return criados


def baixar(l, f):
    try:
        quando = data(f.get("pago_em"), hoje())
        valor = numero(f.get("valor_pago"), CENTAVO, Decimal(l.valor))
    except (ValueError, ArithmeticError):
        return "Confira a data e o valor pago."
    if not 0 <= valor < 100_000_000:
        return "Valor pago inválido."
    l.pago_em, l.valor_pago = quando, valor
    if f.get("forma") in FORMAS:
        l.forma = f["forma"]
    return None


def estornar(l):
    l.pago_em, l.valor_pago = None, None


def resumo():
    d = hoje()
    r = {}
    for tipo in ("receber", "pagar"):
        abertos = Lancamento.query.filter(Lancamento.tipo == tipo, Lancamento.pago_em.is_(None)).all()
        r[tipo] = {"aberto": sum((Decimal(l.valor) for l in abertos), ZERO),
                   "vencido": sum((Decimal(l.valor) for l in abertos if l.vencimento < d), ZERO),
                   "semana": sum((Decimal(l.valor) for l in abertos if d <= l.vencimento <= d + timedelta(days=7)),
                                 ZERO)}
    return r


def lista(tipo, situacao="abertas", de=None, ate=None):
    q = Lancamento.query.filter(Lancamento.tipo == tipo)
    if situacao == "abertas":
        q = q.filter(Lancamento.pago_em.is_(None)).order_by(Lancamento.vencimento, Lancamento.id)
    elif situacao == "vencidas":
        q = q.filter(Lancamento.pago_em.is_(None), Lancamento.vencimento < hoje()).order_by(Lancamento.vencimento)
    else:
        q = q.filter(Lancamento.pago_em.isnot(None))
        if de:
            q = q.filter(Lancamento.pago_em >= de)
        if ate:
            q = q.filter(Lancamento.pago_em <= ate)
        q = q.order_by(Lancamento.pago_em.desc(), Lancamento.id.desc())
    return q.limit(500).all()


def fluxo(de, ate):
    """Dia a dia: realizado (pela data do pagamento) e previsto (pelo vencimento; vencidos caem em hoje)."""
    d = hoje()
    dias = {}

    def dia(x):
        return dias.setdefault(x, {"data": x, "entrou": ZERO, "saiu": ZERO, "a_receber": ZERO, "a_pagar": ZERO})

    for l in Lancamento.query.filter(Lancamento.pago_em >= de, Lancamento.pago_em <= ate).all():
        dia(l.pago_em)["entrou" if l.tipo == "receber" else "saiu"] += Decimal(l.valor_pago or l.valor)
    for l in Lancamento.query.filter(Lancamento.pago_em.is_(None), Lancamento.vencimento <= ate).all():
        quando = max(l.vencimento, d)
        if de <= quando <= ate:
            dia(quando)["a_receber" if l.tipo == "receber" else "a_pagar"] += Decimal(l.valor)
    acumulado = ZERO
    linhas = []
    for x in sorted(dias):
        linha = dias[x]
        linha["saldo"] = linha["entrou"] - linha["saiu"] + linha["a_receber"] - linha["a_pagar"]
        acumulado += linha["saldo"]
        linha["acumulado"] = acumulado
        linhas.append(linha)
    totais = {k: sum((l[k] for l in linhas), ZERO) for k in ("entrou", "saiu", "a_receber", "a_pagar")}
    totais["saldo"] = acumulado
    return linhas, totais


def dre(de, ate, empresa_id):
    """Resultado do período (regime de competência pelas vendas confirmadas; despesas pelo vencimento)."""
    emp = db.session.get(Empresa, empresa_id)
    # filtro e somas no banco (o dia é o de Brasília: UTC-3)
    from datetime import datetime
    from erp.models import VendaItem
    quando = db.func.coalesce(Venda.confirmada_em, Venda.criada_em)
    no_periodo = (Venda.status == "confirmada", quando >= datetime.combine(de, datetime.min.time()) + timedelta(hours=3),
                  quando < datetime.combine(ate + timedelta(days=1), datetime.min.time()) + timedelta(hours=3))
    qtd, receita = db.session.execute(db.select(db.func.count(Venda.id), db.func.coalesce(db.func.sum(Venda.total), 0))
                                      .where(*no_periodo)).one()
    receita = Decimal(receita)
    cmv = Decimal(db.session.execute(
        db.select(db.func.coalesce(db.func.sum(db.func.coalesce(VendaItem.custo_unitario, 0) * VendaItem.quantidade), 0))
        .join(Venda, Venda.id == VendaItem.venda_id).where(*no_periodo)).scalar())
    impostos = receita * Decimal(emp.imposto_venda or 0) / CEM
    despesas = {}
    for l in Lancamento.query.filter(Lancamento.tipo == "pagar", Lancamento.vencimento >= de,
                                     Lancamento.vencimento <= ate,
                                     Lancamento.categoria != "Compra de mercadoria").all():
        despesas[l.categoria or "Outros"] = despesas.get(l.categoria or "Outros", ZERO) + Decimal(l.valor)
    total_desp = sum(despesas.values(), ZERO)
    bruto = receita - impostos - cmv
    return {"receita": receita.quantize(CENTAVO), "impostos": impostos.quantize(CENTAVO),
            "cmv": cmv.quantize(CENTAVO), "bruto": bruto.quantize(CENTAVO),
            "despesas": sorted(despesas.items(), key=lambda x: -x[1]), "total_despesas": total_desp,
            "liquido": (bruto - total_desp).quantize(CENTAVO), "vendas": qtd,
            "ticket": (receita / qtd).quantize(CENTAVO) if qtd else ZERO}
