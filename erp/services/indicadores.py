"""Indicadores do painel inicial, por área: produção, resultado das OS, caixa e compras.

Cada função faz poucas consultas e devolve só números e listas curtas; quem pode ver cada bloco é decidido na view."""
from datetime import datetime, timedelta
from decimal import Decimal

from erp.models import Compra, Cotacao, Lancamento, NotaEntrada, OrdemServico, db
from erp.util import CEM, CENTAVO, ZERO, hoje


def _inicio_mes(d):
    return d.replace(day=1)


def _utc(d):
    """Meia-noite de Brasília de `d`, no horário UTC em que as datas ficam gravadas."""
    return datetime.combine(d, datetime.min.time()) + timedelta(hours=3)


def producao():
    d = hoje()
    abertas = OrdemServico.query.filter_by(status="aberta")
    atrasadas = (abertas.filter(OrdemServico.previsao.isnot(None), OrdemServico.previsao < d)
                 .order_by(OrdemServico.previsao).all())
    proximas = (abertas.filter(OrdemServico.previsao >= d, OrdemServico.previsao <= d + timedelta(days=7))
                .order_by(OrdemServico.previsao).all())
    encerradas_mes = OrdemServico.query.filter(OrdemServico.status == "encerrada",
                                               OrdemServico.encerrada_em >= _utc(_inicio_mes(d))).count()
    return {"abertas": abertas.count(), "atrasadas": atrasadas, "proximas": proximas,
            "encerradas_mes": encerradas_mes, "hoje": d}


def resultado_os():
    """Faturado no mês, margem real das OS encerradas no mês, a faturar e OS abertas com custo estourado."""
    from erp.services import faturamento, margem, orcamento
    d = hoje()
    inicio = _inicio_mes(d)
    faturado_mes = Decimal(db.session.query(db.func.coalesce(db.func.sum(Lancamento.valor), 0))
                           .filter(Lancamento.os_id.isnot(None), Lancamento.criado_em >= _utc(inicio)).scalar() or 0)
    encerradas = (OrdemServico.query.filter(OrdemServico.status == "encerrada", OrdemServico.interna.is_(False),
                                            OrdemServico.encerrada_em >= _utc(inicio)).all())
    linhas = [margem.linha(o) for o in orcamento.precarregar(encerradas)]
    receita = sum((x["receita"] for x in linhas), ZERO)
    resultado = sum((x["resultado_real"] for x in linhas), ZERO)
    a_faturar = faturamento.a_faturar()
    abertas = OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.interna.is_(False),
                                        OrdemServico.orcamento.any()).all()
    estouradas = [x for x in (margem.linha(o) for o in orcamento.precarregar(abertas)) if x["estouro"] is not None and x["estouro"] > 0]
    return {"faturado_mes": faturado_mes, "encerradas": len(linhas), "receita_encerradas": receita,
            "resultado_encerradas": resultado,
            "margem_encerradas": (resultado * CEM / receita).quantize(CENTAVO) if receita else None,
            "a_faturar": sum((x["a_faturar"] for x in a_faturar), ZERO), "os_a_faturar": len(a_faturar),
            "estouradas": sorted(estouradas, key=lambda x: -x["estouro"])[:5], "qtd_estouradas": len(estouradas)}


def caixa(dias=30):
    """Saldo nos bancos, recebido e pago no mês e o caixa previsto daqui a `dias` dias."""
    from erp.services import banco, financeiro
    d = hoje()
    inicio = _inicio_mes(d)
    saldo, _ = banco.saldo_total()

    def pago(tipo):
        return Decimal(db.session.query(db.func.coalesce(db.func.sum(
            db.func.coalesce(Lancamento.valor_pago, Lancamento.valor)), 0))
            .filter(Lancamento.tipo == tipo, Lancamento.pago_em >= inicio, Lancamento.pago_em <= d).scalar() or 0)
    linhas, totais = financeiro.fluxo(d, d + timedelta(days=dias))
    previsto = None
    negativo_em = None
    if saldo is not None:
        previsto = Decimal(saldo) + totais["a_receber"] - totais["a_pagar"]
        acumulado = Decimal(saldo)
        for linha in linhas:
            acumulado += linha["a_receber"] - linha["a_pagar"]
            if acumulado < 0:
                negativo_em = (linha["data"], acumulado)
                break
    return {"saldo": saldo, "recebido_mes": pago("receber"), "pago_mes": pago("pagar"),
            "a_receber": totais["a_receber"], "a_pagar": totais["a_pagar"], "previsto": previsto,
            "negativo_em": negativo_em, "dias": dias, "resumo": financeiro.resumo()}


def compras():
    return {"pedidos": Compra.query.filter(Compra.status.in_(("rascunho", "enviada"))).count(),
            "notas": NotaEntrada.query.filter(NotaEntrada.status.in_(("pendente", "resumo"))).count(),
            "cotacoes": Cotacao.query.filter_by(status="aberta").count()}
