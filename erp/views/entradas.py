"""Notas de fornecedores: importar XML/ZIP, buscar na SEFAZ, conferir os itens e dar entrada."""
from flask import Blueprint, Response, current_app, flash, redirect, render_template, request, url_for

from erp.models import NotaEntrada, db
from erp.seguranca import login_obrigatorio
from erp.services import almox, entrada as svc
from erp.services.correspondencia import ia_ligada
from erp.views import achar, autor
from erp.views.cadastros import UNIDADES

bp = Blueprint("entrada", __name__, url_prefix="/compras/notas")


@bp.get("/")
@login_obrigatorio("compras")
def lista():
    status = request.args.get("status", "abertas")
    q = NotaEntrada.query
    if status == "abertas":
        q = q.filter(NotaEntrada.status.in_(("resumo", "pendente")))
    elif status in svc.STATUS:
        q = q.filter_by(status=status)
    from erp.services import fiscal
    return render_template("entradas/lista.html", notas=q.order_by(NotaEntrada.emissao.desc(), NotaEntrada.id.desc())
                           .limit(300).all(), status=status, nomes=svc.STATUS, cfg=fiscal.config())


@bp.post("/importar")
@login_obrigatorio("compras")
def importar():
    arquivos = request.files.getlist("arquivos")
    novas = repetidas = 0
    erros = []
    for arq in arquivos:
        if not arq or not arq.filename:
            continue
        a, b, e = svc.importar_arquivo(arq.filename, arq.read(), autor())
        novas, repetidas, erros = novas + a, repetidas + b, erros + e
    db.session.commit()
    if novas or repetidas:
        flash(f"{novas} nota(s) importada(s)" + (f", {repetidas} já estavam no sistema" if repetidas else "") + ".", "ok")
    for e in erros[:10]:
        flash(e, "erro")
    if not (novas or repetidas or erros):
        flash("Escolha um ou mais arquivos .xml (ou um .zip).", "erro")
    return redirect(url_for("entrada.lista"))


@bp.post("/sefaz")
@login_obrigatorio("compras")
def sefaz():
    ok, msg = svc.buscar_na_sefaz(autor())
    db.session.commit()
    flash(msg, "ok" if ok else "erro")
    return redirect(url_for("entrada.lista"))


@bp.route("/<int:nid>", methods=["GET", "POST"])
@login_obrigatorio("compras")
def ver(nid):
    n = achar(NotaEntrada, nid)
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "lancar":
            try:
                c = svc.lancar(n, request.form, autor())
            except svc.ErroEntrada as e:
                db.session.rollback()
                flash(str(e), "erro")
                return redirect(url_for("entrada.ver", nid=n.id))
            db.session.commit()
            flash(f"NF {n.numero} lançada: compra #{c.numero} recebida na OS {c.os.numero}, estoque e contas a pagar "
                  "atualizados.", "ok")
            return redirect(url_for("compras.ver", cid=c.id))
        if acao == "ignorar" and n.status in ("pendente", "resumo"):
            n.status = "ignorada"
            flash("Nota marcada como ignorada (não entra no estoque).", "ok")
        elif acao == "reabrir" and n.status == "ignorada":
            n.status = "pendente" if n.xml else "resumo"
        elif acao == "baixar":
            ok, msg = svc.baixar_xml(n, autor())
            flash(msg, "ok" if ok else "erro")
        db.session.commit()
        return redirect(url_for("entrada.ver", nid=n.id))
    if n.status == "resumo" or not n.xml:
        return render_template("entradas/ver.html", n=n, dados=None, linhas=[], avisos=[], nomes=svc.STATUS)
    usar_ia = request.args.get("ia") == "1"
    dados, linhas, avisos = svc.conferencia(n, usar_ia=usar_ia)
    if usar_ia:
        db.session.rollback()  # a conferência só sugere; nada é gravado
    from erp.models import Produto
    return render_template("entradas/ver.html", n=n, dados=dados, linhas=linhas, avisos=avisos, nomes=svc.STATUS,
                           abertas=almox.abertas(), pedidos=svc.pedidos_abertos(n), unidades=UNIDADES,
                           tipos=almox.TIPOS_PRODUTO, ia=ia_ligada(), usou_ia=usar_ia,
                           todos=Produto.query.filter(Produto.ativo.is_(True)).order_by(Produto.nome).all(),
                           custo=svc.custo_do_item)


@bp.get("/<int:nid>/xml")
@login_obrigatorio("compras")
def xml(nid):
    n = achar(NotaEntrada, nid)
    if not n.xml:
        return redirect(url_for("entrada.ver", nid=n.id))
    return Response(n.xml, mimetype="application/xml",
                    headers={"Content-Disposition": f"attachment; filename=NFe{n.chave}.xml"})
