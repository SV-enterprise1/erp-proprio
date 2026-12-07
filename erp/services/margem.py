"""Painel de margem por OS: orçado × realizado de várias OS lado a lado, com totais, agrupamento por cliente e
planilha. Usa o mesmo cálculo da tela de cada OS (orcamento.calcular), então os números batem com ela."""
import io
from datetime import date, datetime, timedelta

from erp.models import OrdemServico
from erp.services import orcamento
from erp.util import CEM, CENTAVO, ZERO, desarmar_planilha

SITUACOES = {"todas": "Abertas e encerradas", "aberta": "Abertas", "encerrada": "Encerradas"}
ORDENS = {"margem": "Pior margem real primeiro", "estouro": "Maior estouro de custo primeiro",
          "resultado": "Menor resultado primeiro", "numero": "Número da OS"}


def _pct(parte, todo):
    return (parte * CEM / todo).quantize(CENTAVO) if todo else None


def linha(o):
    r = orcamento.calcular(o)
    orc, real = r["orcado"], r["realizado"]
    estouro = real["custo"] - orc["custo"]
    sem_orcamento = not o.orcamento
    margem_orcada = None if sem_orcamento else orc["margem"]
    return {"os": o, "venda": r["venda"], "faturado": r["faturado"], "receita": real["receita"],
            "custo_orcado": orc["custo"], "custo_real": real["custo"], "consumido": r["consumido_pct"],
            "estouro": estouro if orc["custo"] else None,
            "resultado_orcado": orc["resultado"], "resultado_real": real["resultado"],
            "margem_orcada": margem_orcada, "margem_real": real["margem"],
            "desvio": (real["margem"] - margem_orcada) if real["margem"] is not None and margem_orcada is not None
            else None,
            "sem_orcamento": sem_orcamento, "horas_orcadas": r["horas"]["orcado"],
            "horas_feitas": r["horas"]["realizado"]}


def painel(de, ate, situacao="todas", cliente_id=None, so_estouro=False, internas=False, ordem="margem"):
    """Linhas, totais e agrupamento por cliente das OS abertas no período (pela data de abertura)."""
    q = OrdemServico.query.filter(OrdemServico.status != "cancelada",
                                  OrdemServico.aberta_em >= datetime.combine(de, datetime.min.time()) + timedelta(hours=3),
                                  OrdemServico.aberta_em < datetime.combine(ate + timedelta(days=1), datetime.min.time())
                                  + timedelta(hours=3))
    if situacao in ("aberta", "encerrada"):
        q = q.filter(OrdemServico.status == situacao)
    if cliente_id:
        q = q.filter(OrdemServico.cliente_id == cliente_id)
    if not internas:
        q = q.filter(OrdemServico.interna.is_(False))
    linhas = [linha(o) for o in orcamento.precarregar(q.order_by(OrdemServico.numero).limit(1000).all())]
    if so_estouro:
        linhas = [x for x in linhas if x["estouro"] is not None and x["estouro"] > 0]
    chave = {"margem": lambda x: (x["margem_real"] is None, x["margem_real"] or ZERO),
             "estouro": lambda x: -(x["estouro"] or ZERO),
             "resultado": lambda x: x["resultado_real"],
             "numero": lambda x: -x["os"].numero}.get(ordem, lambda x: -x["os"].numero)
    linhas.sort(key=chave)

    def somar(grupo):
        t = {k: sum((x[k] for x in grupo), ZERO) for k in ("venda", "faturado", "receita", "custo_orcado",
                                                           "custo_real", "resultado_orcado", "resultado_real")}
        orcadas = [x for x in grupo if not x["sem_orcamento"]]  # margem orçada só de quem tem orçamento
        t["margem_orcada"] = _pct(sum((x["resultado_orcado"] for x in orcadas), ZERO),
                                  sum((x["venda"] for x in orcadas), ZERO))
        t["margem_real"] = _pct(t["resultado_real"], t["receita"])
        t["consumido"] = _pct(t["custo_real"], t["custo_orcado"])
        t["quantas"] = len(grupo)
        t["estouradas"] = sum(1 for x in grupo if x["estouro"] is not None and x["estouro"] > 0)
        t["sem_orcamento"] = sum(1 for x in grupo if x["sem_orcamento"])
        return t

    por_cliente = {}
    for x in linhas:
        nome = x["os"].cliente.nome if x["os"].cliente else "— (interna)"
        por_cliente.setdefault(nome, []).append(x)
    clientes = sorted(({"nome": nome, **somar(g)} for nome, g in por_cliente.items()),
                      key=lambda c: -c["receita"])
    return {"linhas": linhas, "total": somar(linhas), "clientes": clientes}


def planilha(r, de, ate):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "OS"
    ws.append([f"Margem por OS · abertas de {de:%d/%m/%Y} a {ate:%d/%m/%Y}"])
    ws.append(["OS", "Descrição", "Cliente", "Situação", "Valor de venda", "Faturado", "Custo orçado",
               "Custo realizado", "% do orçado", "Resultado orçado", "Resultado realizado", "Margem orçada %",
               "Margem real %", "Desvio (p.p.)", "Horas orçadas", "Horas feitas"])

    def f(v):
        return float(v) if v is not None else None

    for x in r["linhas"]:
        o = x["os"]
        ws.append([o.numero, o.descricao, o.cliente.nome if o.cliente else "interna", o.status, f(x["venda"]),
                   f(x["faturado"]), f(x["custo_orcado"]), f(x["custo_real"]), f(x["consumido"]),
                   f(x["resultado_orcado"]), f(x["resultado_real"]), f(x["margem_orcada"]), f(x["margem_real"]),
                   f(x["desvio"]), f(x["horas_orcadas"]), f(x["horas_feitas"])])
    t = r["total"]
    ws.append(["Total", f"{t['quantas']} OS", "", "", f(t["venda"]), f(t["faturado"]), f(t["custo_orcado"]),
               f(t["custo_real"]), f(t["consumido"]), f(t["resultado_orcado"]), f(t["resultado_real"]),
               f(t["margem_orcada"]), f(t["margem_real"])])
    aba = wb.create_sheet("Por cliente")
    aba.append(["Cliente", "OS", "Receita", "Custo realizado", "Resultado realizado", "Margem real %",
                "OS com estouro"])
    for c in r["clientes"]:
        aba.append([c["nome"], c["quantas"], f(c["receita"]), f(c["custo_real"]), f(c["resultado_real"]),
                    f(c["margem_real"]), c["estouradas"]])
    for planilha_ in wb.worksheets:
        for celula in planilha_[2 if planilha_ is ws else 1]:
            celula.font = Font(bold=True)
        planilha_.column_dimensions["B"].width = 40
    saida = io.BytesIO()
    desarmar_planilha(wb).save(saida)
    return saida.getvalue()


def padrao_periodo(hoje_):
    """Últimos 12 meses: do dia 1º do mesmo mês do ano passado até hoje."""
    return date(hoje_.year - 1, hoje_.month, 1), hoje_
