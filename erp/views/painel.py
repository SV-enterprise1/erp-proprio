from datetime import timedelta
from decimal import Decimal

from flask import Blueprint, g, redirect, render_template, url_for

from erp.models import Compra, Venda
from erp.seguranca import login_obrigatorio
from erp.services import estoque, financeiro, relatorios
from erp.util import ZERO, hoje

bp = Blueprint("painel", __name__)


@bp.get("/")
def raiz():
    return redirect(url_for("painel.inicio") if g.usuario else url_for("auth.entrar"))


@bp.get("/painel")
@login_obrigatorio()
def inicio():
    u = g.usuario
    dados = {}
    if u.pode("vendas_ver") or u.pode("pdv"):
        dias = relatorios.por_dia(30)
        maior = max((d["total"] for d in dias), default=ZERO) or Decimal(1)
        dados["dias"] = [{**d, "altura": int(d["total"] * 100 / maior)} for d in dias]
        dados["hoje"] = dias[-1]["total"]
        dados["mes"] = sum((d["total"] for d in dias if d["data"].month == hoje().month), ZERO)
        dados["semana"] = sum((d["total"] for d in dias if d["data"] > hoje() - timedelta(days=7)), ZERO)
        dados["orcamentos"] = Venda.query.filter_by(status="orcamento", origem="pedido").count()
    if u.pode("financeiro"):
        dados["fin"] = financeiro.resumo()
    if u.pode("estoque"):
        dados["minimo"] = estoque.abaixo_do_minimo()[:10]
        dados["valor_estoque"] = estoque.valor_em_estoque()
        dados["compras_abertas"] = Compra.query.filter(Compra.status.in_(("rascunho", "enviada"))).count()
    return render_template("painel.html", **dados)
