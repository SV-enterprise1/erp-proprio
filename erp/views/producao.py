"""Desenhos com revisão e peças da OS na oficina (veja erp/services/producao.py)."""
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import Colaborador, DesenhoOS, OrdemServico, PecaOS, db
from erp.seguranca import login_obrigatorio
from erp.services import producao as svc
from erp.views import achar, autor

bp = Blueprint("producao", __name__)


def _edita():
    return g.usuario.pode("os")


def _lanca():
    return g.usuario.pode("os") or g.usuario.pode("almoxarifado")


@bp.route("/os/<int:oid>/desenhos", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def desenhos(oid):
    o = achar(OrdemServico, oid)
    if request.method == "POST":
        if not _edita():
            abort(403)
        arq = request.files.get("arquivo")
        try:
            d, anterior = svc.enviar_desenho(o, request.form, (arq.filename, arq.read()) if arq and arq.filename else None,
                                             autor())
            db.session.commit()
            flash(f"Desenho {d.codigo} rev. {d.revisao} anexado." +
                  (f" A rev. {anterior.revisao} ficou obsoleta e a equipe foi avisada." if anterior else ""), "ok")
        except svc.ErroProducao as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("producao.desenhos", oid=o.id))
    return render_template("producao/desenhos.html", o=o, grupos=svc.desenhos(o), edita=_edita(),
                           usos={p.desenho for p in PecaOS.query.filter_by(os_id=o.id).all() if p.desenho})


@bp.get("/desenho/<int:did>")
@login_obrigatorio("os_ver")
def baixar(did):
    d = achar(DesenhoOS, did)
    conteudo, mime, nome = svc.arquivo_para_baixar(d)
    r = Response(conteudo, mimetype=mime)
    r.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(nome)}"
    return r


@bp.route("/os/<int:oid>/pecas", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def pecas(oid):
    o = achar(OrdemServico, oid)
    if request.method == "POST":
        f, acao = request.form, request.form.get("acao")
        ancora = ""
        try:
            if acao == "adicionar":
                if not _edita():
                    abort(403)
                novas, atualizadas, erros = svc.adicionar_pecas(o, f.get("lista"), f.getlist("etapas"), autor())
                if erros:
                    db.session.rollback()
                    flash("Nada foi gravado. Corrija: " + "; ".join(f"linha {n}: {m}" for n, m in erros[:8]), "erro")
                    return redirect(url_for("producao.pecas", oid=o.id))
                flash(f"{novas} peça(s) nova(s), {atualizadas} atualizada(s).", "ok")
            elif acao == "avancar":
                if not _lanca():
                    abort(403)
                if o.status != "aberta":
                    raise svc.ErroProducao("A OS não está aberta.")
                p = achar(PecaOS, f.get("peca", type=int) or 0)
                if p.os_id != o.id:
                    abort(404)
                a = svc.avancar(p, f.get("etapa"), f.get("quantidade"), f.get("colaborador", type=int), autor())
                flash(f"{p.marca}: {a.quantidade:+d} em {svc.ETAPAS[a.etapa].lower()}.", "ok")
                ancora = f"#peca-{p.id}"
            elif acao == "remover":
                if not _edita():
                    abort(403)
                p = achar(PecaOS, f.get("peca", type=int) or 0)
                if p.os_id != o.id:
                    abort(404)
                svc.remover_peca(p)
                flash("Peça removida.", "ok")
            db.session.commit()
        except svc.ErroProducao as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("producao.pecas", oid=o.id) + ancora)
    return render_template("producao/pecas.html", o=o, s=svc.situacao(o), etapas=svc.ETAPAS, edita=_edita(),
                           lanca=_lanca() and o.status == "aberta",
                           colaboradores=Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all())


@bp.get("/oficina")
@login_obrigatorio("os_ver")
def oficina():
    """As OS abertas que têm lista de peças, com o andamento: a porta de entrada da oficina pelo celular."""
    ids = {oid for (oid,) in db.session.query(PecaOS.os_id).distinct()}
    lista = [o for o in OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.previsao.nullslast(),
                                                                               OrdemServico.numero).all()
             if o.id in ids]
    return render_template("producao/oficina.html", linhas=[(o, svc.situacao(o)) for o in lista],
                           etapas=svc.ETAPAS)
