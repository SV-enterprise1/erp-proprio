"""Painel da implantação: quem está usando o sistema e o que ficou para trás no dia."""
from flask import Blueprint, abort, g, render_template, request

from erp.seguranca import login_obrigatorio
from erp.services import implantacao as svc
from erp.util import data, hoje

bp = Blueprint("implantacao", __name__)


@bp.get("/implantacao")
@login_obrigatorio()
def inicio():
    if not g.usuario.pode("config"):
        abort(403)
    try:
        d = data(request.args.get("dia")) or hoje()
    except ValueError:
        d = hoje()
    d = min(d, hoje())
    return render_template("implantacao/inicio.html", p=svc.painel(d))
