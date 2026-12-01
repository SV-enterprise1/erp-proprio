"""Previsão de caixa semana a semana (13 semanas): saldo de hoje + o que vai entrar − o que vai sair, avisando
quando o saldo vai ficar abaixo do mínimo (ou negativo).

Entradas: parcelas a receber; vencidas (em atraso) contam como recebidas daqui a 2 semanas (dá para tirar); OS em
andamento ainda não faturadas (valor de venda − faturado), recebidas 30 dias depois da previsão de entrega; e, se
quiser, propostas aguardando o cliente pela taxa de aprovação.
Saídas: contas a pagar; pedidos de compra enviados e ainda não recebidos (pela condição de pagamento, a partir do
prazo confirmado pelo fornecedor); e despesas fixas que ainda não foram lançadas no mês (média dos 3 últimos meses
de salários, aluguel, energia, impostos...)."""
import re
from datetime import timedelta
from decimal import Decimal

from erp.models import Compra, ContaBancaria, Empresa, Lancamento, OrdemServico, db
from erp.util import ZERO, brl, hoje

SEMANAS = 13
FIXAS = ("Salários e pró-labore", "Aluguel", "Energia, água e internet", "Impostos", "Tarifas bancárias",
         "Marketing", "Manutenção")
CENTAVO = Decimal("0.01")


def _segunda(d):
    return d - timedelta(days=d.weekday())


