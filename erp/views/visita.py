"""Visita técnica: tela do celular (funciona sem internet), envio, lista e a visita no sistema."""
from flask import Blueprint, Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

from erp.models import OrdemServico, VisitaFoto, VisitaTecnica, db
from erp.seguranca import login_obrigatorio
from erp.services import visita as svc
from erp.views import achar, autor

bp = Blueprint("visita", __name__)


def _pode():
    return g.usuario and (g.usuario.pode("os") or g.usuario.pode("vendas") or g.usuario.pode("os_ver"))


@bp.get("/visita")
def campo():
    # sem dados da empresa: a página fica guardada no aparelho; as OS e o token vêm de /api/campo/dados
    return render_template("visita/campo.html"), 200, {"Cache-Control": "no-cache"}


@bp.post("/api/visitas/enviar")
def enviar():
    if not g.usuario:
        return jsonify({"erro": "login", "mensagem": "Entre no sistema para enviar as visitas."}), 401
    if not _pode():
        return jsonify({"erro": "permissao", "mensagem": "Seu usuário não registra visitas."}), 403
    try:
        v, nova = svc.receber(g.usuario, request.get_json(silent=True) or {})
        db.session.commit()
    except (svc.ErroVisita, ValueError) as e:
        db.session.rollback()
        return jsonify({"erro": "envio", "mensagem": str(e) if isinstance(e, svc.ErroVisita) else "Dados inválidos."}), 400
    return jsonify({"ok": True, "id": v.id, "nova": nova, "url": url_for("visita.ver", vid=v.id)})


@bp.get("/visitas")
@login_obrigatorio()
def lista():
    if not _pode():
        abort(403)
    visitas = VisitaTecnica.query.order_by(VisitaTecnica.data.desc(), VisitaTecnica.id.desc()).limit(300).all()
    return render_template("visita/lista.html", visitas=visitas)


@bp.route("/visitas/<int:vid>", methods=["GET", "POST"])
@login_obrigatorio()
def ver(vid):
    if not _pode():
        abort(403)
    v = achar(VisitaTecnica, vid)
    if request.method == "POST":
        if not g.usuario.pode("os"):
            abort(403)
        try:
            if request.form.get("acao") == "criar_os":
                o = svc.criar_os(v, autor())
                db.session.commit()
                flash(f"OS {o.numero} aberta com as fotos e o croqui da visita.", "ok")
                return redirect(url_for("almox.ver", oid=o.id))
            o = OrdemServico.query.filter_by(numero=request.form.get("os_numero", type=int) or 0).first()
            if o is None:
                raise svc.ErroVisita("OS não encontrada.")
            svc.ligar(v, o, autor())
            db.session.commit()
            flash(f"Visita ligada à OS {o.numero}.", "ok")
        except svc.ErroVisita as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("visita.ver", vid=v.id))
    return render_template("visita/ver.html", v=v, medidas=svc.medidas(v), texto=svc.texto(v))


@bp.get("/visitas/<int:vid>/foto/<int:fid>")
@login_obrigatorio()
def foto(vid, fid):
    if not _pode():
        abort(403)
    f = achar(VisitaFoto, fid)
    if f.visita_id != vid:
        abort(404)
    return Response(f.conteudo, mimetype=f.mime, headers={"Cache-Control": "private, max-age=3600"})


@bp.get("/visitas/<int:vid>/croqui")
@login_obrigatorio()
def croqui(vid):
    if not _pode():
        abort(403)
    v = achar(VisitaTecnica, vid)
    if not v.croqui:
        abort(404)
    return Response(v.croqui, mimetype="image/png", headers={"Cache-Control": "private, max-age=3600"})
