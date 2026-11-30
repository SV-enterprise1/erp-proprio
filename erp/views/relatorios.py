from flask import Blueprint, Response, g, render_template, request

from erp.seguranca import login_obrigatorio
from erp.services import relatorios as svc
from erp.util import data, hoje

bp = Blueprint("rel", __name__, url_prefix="/relatorios")


def _periodo():
    try:
        ate = data(request.args.get("ate"), hoje())
        de = data(request.args.get("de"), ate.replace(day=1))
    except ValueError:
        ate = hoje()
        de = ate.replace(day=1)
    return de, ate


@bp.get("/")
@login_obrigatorio("relatorios")
def lucro():
    de, ate = _periodo()
    grupo = request.args.get("por", "produto")
    grupo = grupo if grupo in ("produto", "categoria", "cliente", "vendedor") else "produto"
    r = svc.lucro(de, ate, g.usuario.empresa_id)
    if request.args.get("planilha"):
        return Response(svc.planilha(r, de, ate),
                        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename=lucro_{de}_{ate}.xlsx"})
    return render_template("rel/lucro.html", r=r, de=de, ate=ate, grupo=grupo)


@bp.get("/resumo-semanal")
@login_obrigatorio()
def resumo_semanal():
    from flask import flash, g, redirect, url_for

    from erp.services import resumo_semanal as svc
    if not (g.usuario.pode("relatorios") or g.usuario.pode("config")):
        flash("O resumo da semana é para o dono e a gerência.", "erro")
        return redirect(url_for("painel.inicio"))
    return render_template("rel/resumo_semanal.html", r=svc.montar(g.usuario))


@bp.get("/dre-mensal")
@login_obrigatorio()
def dre_mensal():
    from flask import flash, redirect, url_for

    from erp.services import dre_mensal as svc_dre
    if not (g.usuario.pode("financeiro") or g.usuario.pode("relatorios")):
        flash("O DRE é do financeiro e da gerência.", "erro")
        return redirect(url_for("painel.inicio"))
    meses = request.args.get("meses", type=int) or 12
    meses = meses if meses in (3, 6, 12, 24) else 12
    r = svc_dre.calcular(meses)
    if request.args.get("planilha"):
        return Response(svc_dre.planilha(r),
                        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": "attachment; filename=dre_mensal.xlsx"})
    return render_template("rel/dre_mensal.html", r=r, meses=meses, linhas=svc_dre.LINHAS)
