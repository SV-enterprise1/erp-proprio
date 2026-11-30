"""Segurança do trabalho: painel do que vence, ficha do colaborador (EPI com assinatura e treinamentos)."""
from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import Colaborador, EpiEntrega, Treinamento, db
from erp.seguranca import login_obrigatorio
from erp.services import sst as svc
from erp.util import data, hoje
from erp.views import achar, autor

bp = Blueprint("sst", __name__, url_prefix="/seguranca")


def _pode():
    if not (g.usuario.pode("os") or g.usuario.pode("almoxarifado")):
        abort(403)


@bp.route("/", methods=["GET", "POST"])
@login_obrigatorio()
def inicio():
    _pode()
    if request.method == "POST":
        nome = " ".join((request.form.get("nome") or "").split())[:120]
        if not nome:
            flash("Informe o nome do colaborador.", "erro")
            return redirect(url_for("sst.inicio"))
        c = Colaborador.query.filter(db.func.lower(Colaborador.nome) == nome.lower()).first()
        if c is None:
            c = Colaborador(nome=nome, setor=" ".join((request.form.get("setor") or "").split())[:60])
            db.session.add(c)
            db.session.commit()
        return redirect(url_for("sst.colaborador", cid=c.id))
    return render_template("sst/inicio.html", p=svc.painel())


@bp.route("/colaborador/<int:cid>", methods=["GET", "POST"])
@login_obrigatorio()
def colaborador(cid):
    _pode()
    c = achar(Colaborador, cid)
    if request.method == "POST":
        f, acao = request.form, request.form.get("acao")
        ancora = ""
        try:
            if acao == "epi":
                svc.entregar_epi(c, f.get("item"), f.get("ca"), f.get("quantidade"), data(f.get("entregue_em")),
                                 f.get("troca_dias"), f.get("motivo"), f.get("assinatura"), autor())
                flash("Entrega de EPI registrada com a assinatura.", "ok")
                ancora = "#epi"
            elif acao == "devolver":
                x = achar(EpiEntrega, f.get("entrega", type=int) or 0)
                if x.colaborador_id != c.id:
                    abort(404)
                x.devolvido_em = hoje()
                ancora = "#epi"
            elif acao == "treinamento":
                if not g.usuario.pode("os"):
                    abort(403)
                arq = request.files.get("certificado")
                svc.registrar_treinamento(c, f.get("nome"), data(f.get("realizado_em")), f.get("validade_meses"),
                                          f.get("carga_horaria"), f.get("instituicao"),
                                          (arq.filename, arq.read()) if arq and arq.filename else None)
                flash("Treinamento registrado.", "ok")
                ancora = "#treinamentos"
            elif acao == "excluir_treinamento":
                if not g.usuario.pode("os"):
                    abort(403)
                t = achar(Treinamento, f.get("treinamento", type=int) or 0)
                if t.colaborador_id != c.id:
                    abort(404)
                db.session.delete(t)
                ancora = "#treinamentos"
            elif acao == "setor":
                c.setor = " ".join((f.get("setor") or "").split())[:60]
            db.session.commit()
        except (svc.ErroSST, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, svc.ErroSST) else "Data inválida.", "erro")
        return redirect(url_for("sst.colaborador", cid=c.id) + ancora)
    entregas = (EpiEntrega.query.filter_by(colaborador_id=c.id)
                .order_by(EpiEntrega.entregue_em.desc(), EpiEntrega.id.desc()).limit(200).all())
    return render_template("sst/colaborador.html", c=c, s=svc.situacao_colaborador(c), entregas=entregas,
                           epis=svc.EPIS, treinos=svc.TREINAMENTOS, motivos=svc.MOTIVOS, hoje=hoje())


@bp.get("/colaborador/<int:cid>/ficha.pdf")
@login_obrigatorio()
def ficha(cid):
    _pode()
    c = achar(Colaborador, cid)
    return Response(svc.ficha_pdf(c), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="ficha_epi_{c.id}.pdf"'})


@bp.get("/treinamento/<int:tid>/certificado")
@login_obrigatorio()
def certificado(tid):
    from urllib.parse import quote
    _pode()
    t = achar(Treinamento, tid)
    if not t.arquivo_nome:
        abort(404)
    r = Response(t.arquivo, mimetype=t.arquivo_mime or "application/octet-stream")
    r.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(t.arquivo_nome)}"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r
