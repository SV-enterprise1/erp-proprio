"""Página do fornecedor (sem login): responde o pedido de preço pelo link que recebeu."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from erp.models import Cotacao, Empresa, agora_utc, db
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
