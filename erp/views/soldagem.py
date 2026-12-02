"""Soldagem: EPS, qualificação dos soldadores (RQS) com validade, e a capacidade da oficina."""
from datetime import datetime, timedelta
from decimal import Decimal
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import (Colaborador, ConsumivelSolda, Empresa, ProcedimentoSolda, Produto, QualificacaoSoldador,
                        agora_utc, db)
from erp.seguranca import login_obrigatorio
from erp.services import capacidade as svc_cap
from erp.services import soldagem as svc
from erp.util import MILESIMO, data, numero
from erp.views import achar, autor

bp = Blueprint("solda", __name__)


def _pode_ver():
    if not (g.usuario.pode("os") or g.usuario.pode("os_ver") or g.usuario.pode("almoxarifado")):
        abort(403)


def _arq(nome):
    a = request.files.get(nome)
    return (a.filename, a.read()) if a and a.filename else None


def _documento(obj):
    if not obj.arquivo_nome:
        abort(404)
    r = Response(obj.arquivo, mimetype=obj.arquivo_mime or "application/octet-stream")
    r.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(obj.arquivo_nome)}"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r


@bp.route("/soldagem", methods=["GET", "POST"])
@login_obrigatorio()
def inicio():
    _pode_ver()
    if request.method == "POST":
        f, acao = request.form, request.form.get("acao")
        # o registro da estufa é do almoxarifado também; o resto (EPS, RQS, consumíveis) só de quem cuida das OS
        if not (g.usuario.pode("os") or (acao == "estufa" and g.usuario.pode("almoxarifado"))):
            abort(403)
        ancora = ""
        try:
            if acao == "eps":
                eps = achar(ProcedimentoSolda, f.get("eps", type=int)) if f.get("eps") else None
                eps = svc.salvar_eps(f, _arq("documento"), eps)
                flash(f"EPS {eps.codigo} salva.", "ok")
                ancora = "#eps"
            elif acao == "eps_ativa":
                eps = achar(ProcedimentoSolda, f.get("eps", type=int) or 0)
                eps.ativo = not eps.ativo
                ancora = "#eps"
            elif acao == "qualificacao":
                c = achar(Colaborador, f.get("colaborador", type=int) or 0)
                svc.registrar_qualificacao(c, f, data(f.get("realizado_em")), data(f.get("valido_ate")),
                                           _arq("documento"))
                flash(f"Qualificação de {c.nome} registrada.", "ok")
                ancora = f"#s{c.id}"
            elif acao == "qualificacao_ativa":
                q = achar(QualificacaoSoldador, f.get("qualificacao", type=int) or 0)
                q.ativa = not q.ativa
                ancora = f"#s{q.colaborador_id}"
            elif acao == "consumivel":
                c = achar(ConsumivelSolda, f.get("id", type=int)) if f.get("id") else None
                c = svc.salvar_consumivel(f, c)
                flash(f"{c.produto.nome} salvo como consumível de solda.", "ok")
                ancora = "#consumiveis"
            elif acao == "consumivel_ativo":
                c = achar(ConsumivelSolda, f.get("id", type=int) or 0)
                c.ativo = not c.ativo
                ancora = "#consumiveis"
            elif acao == "estufa":
                quando = None
                if (f.get("quando") or "").strip():
                    quando = datetime.fromisoformat(f["quando"]) + timedelta(hours=3)  # Brasília → UTC
                r = svc.registrar_estufa(f, quando, autor())
                flash("Registro da estufa salvo." if r.dentro_faixa else
                      f"Registro salvo, mas FORA da faixa ({svc.faixa(r.consumivel)}): este lote não fica liberado.",
                      "ok" if r.dentro_faixa else "erro")
                ancora = "#estufa"
            elif acao == "sinete":
                c = achar(Colaborador, f.get("colaborador", type=int) or 0)
                c.sinete = " ".join((f.get("sinete") or "").split())[:20]
                ancora = f"#s{c.id}"
            db.session.commit()
        except (svc.ErroSoldagem, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, svc.ErroSoldagem) else "Data ou número inválido.", "erro")
        return redirect(url_for("solda.inicio") + ancora)
    return render_template("solda/inicio.html", soldadores=svc.soldadores(), alertas=svc.alertas(),
                           eps=ProcedimentoSolda.query.order_by(ProcedimentoSolda.ativo.desc(),
                                                                ProcedimentoSolda.codigo).all(),
                           colaboradores=Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all(),
                           processos=svc.PROCESSOS, normas=svc.NORMAS, edita=g.usuario.pode("os"),
                           consumiveis=svc.consumiveis(ativos=False), tipos_consumivel=svc.TIPOS_CONSUMIVEL,
                           sugestoes=svc.SUGESTOES, estufa=svc.estufa_recente(), faixa=svc.faixa,
                           lotes={c.id: svc.lotes(c) for c in svc.consumiveis()},
                           produtos=Produto.query.filter(Produto.ativo.is_(True)).order_by(Produto.nome).limit(2000).all()
                           if g.usuario.pode("os") else [],
                           registra_estufa=g.usuario.pode("os") or g.usuario.pode("almoxarifado"),
                           agora_br=(agora_utc() - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M"))


@bp.get("/soldagem/eps/<int:eid>/documento")
@login_obrigatorio()
def eps_documento(eid):
    _pode_ver()
    return _documento(achar(ProcedimentoSolda, eid))


@bp.get("/soldagem/qualificacao/<int:qid>/documento")
@login_obrigatorio()
def qualificacao_documento(qid):
    _pode_ver()
    return _documento(achar(QualificacaoSoldador, qid))


@bp.route("/os/capacidade", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def capacidade():
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        if not g.usuario.pode("os"):
            abort(403)
        f = request.form
        try:
            if f.get("acao") == "config":
                h = numero(f.get("horas_pessoa"), Decimal("0.1")) if (f.get("horas_pessoa") or "").strip() else None
                if h is not None and not (1 <= h <= 80):
                    raise ValueError
                e.horas_pessoa_semana = h
                na = {int(x) for x in f.getlist("na_producao") if x.isdigit()}
                for c in Colaborador.query.filter_by(ativo=True).all():
                    c.na_producao = c.id in na
                db.session.commit()
                flash("Capacidade da equipe salva.", "ok")
        except ValueError:
            db.session.rollback()
            flash("Horas por pessoa: use um número entre 1 e 80.", "erro")
        return redirect(url_for("solda.capacidade"))
    nova, kg, erro = None, None, ""
    hkg, base_hkg = svc_cap.horas_por_kg()
    try:
        if (request.args.get("horas") or "").strip():
            nova = numero(request.args.get("horas"), MILESIMO)
        elif (request.args.get("kg") or "").strip():
            kg = numero(request.args.get("kg"), MILESIMO)
            if hkg is None:
                erro = "Ainda não há OS encerradas com peso e horas apontadas suficientes para estimar pelo peso."
            else:
                nova = (kg * hkg).quantize(Decimal("0.1"))
    except ValueError:
        erro = "Número inválido."
    if nova is not None and nova <= 0:
        nova, erro = None, "Informe as horas ou o peso da obra."
    r = svc_cap.montar(e, nova_horas=nova)
    return render_template("os/capacidade.html", r=r, e=e, args=request.args, kg=kg, hkg=hkg, base_hkg=base_hkg,
                           erro=erro, edita=g.usuario.pode("os"),
                           colaboradores=Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all())

