"""DRE gerencial mês a mês: receita (OS encerradas no mês, vendas da loja e outras receitas), impostos, custos diretos
(material e terceiros das OS, custo das mercadorias vendidas), margem de contribuição, despesas da empresa por
categoria e o resultado. Mais o ponto de equilíbrio: quanto precisa faturar por mês para empatar.

A mão de obra da oficina entra pelas despesas (salários pagos), não pelas horas apontadas nas OS, para não contar
duas vezes. Compras de material ligadas a pedidos entram pelo consumo nas OS, não pelo pagamento."""
from datetime import date, datetime, timedelta
from decimal import Decimal

from erp.models import Empresa, Lancamento, OrdemServico, db
from erp.util import ZERO, hoje

CEM = Decimal(100)
CENTAVO = Decimal("0.01")
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def _mes_anterior(d, n):
    m = d.year * 12 + d.month - 1 - n
    return date(m // 12, m % 12 + 1, 1)


def _fim(d):
    return _mes_anterior(d, -1) - timedelta(days=1)


def _utc(d):
    return datetime.combine(d, datetime.min.time()) + timedelta(hours=3)


def mes(inicio, empresa, oss=None):
    """Uma coluna do DRE (o mês que começa em `inicio`)."""
    from erp.services import despesas, financeiro, orcamento
    fim = _fim(inicio)
    imposto = Decimal(empresa.imposto_venda or 0)
    c = {"inicio": inicio, "rotulo": f"{MESES[inicio.month - 1]}/{inicio.year % 100:02d}", "os": 0,
         "receita_os": ZERO, "receita_vendas": ZERO, "outras_receitas": ZERO, "impostos": ZERO,
         "material": ZERO, "terceiros": ZERO, "cmv": ZERO, "despesas": {}}
    if oss is None:  # sem as OS já carregadas em lote (o calcular carrega todas do período de uma vez)
        oss = orcamento.precarregar(_encerradas(inicio, fim))
    for o in oss:
        r = orcamento.calcular(o)
        real = r["realizado"]
        c["os"] += 1
        c["receita_os"] += real["receita"]
        grupos = {g["grupo"]: g["realizado"] for g in r["grupos"]}
        c["material"] += grupos.get("material", ZERO)
        c["terceiros"] += sum((v for k, v in grupos.items() if k not in ("material", "mao_de_obra")), ZERO)
        # impostos e taxas da OS (as taxas cadastradas nela; sem taxas, o imposto padrão da empresa)
        c["impostos"] += real["total_taxas"] if real["taxas"] else real["receita"] * imposto / CEM
    v = financeiro.dre(inicio, fim, empresa.id)
    c["receita_vendas"], c["cmv"] = v["receita"], v["cmv"]
    c["impostos"] += v["impostos"]
    c["outras_receitas"] = sum((Decimal(l.valor) for l in Lancamento.query.filter(
        Lancamento.tipo == "receber", Lancamento.os_id.is_(None), Lancamento.venda_id.is_(None),
        Lancamento.vencimento >= inicio, Lancamento.vencimento <= fim).all()), ZERO)
    for l in Lancamento.query.filter(Lancamento.tipo == "pagar", Lancamento.vencimento >= inicio,
                                     Lancamento.vencimento <= fim, Lancamento.compra_id.is_(None),
                                     Lancamento.os_id.is_(None),
                                     # reembolso de despesa de OS já está no custo da OS
                                     Lancamento.categoria.notin_(("Compra de mercadoria", despesas.CAT_OBRA))).all():
        cat = l.categoria or "Outros"
        c["despesas"][cat] = c["despesas"].get(cat, ZERO) + Decimal(l.valor)
    c["receita"] = c["receita_os"] + c["receita_vendas"] + c["outras_receitas"]
    c["custos"] = c["material"] + c["terceiros"] + c["cmv"]
    c["margem"] = c["receita"] - c["impostos"] - c["custos"]
    c["margem_pct"] = (c["margem"] * CEM / c["receita"]).quantize(Decimal("0.1")) if c["receita"] else None
    c["total_despesas"] = sum(c["despesas"].values(), ZERO)
    c["resultado"] = c["margem"] - c["total_despesas"]
    c["resultado_pct"] = (c["resultado"] * CEM / c["receita"]).quantize(Decimal("0.1")) if c["receita"] else None
    for k in ("receita_os", "receita_vendas", "outras_receitas", "impostos", "material", "terceiros", "cmv",
              "receita", "custos", "margem", "total_despesas", "resultado"):
        c[k] = Decimal(c[k]).quantize(CENTAVO)
    return c


def _encerradas(de, ate):
    return OrdemServico.query.filter(OrdemServico.status == "encerrada", OrdemServico.interna.is_(False),
                                     OrdemServico.encerrada_em >= _utc(de),
                                     OrdemServico.encerrada_em < _utc(ate + timedelta(days=1))).all()


def calcular(meses=12, ate=None, empresa_id=None):
    from erp.services import orcamento
    from erp.tenant import empresa_atual_id
    e = db.session.get(Empresa, empresa_id or empresa_atual_id())
    ate = ate or hoje()
    inicios = [_mes_anterior(ate.replace(day=1), n) for n in range(meses - 1, -1, -1)]
    por_mes = {i: [] for i in inicios}
    for o in orcamento.precarregar(_encerradas(inicios[0], _fim(inicios[-1]))):
        d = (o.encerrada_em - timedelta(hours=3)).date().replace(day=1)
        if d in por_mes:
            por_mes[d].append(o)
    colunas = [mes(i, e, por_mes[i]) for i in inicios]
    categorias = sorted({k for c in colunas for k in c["despesas"]},
                        key=lambda k: -sum((c["despesas"].get(k, ZERO) for c in colunas), ZERO))
    fechados = colunas[:-1] or colunas  # o mês corrente ainda está andando
    base = fechados[-3:]
    receita_m = sum((c["receita"] for c in base), ZERO) / len(base)
    margem_m = sum((c["margem"] for c in base), ZERO) / len(base)
    despesas_m = sum((c["total_despesas"] for c in base), ZERO) / len(base)
    mc = margem_m / receita_m if receita_m else ZERO
    equilibrio = (despesas_m / mc).quantize(CENTAVO) if mc > 0 else None
    media = {k: (sum((c[k] for c in colunas), ZERO) / len(colunas)).quantize(CENTAVO)
             for k in ("receita_os", "receita_vendas", "outras_receitas", "receita", "impostos", "material",
                       "terceiros", "cmv", "custos", "margem", "total_despesas", "resultado")}
    media["despesas"] = {k: (sum((c["despesas"].get(k, ZERO) for c in colunas), ZERO) / len(colunas)).quantize(CENTAVO)
                         for k in categorias}
    media["margem_pct"] = (media["margem"] * CEM / media["receita"]).quantize(Decimal("0.1")) if media["receita"] else None
    media["resultado_pct"] = ((media["resultado"] * CEM / media["receita"]).quantize(Decimal("0.1"))
                              if media["receita"] else None)
    return {"colunas": colunas, "categorias": categorias, "media": media,
            "equilibrio": {"faturamento": equilibrio, "despesas": despesas_m.quantize(CENTAVO),
                           "mc_pct": (mc * CEM).quantize(Decimal("0.1")), "receita_media": receita_m.quantize(CENTAVO),
                           "meses": len(base)}}


LINHAS = [("Receita das OS encerradas", "receita_os", ""), ("Vendas da loja", "receita_vendas", ""),
          ("Outras receitas", "outras_receitas", ""), ("Receita total", "receita", "total"),
          ("(−) Impostos e taxas", "impostos", "neg"), ("(−) Material das OS", "material", "neg"),
          ("(−) Terceiros e outros custos das OS", "terceiros", "neg"), ("(−) Custo das mercadorias vendidas", "cmv", "neg"),
          ("Margem de contribuição", "margem", "total")]


def planilha(r):
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "DRE"
    ws.append(["", *[c["rotulo"] for c in r["colunas"]], "Média"])
    for rotulo, k, estilo in LINHAS:
        ws.append([rotulo, *[float(c[k]) for c in r["colunas"]], float(r["media"][k])])
        if estilo == "total":
            ws.cell(ws.max_row, 1).font = Font(bold=True)
    for cat in r["categorias"]:
        ws.append([f"(−) {cat}", *[float(c["despesas"].get(cat, 0)) for c in r["colunas"]],
                   float(r["media"]["despesas"][cat])])
    ws.append(["Total de despesas", *[float(c["total_despesas"]) for c in r["colunas"]],
               float(r["media"]["total_despesas"])])
    ws.append(["Resultado", *[float(c["resultado"]) for c in r["colunas"]], float(r["media"]["resultado"])])
    ws.cell(ws.max_row, 1).font = Font(bold=True)
    ws.column_dimensions["A"].width = 40
    saida = BytesIO()
    wb.save(saida)
    return saida.getvalue()
