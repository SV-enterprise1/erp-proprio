"""Notificações no celular: ativar neste aparelho, escolher os avisos, testar e ver os aparelhos."""
from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, url_for

from erp.models import PushInscricao, db
from erp.seguranca import login_obrigatorio
from erp.services import avisos as svc, webpush

bp = Blueprint("avisos", __name__)


@bp.route("/avisos", methods=["GET", "POST"])
@login_obrigatorio()
def inicio():
    u = g.usuario
    if request.method == "POST":
        acao = request.form.get("acao") or ""
        if acao == "preferencias":
            svc.salvar_preferencias(u, request.form.getlist("tipo"))
            flash("Avisos salvos.", "ok")
        elif acao == "teste":
            try:
                n = svc.teste(u)
                flash(f"Notificação de teste enviada para {n} aparelho(s).", "ok")
            except svc.ErroAviso as e:
                flash(str(e), "erro")
        elif acao.startswith("remover-"):
            x = PushInscricao.query.filter_by(id=int(acao.rsplit("-", 1)[1]), usuario_id=u.id).first()
            if x:
                db.session.delete(x)
                flash("Aparelho removido.", "ok")
        db.session.commit()
        return redirect(url_for("avisos.inicio"))
    return render_template("avisos.html", tipos=svc.tipos_do_usuario(u), desligados=svc.desligados(u),
                           aparelhos=PushInscricao.query.filter_by(usuario_id=u.id).order_by(PushInscricao.id).all(),
                           chave=webpush.chave_publica_b64())


@bp.post("/avisos/inscrever")
@login_obrigatorio()
def inscrever():
    dados = request.get_json(silent=True) or {}
    try:
        svc.inscrever(g.usuario, dados.get("inscricao"), dados.get("aparelho") or "")
    except svc.ErroAviso as e:
        db.session.rollback()
        return jsonify(ok=False, mensagem=str(e)), 400
    db.session.commit()
    return jsonify(ok=True)


@bp.post("/avisos/desinscrever")
@login_obrigatorio()
def desinscrever():
    dados = request.get_json(silent=True) or {}
    svc.desinscrever(g.usuario, dados.get("endpoint"))
    db.session.commit()
    return jsonify(ok=True)
