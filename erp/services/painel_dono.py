"""Painel do dono: numa tela só, o mês (faturamento × meta, margem, resultado, ponto de equilíbrio), o caixa
previsto, quem está devendo, a produção, as propostas na mesa e o que precisa de atenção (qualidade, segurança,
máquinas, compras atrasadas, estoque). Os números vêm dos mesmos cálculos das outras telas."""
import calendar
from datetime import timedelta
from decimal import Decimal

from erp.models import Empresa, InspecaoItem, Lancamento, OrdemServico, Produto, db
from erp.util import ZERO, hoje

CEM = Decimal(100)


def _pct(a, b):
    return (Decimal(a) * CEM / Decimal(b)).quantize(Decimal("0.1")) if b else None


def montar(e=None, d=None):
    from erp.services import dre_mensal, funil, indicadores, manutencao, portal_fornecedor, previsao_caixa, sst
    from erp.tenant import empresa_atual_id
    e = e or db.session.get(Empresa, empresa_atual_id())
    d = d or hoje()
    r = {"hoje": d}

    # o mês e os últimos 6
    dre = dre_mensal.calcular(6, d, e.id)
    atual, anterior = dre["colunas"][-1], dre["colunas"][-2]
    dias_mes = calendar.monthrange(d.year, d.month)[1]
    meta = Decimal(e.meta_faturamento) if e.meta_faturamento else None
    r["mes"] = {"rotulo": atual["rotulo"], "receita": atual["receita"], "anterior": anterior["receita"],
                "variacao": _pct(atual["receita"] - anterior["receita"], anterior["receita"]),
                "meta": meta, "meta_pct": _pct(atual["receita"], meta) if meta else None,
                "esperado_pct": int(d.day * 100 / dias_mes),
                "margem_pct": atual["margem_pct"], "meta_margem": e.meta_margem,
                "resultado": atual["resultado"], "os": atual["os"],
                "equilibrio": dre["equilibrio"]["faturamento"]}
    if meta:
        r["mes"]["barra"] = min(100, int(r["mes"]["meta_pct"] or 0) // 5 * 5)
    maior = max([abs(c["receita"]) for c in dre["colunas"]] + [abs(c["resultado"]) for c in dre["colunas"]] + [Decimal(1)])
    r["historico"] = [{"rotulo": c["rotulo"], "receita": c["receita"], "resultado": c["resultado"],
                       "b_receita": int(c["receita"] * 100 / maior) // 5 * 5,
                       "b_resultado": int(abs(c["resultado"]) * 100 / maior) // 5 * 5,
                       "negativo": c["resultado"] < 0} for c in dre["colunas"]]

    # caixa
    prev = previsao_caixa.calcular(e, d)
    r["caixa"] = {"saldo": prev["saldo_hoje"], "origem": prev["origem"], "menor": prev["menor"]["final"],
                  "menor_semana": prev["menor"]["de"], "aperto": prev["primeiro_ruim"]}
    abertas = Lancamento.query.filter(Lancamento.pago_em.is_(None)).options(db.selectinload(Lancamento.cliente)).all()
    vencidas = [l for l in abertas if l.tipo == "receber" and l.vencimento < d]
    devedores = {}
    for l in vencidas:
        k = l.cliente.nome if l.cliente else (l.descricao or "Sem cliente")
        devedores[k] = devedores.get(k, ZERO) + Decimal(l.valor)
    r["receber"] = {"vencido": sum((Decimal(l.valor) for l in vencidas), ZERO), "n_vencidas": len(vencidas),
                    "devedores": sorted(devedores.items(), key=lambda x: -x[1])[:3],
                    "proximos_30": sum((Decimal(l.valor) for l in abertas if l.tipo == "receber"
                                        and d <= l.vencimento <= d + timedelta(days=30)), ZERO)}
    r["pagar"] = {"proximos_30": sum((Decimal(l.valor) for l in abertas if l.tipo == "pagar"
                                      and l.vencimento <= d + timedelta(days=30)), ZERO),
                  "vencido": sum((Decimal(l.valor) for l in abertas if l.tipo == "pagar" and l.vencimento < d), ZERO)}

    # produção e vendas
    r["prod"] = indicadores.producao()
    f = funil.painel(d - timedelta(days=90), d)
    r["propostas"] = {"n": f["tot"]["enviada"]["n"] + f["tot"]["aberta"]["n"], "valor": f["em_aberto"],
                      "conversao": f["conversao"]}

    # atenção
    atencao = []
    nc = InspecaoItem.query.join(OrdemServico, OrdemServico.id == InspecaoItem.os_id).filter(
        InspecaoItem.resultado == "nc", OrdemServico.status != "cancelada").count()
    if nc:
        atencao.append({"texto": f"{nc} não conformidade(s) de qualidade em aberto", "link": "/os/", "grave": True})
    atrasados = portal_fornecedor.atrasados(d)
    if atrasados:
        atencao.append({"texto": f"{len(atrasados)} pedido(s) de compra atrasado(s)", "link": "/compras/?status=atrasada",
                        "grave": True})
    s = sst.painel(d)["alertas"]
    if s:
        atencao.append({"texto": f"{len(s)} pendência(s) de EPI/treinamento", "link": "/seguranca/",
                        "grave": any(a["grave"] for a in s)})
    m = manutencao.painel(d)["alertas"]
    if m:
        atencao.append({"texto": f"{len(m)} máquina(s)/instrumento(s) vencido(s) ou parado(s)", "link": "/maquinas/",
                        "grave": any(x["situacao"] in ("vencido", "parado") for x in m)})
    baixo = Produto.query.filter(Produto.ativo.is_(True), Produto.estoque_minimo > 0,
                                 Produto.estoque < Produto.estoque_minimo).count()
    if baixo:
        atencao.append({"texto": f"{baixo} material(is) abaixo do estoque mínimo", "link": "/compras/sugestao", "grave": False})
    if r["pagar"]["vencido"]:
        atencao.append({"texto": "Contas a pagar vencidas", "link": "/financeiro/alertas", "grave": True})
    r["atencao"] = sorted(atencao, key=lambda a: not a["grave"])
    return r
