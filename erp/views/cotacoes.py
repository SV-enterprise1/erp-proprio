"""Cotações de compra: orçamento da OS → matriz de preços → pedidos de compra."""
from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, url_for

from erp.models import Cotacao, CotacaoItem, CotacaoPreco, Fornecedor, OrdemServico, Produto, db
from erp.seguranca import login_obrigatorio
from erp.services import almox, cotacao as svc
from erp.services.correspondencia import ErroIA, analisar_cotacao, ia_ligada
from erp.util import MILESIMO, numero
from erp.views import achar, autor
from erp.views.almox import buscar_produtos

bp = Blueprint("cot", __name__, url_prefix="/compras/cotacoes")


@bp.get("/")
@login_obrigatorio("compras")
def lista():
    oid = request.args.get("os", type=int)
    q = Cotacao.query
    if oid:
        q = q.filter_by(os_id=oid)
    return render_template("cotacoes/lista.html", lista=q.order_by(Cotacao.id.desc()).limit(200).all(),
                           abertas=almox.abertas(), oid=oid, nomes=svc.STATUS)


@bp.post("/nova")
@login_obrigatorio("compras")
def nova():
    o = OrdemServico.query.filter_by(id=request.form.get("os_id", type=int) or 0).first()
    try:
        c = svc.nova(o, autor())
    except almox.ErroAlmox as e:
        flash(str(e), "erro")
        return redirect(url_for("cot.lista"))
    texto = request.form.get("lista") or ""
    if texto.strip():
        n, faltando = svc.ler_lista(c, texto)
        if faltando:
            flash(f"{n} item(ns) incluído(s). Não achei o produto destas linhas (inclua à mão ou cadastre): "
                  + " | ".join(faltando[:10]), "erro")
    db.session.commit()
    return redirect(url_for("cot.ver", cid=c.id))


@bp.route("/<int:cid>", methods=["GET", "POST"])
@login_obrigatorio("compras")
def ver(cid):
    c = achar(Cotacao, cid)
    if request.method == "POST":
        f = request.form
        acao = f.get("acao")
        if c.status != "aberta":
            flash("Cotação fechada.", "erro")
            return redirect(url_for("cot.ver", cid=c.id))
        if acao in ("salvar", "gerar", "ia"):
            erro = svc.salvar(c, f)
            if erro:
                db.session.rollback()
                flash(erro, "erro")
                return redirect(url_for("cot.ver", cid=c.id))
        if acao == "incluir":
            p = achar(Produto, f.get("produto_id", type=int) or 0)
            try:
                q = numero(f.get("quantidade"), MILESIMO, Decimal(1))
            except ValueError:
                q = Decimal(1)
            if q > 0:
                svc.incluir(c, p, q)
                svc_link_precos(c)
        elif acao == "colar":
            n, faltando = svc.ler_lista(c, f.get("lista"))
            svc_link_precos(c)
            flash(f"{n} item(ns) incluído(s)." + (" Sem produto: " + " | ".join(faltando[:10]) if faltando else ""),
                  "erro" if faltando else "ok")
        elif acao == "fornecedor":
            forn = achar(Fornecedor, f.get("fornecedor_id", type=int) or 0)
            svc.adicionar_fornecedor(c, forn)
        elif acao and acao.startswith("tirar-item-"):
            item = achar(CotacaoItem, int(acao.rsplit("-", 1)[1]))
            if item.cotacao_id == c.id:
                db.session.delete(item)
        elif acao and acao.startswith("tirar-forn-"):
            fid = int(acao.rsplit("-", 1)[1])
            for x in list(c.fornecedores):
                if x.fornecedor_id == fid:
                    c.fornecedores.remove(x)
            for i in c.itens:
                for pr in list(i.precos):
                    if pr.fornecedor_id == fid:
                        i.precos.remove(pr)
                if i.escolhido_id == fid:
                    i.escolhido_id = None
        elif acao == "gerar":
            try:
                pedidos = svc.gerar_pedidos(c, autor())
            except (svc.ErroCotacao, almox.ErroAlmox) as e:
                db.session.rollback()
                flash(str(e), "erro")
                return redirect(url_for("cot.ver", cid=c.id))
            db.session.commit()
            flash(f"{len(pedidos)} pedido(s) de compra gerado(s) na OS {c.os.numero}: "
                  + ", ".join(f"#{p.numero} ({p.fornecedor.nome})" for p in pedidos)
                  + ". Confira e marque como enviado.", "ok")
            return redirect(url_for("cot.ver", cid=c.id))
        elif acao == "ia":
            db.session.commit()
            try:
                c.analise = analisar_cotacao(svc.texto_para_ia(c))
            except ErroIA as e:
                flash(str(e), "erro")
        elif acao == "cancelar":
            c.status = "cancelada"
        elif acao == "salvar":
            flash("Preços salvos.", "ok")
        db.session.commit()
        return redirect(url_for("cot.ver", cid=c.id))
    termo = request.args.get("q", "")
    usados = {x.fornecedor_id for x in c.fornecedores}
    return render_template("cotacoes/ver.html", c=c, m=svc.matriz(c), nomes=svc.STATUS, termo=termo,
                           achados=buscar_produtos(termo) if termo else [], ia=ia_ligada(),
                           fornecedores=[f for f in Fornecedor.query.filter_by(ativo=True).order_by(Fornecedor.nome)
                                         if f.id not in usados],
                           textos={x.fornecedor_id: svc.texto_pedido_de_preco(c, x) for x in c.fornecedores})


def svc_link_precos(c):
    """Itens novos recebem o último preço conhecido dos fornecedores que já estão na cotação."""
    db.session.flush()
    for x in c.fornecedores:
        for i in c.itens:
            if any(pr.fornecedor_id == x.fornecedor_id for pr in i.precos):
                continue
            link = next((l for l in i.produto.custos if l.fornecedor_id == x.fornecedor_id), None)
            if link:
                i.precos.append(CotacaoPreco(fornecedor_id=x.fornecedor_id, preco=link.preco_compra,
                                             ipi_pct=link.ipi_pct))
