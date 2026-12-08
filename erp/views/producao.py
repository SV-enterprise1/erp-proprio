"""Desenhos com revisão e peças da OS na oficina (veja erp/services/producao.py)."""
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import Colaborador, DesenhoOS, OrdemServico, PecaOS, db
from erp.seguranca import login_obrigatorio
from erp.services import producao as svc
from erp.views import achar, autor

bp = Blueprint("producao", __name__)


def _privado(r, nome=None):
    """Documento da empresa: o navegador não guarda cópia (computador compartilhado) nem tenta adivinhar o tipo."""
    if nome:
        r.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(nome)}"
    r.headers["Cache-Control"] = "private, no-store"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r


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
    return _privado(Response(conteudo, mimetype=mime), nome)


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
    foco = request.args.get("foco", type=int)
    return render_template("producao/pecas.html", o=o, s=svc.situacao(o), etapas=svc.ETAPAS, edita=_edita(), foco=foco,
                           n_romaneios=len(svc.romaneios(o)),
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


# ---------- etiquetas ----------
@bp.get("/os/<int:oid>/pecas/etiquetas.pdf")
@login_obrigatorio("os_ver")
def etiquetas(oid):
    o = achar(OrdemServico, oid)
    q = PecaOS.query.filter_by(os_id=o.id)
    ids = [int(x) for x in request.args.getlist("peca") if x.isdigit()]
    if ids:
        q = q.filter(PecaOS.id.in_(ids))
    pecas = q.order_by(PecaOS.ordem, PecaOS.id).all()
    if not pecas:
        flash("Sem peças para imprimir.", "erro")
        return redirect(url_for("producao.pecas", oid=o.id))
    try:
        conteudo = svc.etiquetas_pdf(o, pecas, lambda p: url_for("producao.peca", pid=p.id, _external=True),
                                     por_unidade=request.args.get("modo") != "marca")
    except svc.ErroProducao as e:
        flash(str(e), "erro")
        return redirect(url_for("producao.pecas", oid=o.id))
    return _privado(Response(conteudo, mimetype="application/pdf"), f"etiquetas_OS_{o.numero}.pdf")


@bp.get("/peca/<int:pid>")
@login_obrigatorio("os_ver")
def peca(pid):
    """Destino do QR code da etiqueta: abre a lista de peças com esta em destaque, pronta para lançar."""
    p = achar(PecaOS, pid)
    return redirect(url_for("producao.pecas", oid=p.os_id, foco=p.id) + f"#peca-{p.id}")


# ---------- romaneio ----------
@bp.route("/os/<int:oid>/romaneios", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def romaneios(oid):
    o = achar(OrdemServico, oid)
    if request.method == "POST":
        if not _lanca():
            abort(403)
        quantidades = {k[2:]: v for k, v in request.form.items() if k.startswith("q_") and k[2:].isdigit()}
        try:
            r = svc.criar_romaneio(o, quantidades, request.form, autor())
            db.session.commit()
            flash(f"Romaneio {r.numero} emitido. Imprima e mande com a carga, ou colha a assinatura no celular na entrega.",
                  "ok")
            return redirect(url_for("producao.romaneio", rid=r.id))
        except svc.ErroProducao as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("producao.romaneios", oid=o.id))
    pecas = PecaOS.query.filter_by(os_id=o.id).order_by(PecaOS.ordem, PecaOS.id).all()
    from erp.util import hoje
    return render_template("producao/romaneios.html", o=o, lista=svc.romaneios(o), peso=svc.peso_romaneio,
                           prontas=[(p, svc.disponivel(p)) for p in pecas], lanca=_lanca() and o.status == "aberta",
                           hoje=hoje())


@bp.route("/romaneio/<int:rid>", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def romaneio(rid):
    from erp.models import Romaneio
    r = achar(Romaneio, rid)
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "receber":
                if not _lanca():
                    abort(403)
                svc.receber_romaneio(r, request.form.get("nome"), request.form.get("assinatura"))
                flash("Entrega confirmada com a assinatura.", "ok")
            elif acao == "cancelar":
                if not _edita():
                    abort(403)
                svc.cancelar_romaneio(r, autor())
                flash("Romaneio cancelado: as peças voltaram para a expedição.", "ok")
            db.session.commit()
        except svc.ErroProducao as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("producao.romaneio", rid=r.id))
    return render_template("producao/romaneio.html", r=r, o=r.os, peso=svc.peso_romaneio(r), lanca=_lanca(),
                           edita=_edita())


@bp.get("/romaneio/<int:rid>.pdf")
@login_obrigatorio("os_ver")
def romaneio_pdf(rid):
    from erp.models import Romaneio
    r = achar(Romaneio, rid)
    return _privado(Response(svc.romaneio_pdf(r), mimetype="application/pdf"), f"romaneio_{r.numero}.pdf")


@bp.get("/romaneio/<int:rid>/assinatura.png")
@login_obrigatorio("os_ver")
def romaneio_assinatura(rid):
    from erp.models import Romaneio
    r = achar(Romaneio, rid)
    if not r.assinatura:
        abort(404)
    return _privado(Response(r.assinatura, mimetype="image/png"))
