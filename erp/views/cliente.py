"""Página do cliente (sem login): vê a proposta, baixa o PDF e aprova ou recusa."""
from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for

from erp.models import Empresa, agora_utc, db
from erp.services import proposta as svc

bp = Blueprint("cliente", __name__)
CABECALHOS = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"}


@bp.route("/proposta/<token>", methods=["GET", "POST"])
def proposta(token):
    o = svc.achar(token)
    if o is None:
        abort(404)
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "aceitar" and not request.form.get("concordo"):
            flash('Marque "Li e aprovo a proposta" para aprovar.', "erro")
            return redirect(url_for("cliente.proposta", token=token))
        try:
            svc.responder(o, acao == "aceitar", request.form.get("nome"), request.form.get("doc"),
                          request.form.get("obs"), request.remote_addr or "")
        except svc.ErroProposta as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(url_for("cliente.proposta", token=token))
        db.session.commit()
        flash("Proposta aprovada. Obrigado! Entraremos em contato para os próximos passos." if acao == "aceitar"
              else "Resposta registrada. Obrigado pelo retorno.", "ok")
        return redirect(url_for("cliente.proposta", token=token))
    if o.proposta_aberta_em is None:
        o.proposta_aberta_em = agora_utc()
        db.session.commit()
    e = db.session.get(Empresa, o.empresa_id)
    return render_template("cliente/proposta.html", o=o, e=e, vencida=svc.vencida(o), valida_ate=svc.valida_ate(o),
                           token=token), 200, CABECALHOS


@bp.get("/proposta/<token>/pdf")
def proposta_pdf(token):
    o = svc.achar(token)
    if o is None:
        abort(404)
    e = db.session.get(Empresa, o.empresa_id)
    try:
        conteudo = svc.gerar_pdf(o, e, registrar=False)
    except svc.ErroProposta:
        abort(404)
    return Response(conteudo, mimetype="application/pdf",
                    headers={**CABECALHOS, "Content-Disposition": f"inline; filename=proposta_{o.numero}.pdf"})
