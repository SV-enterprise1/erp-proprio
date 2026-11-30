"""Certificados de material (corrida/lote da usina): cadastro, arquivo e onde foi usado."""
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import CertificadoMaterial, Fornecedor, OrdemServico, Produto, db
from erp.seguranca import login_obrigatorio
from erp.services import rastreio as svc
from erp.util import data
from erp.views import achar, autor

bp = Blueprint("rastreio", __name__, url_prefix="/estoque/certificados")


def _ver():
    if not (g.usuario.pode("estoque_ver") or g.usuario.pode("compras_ver") or g.usuario.pode("os_ver")):
        abort(403)


def _edita():
    return g.usuario.pode("estoque") or g.usuario.pode("compras") or g.usuario.pode("almoxarifado")


@bp.route("/", methods=["GET", "POST"])
@login_obrigatorio()
def lista():
    _ver()
    if request.method == "POST":
        if not _edita():
            abort(403)
        f = request.form
        try:
            p = achar(Produto, f.get("produto_id", type=int) or 0)
            arq = request.files.get("arquivo")
            c = svc.cadastrar(p, f.get("corrida"), f.get("norma"), f.get("usina"), f.get("nota"),
                              f.get("fornecedor_id", type=int), data(f.get("data")), f.get("obs"),
                              (arq.filename, arq.read()) if arq and arq.filename else None, autor())
            db.session.commit()
            flash(f"Certificado da corrida {c.corrida} cadastrado.", "ok")
            return redirect(url_for("rastreio.ver", cid=c.id))
        except (svc.ErroRastreio, ValueError) as e:
            db.session.rollback()
            flash(str(e) if isinstance(e, svc.ErroRastreio) else "Data inválida.", "erro")
        return redirect(url_for("rastreio.lista"))
    termo = (request.args.get("q") or "").strip()
    q = CertificadoMaterial.query.join(Produto, Produto.id == CertificadoMaterial.produto_id)
    if termo:
        like = f"%{termo}%"
        q = q.filter(db.or_(CertificadoMaterial.corrida.ilike(like), CertificadoMaterial.norma.ilike(like),
                            CertificadoMaterial.nota.ilike(like), Produto.nome.ilike(like),
                            Produto.descricao_tecnica.ilike(like)))
    certs = q.order_by(CertificadoMaterial.id.desc()).limit(300).all()
    produtos = (Produto.query.filter(Produto.ativo.is_(True), Produto.tipo == "materia_prima")
                .order_by(Produto.nome).limit(3000).all()) if _edita() else []
    fornecedores = Fornecedor.query.order_by(Fornecedor.nome).limit(2000).all() if _edita() else []
    return render_template("rastreio/lista.html", certs=certs, termo=termo, produtos=produtos,
                           fornecedores=fornecedores, edita=_edita(), pid=request.args.get("produto", type=int))


@bp.route("/<int:cid>", methods=["GET", "POST"])
@login_obrigatorio()
def ver(cid):
    _ver()
    c = achar(CertificadoMaterial, cid)
    if request.method == "POST":
        if not (_edita() or g.usuario.pode("os")):
            abort(403)
        o = OrdemServico.query.filter_by(numero=request.form.get("os_numero", type=int) or 0).first()
        if o is None:
            flash("OS não encontrada.", "erro")
        else:
            svc.ligar(o, c, autor())
            db.session.commit()
            flash(f"Certificado ligado à OS {o.numero}.", "ok")
        return redirect(url_for("rastreio.ver", cid=c.id))
    return render_template("rastreio/ver.html", c=c, usos=svc.usos(c), edita=_edita() or g.usuario.pode("os"))


@bp.get("/<int:cid>/arquivo")
@login_obrigatorio()
def arquivo(cid):
    _ver()
    c = achar(CertificadoMaterial, cid)
    if not c.arquivo_nome:
        abort(404)
    r = Response(c.arquivo, mimetype=c.arquivo_mime or "application/octet-stream")
    r.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(c.arquivo_nome)}"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r
