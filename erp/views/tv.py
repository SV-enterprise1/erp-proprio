"""Painel da oficina (TV): o link sem login e a tela que gera/troca o link."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from erp.models import Empresa, db
from erp.seguranca import login_obrigatorio
from erp.services import painel_tv as svc

bp = Blueprint("tv", __name__)
CABECALHOS = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"}


@bp.get("/tv/<token>")
def painel(token):
    e = svc.achar(token)
    if e is None:
        abort(404)
    return render_template("tv/painel.html", e=e, r=svc.dados()), 200, CABECALHOS


@bp.route("/oficina/tv", methods=["GET", "POST"])
@login_obrigatorio("os")
def config():
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        if request.form.get("acao") == "trocar":
            e.tv_token = None
        svc.garantir_token(e)
        db.session.commit()
        flash("Link da TV pronto." if request.form.get("acao") != "trocar" else "Link trocado: o antigo parou de funcionar.", "ok")
        return redirect(url_for("tv.config"))
    link = url_for("tv.painel", token=e.tv_token, _external=True) if e.tv_token else ""
    return render_template("tv/config.html", link=link)
