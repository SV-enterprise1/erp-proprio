"""Importação por planilha: produtos, saldos de estoque, clientes e fornecedores (veja erp/services/importacao.py)."""
from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.seguranca import login_obrigatorio
from erp.services import importacao as svc
from erp.views import autor

bp = Blueprint("imp", __name__)


def _pode(tipo):
    return all(g.usuario.pode(a) for a in svc.AREAS[tipo])


def _tipos():
    return [t for t in svc.TITULOS if _pode(t)]


@bp.get("/importar")
@login_obrigatorio()
def inicio():
    tipos = _tipos()
    if not tipos:
        flash("Seu usuário não tem acesso a esta área.", "erro")
        return redirect(url_for("painel.inicio"))
    return render_template("importar/inicio.html", tipos=tipos, titulos=svc.TITULOS, colunas=svc.COLUNAS,
                           tipo=request.args.get("tipo") if request.args.get("tipo") in tipos else tipos[0])


@bp.get("/importar/modelo/<tipo>")
@login_obrigatorio()
def modelo(tipo):
    if tipo not in svc.TITULOS or not _pode(tipo):
        abort(404)
    return Response(svc.modelo(tipo),
                    mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=modelo_{tipo}.xlsx"})


@bp.post("/importar/<tipo>")
@login_obrigatorio()
def enviar(tipo):
    if tipo not in svc.TITULOS or not _pode(tipo):
        abort(404)
    arq = request.files.get("arquivo")
    if not arq or not arq.filename:
        flash("Escolha a planilha.", "erro")
        return redirect(url_for("imp.inicio", tipo=tipo))
    gravar = request.form.get("acao") == "importar"
    try:
        linhas, ignoradas = svc.ler(arq.read(), arq.filename, tipo)
    except svc.ErroArquivo as e:
        flash(str(e), "erro")
        return redirect(url_for("imp.inicio", tipo=tipo))
    if not linhas:
        flash("A planilha não tem linhas preenchidas abaixo dos títulos.", "erro")
        return redirect(url_for("imp.inicio", tipo=tipo))
    r = svc.importar(tipo, linhas, autor(), gravar=gravar)
    r.ignoradas = ignoradas
    return render_template("importar/inicio.html", tipos=_tipos(), titulos=svc.TITULOS, colunas=svc.COLUNAS,
                           tipo=tipo, r=r, arquivo=arq.filename)
