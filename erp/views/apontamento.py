"""Apontamento de horas na OS (tela para o celular)."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from erp.models import Colaborador, OrdemServico, OSCusto, db
from erp.seguranca import login_obrigatorio
from erp.services import apontamento as svc
from erp.services.almox import ErroAlmox
from erp.util import hoje
from erp.views import achar

bp = Blueprint("apont", __name__)


def pode_apontar():
    return g.usuario.pode("os") or g.usuario.pode("almoxarifado")


@bp.route("/apontar", methods=["GET", "POST"])
@login_obrigatorio()
def inicio():
    if not pode_apontar():
        flash("Seu usuário não aponta horas.", "erro")
        return redirect(url_for("painel.inicio"))
    custos = svc.cuida_de_custos(g.usuario)
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "apontar":
                c = svc.apontar(request.form, g.usuario)
                flash(f"Apontado: {c.colaborador}, {request.form.get('horas')} h na OS.", "ok")
            elif acao == "excluir":
                c = achar(OSCusto, request.form.get("custo", type=int) or 0)
                svc.excluir(c, g.usuario)
                flash("Apontamento apagado.", "ok")
            elif acao in ("valores", "colaborador"):
                if not custos:
                    abort(403)
                if acao == "valores":
                    svc.salvar_valores(request.form)
                    flash("Valores da hora salvos.", "ok")
                else:
                    svc.novo_colaborador(request.form.get("nome"), request.form.get("setor"),
                                         request.form.get("valor_novo"))
                    flash("Colaborador cadastrado.", "ok")
            db.session.commit()
        except svc.ErroApontamento as e:
            db.session.rollback()
            flash(str(e), "erro")
        except ErroAlmox:  # nome do colaborador curto demais
            db.session.rollback()
            flash("Informe o nome do colaborador.", "erro")
        except (ValueError, ArithmeticError):
            db.session.rollback()
            flash("Confira os valores (como 45,00).", "erro")
        destino = url_for("apont.inicio", os=request.form.get("os") or None,
                          colaborador=request.form.get("colaborador") or None)
        return redirect(destino + ("#valores" if acao in ("valores", "colaborador") else ""))
    abertas = OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.numero.desc()).all()
    do_dia = svc.do_dia(g.usuario)
    numeros = {o.id: o.numero for o in OrdemServico.query.filter(
        OrdemServico.id.in_({c.os_id for c in do_dia})).all()} if do_dia else {}
    return render_template("apontar.html", abertas=abertas, custos=custos, hoje=hoje(),
                           colaboradores=Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all(),
                           do_dia=do_dia, numeros=numeros, os_escolhida=request.args.get("os", type=int),
                           colab_escolhido=request.args.get("colaborador", ""), pode_excluir=svc.pode_excluir)
