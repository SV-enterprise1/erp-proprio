"""Agenda da equipe: a semana (quem vai para onde) e a minha agenda (no celular de cada um)."""
from datetime import timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from erp.models import AlocacaoEquipe, Colaborador, OrdemServico, Usuario, db
from erp.seguranca import login_obrigatorio
from erp.services import agenda_equipe as svc
from erp.util import data, hoje
from erp.views import achar, autor

bp = Blueprint("agenda", __name__, url_prefix="/agenda")


@bp.route("/", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def semana():
    try:
        inicio = data(request.values.get("semana")) or hoje()
    except ValueError:
        inicio = hoje()
    inicio = svc.segunda(inicio)
    if request.method == "POST":
        if not g.usuario.pode("os"):
            abort(403)
        f, acao = request.form, request.form.get("acao")
        try:
            if acao == "alocar":
                n = svc.alocar([int(x) for x in f.getlist("colaborador")], data(f.get("de")), data(f.get("ate")),
                               f.get("turno", "dia"), f.get("os_id", type=int), f.get("local"), f.get("veiculo"),
                               f.get("saida"), f.get("ferramentas"), f.get("obs"), bool(f.get("sabado")), autor())
                flash(f"{n} dia(s) escalado(s).", "ok")
            elif acao == "remover":
                a = achar(AlocacaoEquipe, f.get("alocacao", type=int) or 0)
                db.session.delete(a)
            elif acao == "copiar":
                flash(f"{svc.copiar_semana(inicio, autor())} escala(s) copiada(s) da semana anterior.", "ok")
            elif acao == "vincular":
                c = achar(Colaborador, f.get("colaborador", type=int) or 0)
                uid = f.get("usuario", type=int)
                c.usuario_id = achar(Usuario, uid).id if uid else None
                flash("Avisos no celular ligados." if uid else "Avisos desligados para este colaborador.", "ok")
            db.session.commit()
        except (svc.ErroAgenda, ValueError) as e:
            db.session.rollback()
            flash(str(e) if isinstance(e, svc.ErroAgenda) else "Confira as datas.", "erro")
        return redirect(url_for("agenda.semana", semana=inicio.isoformat()))
    s = svc.semana(inicio)
    veiculos = sorted({v for (v,) in db.session.query(AlocacaoEquipe.veiculo).filter(AlocacaoEquipe.veiculo != "").distinct().limit(50)})
    return render_template("agenda/semana.html", s=s, onde=svc.onde, turnos=svc.TURNOS, hoje=hoje(), veiculos=veiculos,
                           abertas=OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.numero.desc()).all(),
                           usuarios=Usuario.query.filter_by(ativo=True).order_by(Usuario.nome).all(),
                           anterior=(inicio - timedelta(days=7)).isoformat(), proxima=(inicio + timedelta(days=7)).isoformat())


@bp.get("/minha")
@login_obrigatorio()
def minha():
    c, alocs = svc.minha(g.usuario)
    return render_template("agenda/minha.html", c=c, alocs=alocs, texto=svc.texto, onde=svc.onde, hoje=hoje())