def _mes_ant(d, n):
    m = d.year * 12 + d.month - 1 - n
    return d.replace(year=m // 12, month=m % 12 + 1, day=1)


def saldo_inicial(e, d=None):
    """(saldo de hoje, de onde veio, data do saldo)."""
    d = d or hoje()
    contas = [c for c in ContaBancaria.query.filter_by(ativa=True).all() if c.saldo is not None]
    if contas:
        base, data_base = sum((Decimal(c.saldo) for c in contas), ZERO), max(c.saldo_em or d for c in contas)
        origem = f"saldo de {len(contas)} conta(s) bancária(s) em {data_base:%d/%m}"
    elif e.caixa_saldo is not None:
        base, data_base = Decimal(e.caixa_saldo), e.caixa_saldo_em or d
        origem = f"saldo informado em {data_base:%d/%m}"
    else:
        return ZERO, "saldo não informado (considerando zero)", d
    # o que foi pago/recebido no sistema depois da data do saldo ainda não está nele
    for l in Lancamento.query.filter(Lancamento.pago_em > data_base, Lancamento.pago_em <= d).all():
        v = Decimal(l.valor_pago or l.valor)
        base += v if l.tipo == "receber" else -v
    return base.quantize(CENTAVO), origem, data_base


def _parcelas(total, condicao, inicio):
    dias = [int(x) for x in re.findall(r"\d+", condicao or "")][:12] or [0]
    parte = (Decimal(total) / len(dias)).quantize(CENTAVO)
    saida = [(inicio + timedelta(days=n), parte) for n in dias]
    saida[-1] = (saida[-1][0], Decimal(total) - parte * (len(dias) - 1))
    return saida


def calcular(e=None, d=None, vencidas=True, a_faturar=True, propostas=False):
    from erp.services import compras as svc_compras
    from erp.tenant import empresa_atual_id
    e = e or db.session.get(Empresa, empresa_atual_id())
    d = d or hoje()
    inicio = _segunda(d)
    fim = inicio + timedelta(days=7 * SEMANAS - 1)
    semanas = [{"de": inicio + timedelta(days=7 * i), "ate": inicio + timedelta(days=7 * i + 6),
                "entradas": [], "saidas": []} for i in range(SEMANAS)]

    def por(data, lado, rotulo, valor, tipo, link=""):
        if valor <= 0 or data > fim:
            return
        i = max(0, (data - inicio).days // 7)
        semanas[i][lado].append({"rotulo": rotulo, "valor": Decimal(valor).quantize(CENTAVO), "tipo": tipo,
                                 "data": data, "link": link})

    # parcelas em aberto
    for l in (Lancamento.query.filter(Lancamento.pago_em.is_(None), Lancamento.vencimento <= fim)
              .options(db.selectinload(Lancamento.cliente), db.selectinload(Lancamento.fornecedor)).all()):
        nome = (l.cliente.nome if l.cliente else "") if l.tipo == "receber" else (l.fornecedor.nome if l.fornecedor else "")
        rotulo = " · ".join(x for x in (l.descricao, nome) if x)
        if l.tipo == "receber":
            if l.vencimento < d:
                if vencidas:
                    por(d + timedelta(days=14), "entradas", f"{rotulo} (vencida {l.vencimento:%d/%m})", l.valor,
                        "vencida", f"/financeiro/cobranca/{l.id}")
            else:
                por(l.vencimento, "entradas", rotulo, l.valor, "receber", f"/financeiro/cobranca/{l.id}")
        else:
            por(max(l.vencimento, d), "saidas", rotulo + (f" (vencida {l.vencimento:%d/%m})" if l.vencimento < d else ""),
                l.valor, "pagar", "/financeiro/?tipo=pagar")
    # OS em andamento ainda não faturadas
    if a_faturar:
        for o in (OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.interna.is_(False),
                                            OrdemServico.valor_venda.isnot(None))
                  .options(db.selectinload(OrdemServico.faturas)).all()):
            falta = Decimal(o.valor_venda) - sum((Decimal(l.valor) for l in o.faturas), ZERO)
            if falta > 0:
                quando = max(o.previsao or d + timedelta(days=30), d) + timedelta(days=30)
                por(quando, "entradas", f"OS {o.numero} a faturar · {o.descricao[:40]}", falta, "a_faturar",
                    f"/os/{o.id}#faturamento")
    # propostas aguardando o cliente, pela taxa de aprovação
    if propostas:
        from erp.services import funil
        f = funil.painel(d - timedelta(days=90), d)
        taxa = Decimal(f["conversao"] or 0) / 100
        for x in f["colunas"].get("enviada", []) + f["colunas"].get("aberta", []):
            if taxa and x["valor"]:
                por(d + timedelta(days=60), "entradas", f"Proposta OS {x['o'].numero} × {int(taxa * 100)}%",
                    Decimal(x["valor"]) * taxa, "proposta", f"/os/{x['o'].id}")
    # pedidos de compra enviados, ainda sem conta a pagar
    for c in (Compra.query.filter_by(status="enviada")
              .options(db.selectinload(Compra.itens), db.selectinload(Compra.fornecedor)).all()):
        total = svc_compras.totais(c)["total"]
        base = c.prazo_confirmado or c.previsao or d + timedelta(days=7)
        for quando, valor in _parcelas(total, c.condicao, max(base, d)):
            por(quando, "saidas", f"Pedido #{c.numero} · {c.fornecedor.nome}", valor, "compra", f"/compras/{c.id}")
    # despesas fixas ainda não lançadas
    historico = {}
    ini_hist = _mes_ant(d, 3)
    for l in Lancamento.query.filter(Lancamento.tipo == "pagar", Lancamento.categoria.in_(FIXAS),
                                     Lancamento.vencimento >= ini_hist, Lancamento.vencimento < d.replace(day=1)).all():
        h = historico.setdefault(l.categoria, {"total": ZERO, "dias": []})
        h["total"] += Decimal(l.valor)
        h["dias"].append(l.vencimento.day)
    mes = d.replace(day=1)
    while mes <= fim:
        prox = _mes_ant(mes, -1)
        for cat, h in historico.items():
            media = h["total"] / 3
            ja = sum((Decimal(l.valor) for l in Lancamento.query.filter(
                Lancamento.tipo == "pagar", Lancamento.categoria == cat, Lancamento.vencimento >= mes,
                Lancamento.vencimento < prox).all()), ZERO)
            falta = media - ja
            if falta > media * Decimal("0.2"):
                dia = sorted(h["dias"])[len(h["dias"]) // 2]
                quando = mes.replace(day=min(dia, 28))
                if quando >= d:
                    por(quando, "saidas", f"{cat} (estimado pela média)", falta, "fixa")
        mes = prox

    saldo, origem, _ = saldo_inicial(e, d)
    minimo = Decimal(e.caixa_minimo or 0)
    primeiro_ruim = None
    menor = None
    for s in semanas:
        s["entrou"] = sum((x["valor"] for x in s["entradas"]), ZERO)
        s["saiu"] = sum((x["valor"] for x in s["saidas"]), ZERO)
        s["inicial"] = saldo
        saldo = saldo + s["entrou"] - s["saiu"]
        s["final"] = saldo
        s["ruim"] = saldo < minimo
        if s["ruim"] and primeiro_ruim is None:
            primeiro_ruim = s
        if menor is None or saldo < menor["final"]:
            menor = s
        s["entradas"].sort(key=lambda x: (x["data"], -x["valor"]))
        s["saidas"].sort(key=lambda x: (x["data"], -x["valor"]))
    escala = max([abs(s["final"]) for s in semanas] + [Decimal(1)])
    for s in semanas:
        s["barra"] = int(abs(s["final"]) * 100 / escala)
    return {"semanas": semanas, "saldo_hoje": semanas[0]["inicial"], "origem": origem, "minimo": minimo,
            "primeiro_ruim": primeiro_ruim, "menor": menor,
            "sugestoes": sugestoes(d, primeiro_ruim) if primeiro_ruim else []}


def sugestoes(d, semana):
    """O que dá para fazer antes da semana apertada."""
    linhas = []
    vencidas = (Lancamento.query.filter(Lancamento.tipo == "receber", Lancamento.pago_em.is_(None),
                                        Lancamento.vencimento < d).order_by(Lancamento.valor.desc()).limit(5).all())
    for l in vencidas:
        linhas.append({"texto": f"Cobrar {l.cliente.nome if l.cliente else l.descricao}: {brl(l.valor)} vencida em "
                                f"{l.vencimento:%d/%m}",
                       "link": f"/financeiro/cobranca/{l.id}"})
    grandes = sorted(semana["saidas"], key=lambda x: -x["valor"])[:3]
    for x in grandes:
        linhas.append({"texto": f"Negociar prazo: {x['rotulo']} ({x['data']:%d/%m})", "link": x["link"]})
    a_faturar = [x for s in [semana] for x in s["entradas"] if x["tipo"] == "a_faturar"]
    for x in a_faturar[:3]:
        linhas.append({"texto": f"Faturar antes: {x['rotulo']}", "link": x["link"]})
    return linhas


def texto_aviso(d=None):
    r = calcular(d=d)
    s = r["primeiro_ruim"]
    if not s:
        return "", ""
    abaixo = "negativo" if s["final"] < 0 else "abaixo do mínimo"
    return (f"Caixa {abaixo} na semana de {s['de']:%d/%m}",
            f"Saldo previsto {brl(s['final'])} na semana de {s['de']:%d/%m}. Menor saldo: {brl(r['menor']['final'])} "
            f"(semana de {r['menor']['de']:%d/%m}). Veja o que fazer na previsão de caixa.")
