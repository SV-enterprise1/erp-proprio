"""Página do fornecedor (sem login): responde o pedido de preço pelo link que recebeu."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from erp.models import Cotacao, Empresa, agora_utc, db
from erp.seguranca import excedeu
from erp.services import anexos, pedido_preco as svc
from erp.services.correspondencia import ErroIA
from erp.services.cotacao_ia import ErroLista

bp = Blueprint("fornecedor", __name__)


@bp.route("/cotar/<token>", methods=["GET", "POST"])
def cotar(token):
    x = svc.achar(token)
    if x is None:
        abort(404)
    c = db.session.get(Cotacao, x.cotacao_id)
    e = db.session.get(Empresa, c.empresa_id)
    if request.method == "POST" and excedeu(f"fornecedor:{request.endpoint}:{token}"):
        flash("Muitos envios em pouco tempo por este link. Tente de novo mais tarde.", "erro")
        return redirect(request.path)
    if request.method == "POST":
        if c.status != "aberta":
            return redirect(url_for("fornecedor.cotar", token=token))
        f = request.form
        try:
            if f.get("acao") == "arquivo":
                arq = request.files.get("arquivo")
                conteudo = arq.read() if arq and arq.filename else b""
                svc.receber_orcamento(c, x, arq.filename if conteudo else "", conteudo, f.get("texto") or "",
                                      pelo_link=True)
                msg = "Recebemos o seu orçamento. Obrigado!"
            else:
                svc.salvar_resposta(c, x, f)
                msg = "Preços enviados. Obrigado! Você pode corrigir enquanto a cotação estiver aberta."
        except (svc.ErroPedido, anexos.ErroAnexo, ErroIA, ErroLista) as ex:
            db.session.rollback()
            flash(str(ex), "erro")
            return redirect(url_for("fornecedor.cotar", token=token))
        db.session.commit()
        flash(msg, "ok")
        return redirect(url_for("fornecedor.cotar", token=token))
    if x.aberto_em is None:
        x.aberto_em = agora_utc()
        db.session.commit()
    precos = {i.id: next((pr for pr in i.precos if pr.fornecedor_id == x.fornecedor_id), None) for i in c.itens}
    resp = render_template("fornecedor/cotar.html", c=c, x=x, e=e, precos=precos)
    return resp, 200, {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"}


@bp.route("/pedido/<token>", methods=["GET", "POST"])
def pedido(token):
    """Pedido de compra: o fornecedor confirma o prazo e manda a nota (XML) e os certificados."""
    from erp.services import portal_fornecedor as pf
    from erp.util import data
    c = pf.achar(token)
    if c is None:
        abort(404)
    e = db.session.get(Empresa, c.empresa_id)
    if request.method == "POST" and excedeu(f"fornecedor:{request.endpoint}:{token}"):
        flash("Muitos envios em pouco tempo por este link. Tente de novo mais tarde.", "erro")
        return redirect(request.path)
    if request.method == "POST":
        f = request.form
        try:
            if c.status not in ("enviada", "recebida"):
                raise pf.ErroPortalFornecedor("Este pedido foi cancelado.")
            acao = f.get("acao")
            if acao == "prazo":
                pf.confirmar(c, data(f.get("data")), f.get("obs"))
                msg = "Prazo confirmado. Obrigado!"
            elif acao == "nota":
                arq = request.files.get("xml")
                pf.enviar_nota(c, arq.filename if arq else "", arq.read() if arq and arq.filename else b"")
                msg = "Nota recebida. Obrigado!"
            elif acao == "certificado":
                arq = request.files.get("arquivo")
                pf.enviar_certificado(c, f.get("item", type=int), f.get("corrida"), f.get("norma"), f.get("usina"),
                                      (arq.filename, arq.read()) if arq and arq.filename else None)
                msg = "Certificado recebido. Obrigado!"
            else:
                abort(400)
            db.session.commit()
            flash(msg, "ok")
        except (pf.ErroPortalFornecedor, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, pf.ErroPortalFornecedor) else "Data inválida.", "erro")
        return redirect(url_for("fornecedor.pedido", token=token))
    if c.aberto_em is None:
        c.aberto_em = agora_utc()
        db.session.commit()
    from erp.services import compras as svc_compras
    resp = render_template("fornecedor/pedido.html", c=c, e=e, t=svc_compras.totais(c), certs=pf.certificados(c),
                           prazo=pf.prazo(c))
    return resp, 200, {"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"}
