"""Máquinas e instrumentos: painel do que vence, cadastro, registros de manutenção e calibração."""
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import Equipamento, Manutencao, db
from erp.seguranca import login_obrigatorio
from erp.services import manutencao as svc
from erp.util import CENTAVO, data, hoje, numero
from erp.views import achar, autor

bp = Blueprint("manut", __name__, url_prefix="/maquinas")


def _ver():
    if not (g.usuario.pode("os") or g.usuario.pode("almoxarifado") or g.usuario.pode("os_ver")):
        abort(403)


def _edita():
    return g.usuario.pode("os") or g.usuario.pode("almoxarifado")


@bp.route("/", methods=["GET", "POST"])
@login_obrigatorio()
def inicio():
    _ver()
    if request.method == "POST":
        if not _edita():
            abort(403)
        try:
            e = svc.salvar_equipamento(None, request.form)
            db.session.commit()
            return redirect(url_for("manut.ver", eid=e.id))
        except svc.ErroManutencao as ex:
            db.session.rollback()
            flash(str(ex), "erro")
        return redirect(url_for("manut.inicio"))
    return render_template("manut/inicio.html", p=svc.painel(), tipos=svc.TIPOS, sugestoes=svc.SUGESTOES,
                           edita=_edita())


@bp.route("/<int:eid>", methods=["GET", "POST"])
@login_obrigatorio()
def ver(eid):
    _ver()
    e = achar(Equipamento, eid)
    if request.method == "POST":
        if not _edita():
            abort(403)
        f, acao = request.form, request.form.get("acao")
        try:
            if acao == "registro":
                custo = numero(f.get("custo"), CENTAVO, None) if (f.get("custo") or "").strip() else None
                arq = request.files.get("arquivo")
                svc.registrar(e, f.get("tipo"), data(f.get("data")) or hoje(), f.get("descricao"),
                              f.get("responsavel"), custo, f.get("resultado", ""), f.get("certificado_numero"),
                              data(f.get("proxima")), (arq.filename, arq.read()) if arq and arq.filename else None,
                              bool(f.get("lancar")) and g.usuario.pode("financeiro"), autor())
                flash("Registro salvo.", "ok")
            elif acao == "parar":
                e.parado, e.parado_motivo = True, " ".join((f.get("motivo") or "").split())[:200] or "Quebrado"
            elif acao == "liberar":
                e.parado, e.parado_motivo = False, ""
            elif acao == "dados":
                svc.salvar_equipamento(e, f)
                flash("Dados salvos.", "ok")
            elif acao == "desativar":
                e.ativo = not e.ativo
            db.session.commit()
        except (svc.ErroManutencao, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, svc.ErroManutencao) else "Confira a data e o valor.", "erro")
        return redirect(url_for("manut.ver", eid=e.id))
    registros = (Manutencao.query.filter_by(equipamento_id=e.id)
                 .order_by(Manutencao.data.desc(), Manutencao.id.desc()).all())
    return render_template("manut/ver.html", e=e, s=svc.situacao(e), registros=registros, tipos=svc.TIPOS,
                           nomes=svc.REGISTROS, edita=_edita(), hoje=hoje())


@bp.get("/registro/<int:mid>/arquivo")
@login_obrigatorio()
def arquivo(mid):
    _ver()
    m = achar(Manutencao, mid)
    if not m.arquivo_nome:
        abort(404)
    r = Response(m.arquivo, mimetype=m.arquivo_mime or "application/octet-stream")
    r.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(m.arquivo_nome)}"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r
