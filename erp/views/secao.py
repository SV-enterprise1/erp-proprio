"""Páginas de seção do menu (Produção, Compras, Financeiro...): as opções em cartões, com números úteis."""
from flask import Blueprint, abort, g, render_template

from erp import menu
from erp.seguranca import login_obrigatorio

bp = Blueprint("secao", __name__)


def _contadores(chaves):
    """Números dos cartões, calculados só para os que aparecem. Erro num contador não derruba a página."""
    from erp.models import Compra, Cotacao, Lancamento, NotaEntrada, OrdemServico, Produto
    from erp.util import hoje
    consultas = {
        "os_abertas": lambda: (OrdemServico.query.filter_by(status="aberta").count(), "abertas"),
        "os_atrasadas": lambda: (OrdemServico.query.filter(OrdemServico.status == "aberta",
                                                           OrdemServico.previsao < hoje()).count(), "atrasadas"),
        "propostas_aguardando": lambda: (OrdemServico.query.filter(
            OrdemServico.status == "aberta", OrdemServico.proposta_token.isnot(None),
            OrdemServico.proposta_resposta == "").count(), "aguardando o cliente"),
        "abaixo_minimo": lambda: (Produto.query.filter(Produto.ativo.is_(True), Produto.estoque_minimo > 0,
                                                       Produto.estoque < Produto.estoque_minimo).count(),
                                  "abaixo do mínimo"),
        "sst_pendencias": lambda: (len(__import__("erp.services.sst", fromlist=["painel"]).painel()["alertas"]),
                                   "a resolver"),
        "manutencao_pendencias": lambda: (len(__import__("erp.services.manutencao", fromlist=["x"]).painel()["alertas"]),
                                          "a resolver"),
        "chamados_abertos": lambda: (__import__("erp.models", fromlist=["x"]).ChamadoGarantia.query.filter(
            __import__("erp.models", fromlist=["x"]).ChamadoGarantia.status == "aberto").count(), "abertos"),
        "cotacoes": lambda: (Cotacao.query.filter_by(status="aberta").count(), "abertas"),
        "nc_abertas": lambda: (__import__("erp.models", fromlist=["x"]).NaoConformidade.query.filter(
            __import__("erp.models", fromlist=["x"]).NaoConformidade.status.in_(("aberta", "em_acao", "verificacao"))
        ).count(), "em aberto"),
        "despesas_pendentes": lambda: (__import__("erp.models", fromlist=["x"]).Despesa.query.filter_by(
            status="pendente").count(), "para aprovar"),
        "pedidos_receber": lambda: (Compra.query.filter_by(status="enviada").count(), "a receber"),
        "notas": lambda: (NotaEntrada.query.filter(NotaEntrada.status.in_(("pendente", "resumo"))).count(),
                          "para dar entrada"),
        "vencidas": lambda: (Lancamento.query.filter(Lancamento.pago_em.is_(None),
                                                     Lancamento.vencimento < hoje()).count(), "vencidas"),
    }
    saida = {}
    for c in chaves:
        try:
            n, rotulo = consultas[c]()
            saida[c] = {"n": n, "rotulo": rotulo}
        except Exception:
            pass
    return saida


@bp.get("/secao/<chave>")
@login_obrigatorio()
def ver(chave):
    s = menu.POR_CHAVE.get(chave)
    if s is None:
        abort(404)
    ops = menu.opcoes(s, g.usuario)
    if not ops:
        abort(404)
    numeros = _contadores([o["contador"] for o in ops if o["contador"]])
    return render_template("secao.html", s=s, ops=[dict(o, url=menu.url(o), numero=numeros.get(o["contador"]))
                                                   for o in ops])
