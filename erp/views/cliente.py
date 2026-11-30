"""Página do cliente (sem login): vê a proposta, baixa o PDF e aprova ou recusa."""
from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for

from erp.models import Empresa, agora_utc, db
from erp.seguranca import excedeu
from erp.services import proposta as svc

bp = Blueprint("cliente", __name__)
CABECALHOS = {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"}


@bp.route("/proposta/<token>", methods=["GET", "POST"])
def proposta(token):
    o = svc.achar(token)
    if o is None:
        abort(404)
    if request.method == "POST" and excedeu(f"cliente:{request.endpoint}:{token}"):
        flash("Muitos envios em pouco tempo por este link. Tente de novo mais tarde.", "erro")
        return redirect(request.path)
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "aceitar" and not request.form.get("concordo"):
            flash('Marque "Li e aprovo a proposta" para aprovar.', "erro")
            return redirect(url_for("cliente.proposta", token=token))
        try:
            svc.responder(o, acao == "aceitar", request.form.get("nome"), request.form.get("doc"),
                          request.form.get("obs"), request.remote_addr or "")
        except svc.ErroProposta as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(url_for("cliente.proposta", token=token))
        db.session.commit()
        flash("Proposta aprovada. Obrigado! Entraremos em contato para os próximos passos." if acao == "aceitar"
              else "Resposta registrada. Obrigado pelo retorno.", "ok")
        return redirect(url_for("cliente.proposta", token=token))
    if o.proposta_aberta_em is None:
        o.proposta_aberta_em = agora_utc()
        db.session.commit()
    e = db.session.get(Empresa, o.empresa_id)
    return render_template("cliente/proposta.html", o=o, e=e, vencida=svc.vencida(o), valida_ate=svc.valida_ate(o),
                           token=token), 200, CABECALHOS


@bp.get("/proposta/<token>/pdf")
def proposta_pdf(token):
    o = svc.achar(token)
    if o is None:
        abort(404)
    e = db.session.get(Empresa, o.empresa_id)
    try:
        conteudo = svc.gerar_pdf(o, e, registrar=False)
    except svc.ErroProposta:
        abort(404)
    return Response(conteudo, mimetype="application/pdf",
                    headers={**CABECALHOS, "Content-Disposition": f"inline; filename=proposta_{o.numero}.pdf"})


# ---------- acompanhamento da obra ----------
@bp.route("/acompanhar/<token>", methods=["GET", "POST"])
def acompanhar(token):
    from erp.services import anexos, portal
    o = portal.achar(token)
    if o is None:
        abort(404)
    if request.method == "POST" and excedeu(f"cliente:{request.endpoint}:{token}"):
        flash("Muitos envios em pouco tempo por este link. Tente de novo mais tarde.", "erro")
        return redirect(request.path)
    if request.method == "POST" and request.form.get("acao") == "chamado":
        from erp.services import garantia
        fotos = [(a.filename, a.read()) for a in request.files.getlist("fotos") if a and a.filename][:garantia.MAX_FOTOS]
        try:
            garantia.abrir(o, request.form.get("descricao"), request.form.get("nome"), request.form.get("telefone"), fotos)
            db.session.commit()
            flash("Chamado aberto. Vamos falar com você em breve.", "ok")
        except garantia.ErroGarantia as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("cliente.acompanhar", token=token) + "#garantia")
    if request.method == "POST" and request.form.get("acao") == "avaliar":
        from erp.services import avaliacao
        try:
            avaliacao.registrar(o, request.form.get("nota"), request.form.get("comentario"), request.form.get("nome"),
                                request.form.get("publicar"))
            db.session.commit()
            flash("Obrigado pela avaliação!", "ok")
        except avaliacao.ErroAvaliacao as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("cliente.acompanhar", token=token) + "#avaliar")
    if request.method == "POST":
        try:
            portal.assinar(o, request.form.get("nome"), request.form.get("doc"), request.form.get("obs"),
                           request.form.get("assinatura"), request.remote_addr or "")
        except (portal.ErroPortal, anexos.ErroAnexo) as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(url_for("cliente.acompanhar", token=token) + "#entrega")
        db.session.commit()
        flash("Entrega confirmada. Obrigado! O termo de entrega está nos documentos abaixo.", "ok")
        return redirect(url_for("cliente.acompanhar", token=token))
    o.acomp_aberto_em = agora_utc()
    db.session.commit()
    e = db.session.get(Empresa, o.empresa_id)
    return render_template("cliente/acompanhar.html", o=o, e=e, p=portal.publico(o), token=token,
                           pagamentos=_pagamentos(o, e), avaliacao=_avaliacao(o), garantia=_garantia(o)), 200, CABECALHOS


def _garantia(o):
    from erp.models import ChamadoGarantia
    from erp.services import garantia
    s = garantia.situacao(o)
    if not s["entregue"]:
        return None
    return {**s, "chamados": ChamadoGarantia.query.filter_by(os_id=o.id).order_by(ChamadoGarantia.id.desc()).all(),
            "status": garantia.STATUS}


def _avaliacao(o):
    from erp.models import AvaliacaoCliente
    from erp.services import avaliacao
    return {"pode": avaliacao.pode_avaliar(o), "feita": AvaliacaoCliente.query.filter_by(os_id=o.id).first()}


def _pagamentos(o, e):
    """Parcelas em aberto da OS, com o PIX da empresa e o link do Asaas (quando houver)."""
    from erp.models import Lancamento
    from erp.services import pix
    saida = []
    for l in (Lancamento.query.filter_by(os_id=o.id, tipo="receber").filter(Lancamento.pago_em.is_(None))
              .order_by(Lancamento.vencimento).all()):
        x = {"l": l, "pix": None,
             "link": l.cobranca_url if l.cobranca_url and l.cobranca_status not in ("DELETED", "REFUNDED") else ""}
        if pix.da_empresa(e):
            try:
                x["pix"] = pix.cobranca(e, l, o.numero)
            except pix.ErroPix:
                pass
        saida.append(x)
    return saida


@bp.get("/acompanhar/<token>/databook.pdf")
def acompanhar_databook(token):
    from erp.services import portal, qualidade
    o = portal.achar(token)
    if o is None or not o.databook_cliente:
        abort(404)
    return Response(qualidade.databook_pdf(o), mimetype="application/pdf",
                    headers={**CABECALHOS, "Content-Disposition": f'inline; filename="databook_os_{o.numero}.pdf"'})


@bp.get("/acompanhar/<token>/arquivo/<int:aid>")
def acompanhar_arquivo(token, aid):
    from urllib.parse import quote

    from erp.models import OSAnexo
    from erp.services import portal
    from erp.services.anexos import EXIBIR
    o = portal.achar(token)
    if o is None:
        abort(404)
    a = OSAnexo.query.filter_by(id=aid, os_id=o.id, visivel_cliente=True).first()
    if a is None:
        abort(404)
    resp = Response(a.conteudo, mimetype=a.mime if a.mime in EXIBIR else "application/octet-stream",
                    headers=CABECALHOS)
    modo = "inline" if a.mime in EXIBIR else "attachment"
    resp.headers["Content-Disposition"] = f"{modo}; filename*=UTF-8''{quote(a.nome)}"
    return resp
