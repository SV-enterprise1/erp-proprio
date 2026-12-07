"""Não conformidades (RNC) e o laudo dos ensaios de solda."""
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import EnsaioSolda, NaoConformidade, OrdemServico, Usuario, db
from erp.seguranca import login_obrigatorio
from erp.services import nc as svc
from erp.util import data
from erp.views import achar, autor

bp = Blueprint("nc", __name__)


def _edita():
    return g.usuario.pode("os")


@bp.route("/qualidade/nc", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def lista():
    if request.method == "POST":
        if not _edita():
            abort(403)
        f = request.form
        try:
            x = svc.abrir(f.get("titulo"), f.get("origem"), f.get("descricao"), f.get("os", type=int),
                          f.get("gravidade"), autor())
            db.session.commit()
            return redirect(url_for("nc.ver", nid=x.id))
        except svc.ErroNC as ex:
            db.session.rollback()
            flash(str(ex), "erro")
        return redirect(url_for("nc.lista"))
    status = request.args.get("status", "abertas")
    return render_template("nc/lista.html", p=svc.painel(status=status), status=status, origens=svc.ORIGENS,
                           nomes=svc.STATUS, gravidades=svc.GRAVIDADES, edita=_edita(),
                           abertas_os=OrdemServico.query.filter_by(status="aberta")
                           .order_by(OrdemServico.numero.desc()).limit(200).all())


@bp.route("/qualidade/nc/<int:nid>", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def ver(nid):
    x = achar(NaoConformidade, nid)
    if request.method == "POST":
        if not _edita():
            abort(403)
        f, acao = request.form, request.form.get("acao")
        try:
            if acao == "salvar":
                svc.salvar(x, f, autor())
                if "prazo" in f:
                    svc.definir_prazo(x, data(f.get("prazo")))
                flash("RNC atualizada.", "ok")
            elif acao == "fechar":
                svc.fechar(x, f.get("eficaz") == "1", f.get("verificacao"), autor())
                flash("RNC fechada." if x.status == "fechada" else
                      "A ação não funcionou: a RNC voltou para 'em ação', com prazo novo.", "ok")
            elif acao == "cancelar":
                svc.cancelar(x, f.get("motivo"), autor())
                flash("RNC cancelada.", "ok")
            db.session.commit()
        except (svc.ErroNC, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, svc.ErroNC) else "Data inválida.", "erro")
        return redirect(url_for("nc.ver", nid=x.id))
    from erp.util import hoje
    return render_template("nc/ver.html", x=x, hoje_=hoje(), origens=svc.ORIGENS, nomes=svc.STATUS, gravidades=svc.GRAVIDADES,
                           edita=_edita(), usuarios=Usuario.query.filter_by(ativo=True).order_by(Usuario.nome).all())


@bp.get("/qualidade/ensaio/<int:eid>/laudo")
@login_obrigatorio("os_ver")
def laudo(eid):
    e = achar(EnsaioSolda, eid)
    if not e.arquivo_nome:
        abort(404)
    r = Response(e.arquivo, mimetype=e.arquivo_mime or "application/octet-stream")
    r.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(e.arquivo_nome)}"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Cache-Control"] = "private, no-store"
    return r
