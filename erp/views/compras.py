from decimal import Decimal

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from erp.models import Compra, Fornecedor, OrdemServico, Produto, db
from erp.seguranca import login_obrigatorio
from erp.services import almox, compras as svc
from erp.util import MILESIMO, numero
from erp.views import achar, autor

bp = Blueprint("compras", __name__, url_prefix="/compras")


def os_do_form():
    """A OS escolhida no formulário (obrigatória e aberta) ou None com aviso."""
    o = OrdemServico.query.filter_by(id=request.form.get("os_id", type=int) or 0).first()
    try:
        almox.exigir_aberta(o)
    except almox.ErroAlmox as e:
        flash(str(e) + " Toda compra precisa estar ligada a uma OS (para estoque, use uma OS interna).", "erro")
        return None
    return o


@bp.get("/")
@login_obrigatorio("compras_ver")
def lista():
    status = request.args.get("status", "abertas")
    q = Compra.query
    if status == "abertas":
        q = q.filter(Compra.status.in_(svc.ABERTAS))
    elif status == "atrasada":
        from erp.services import portal_fornecedor as pf
        ids = [c.id for c in pf.atrasados()]
        q = q.filter(Compra.id.in_(ids or [0]))
    elif status in svc.STATUS:
        q = q.filter_by(status=status)
    return render_template("compras/lista.html", compras=q.order_by(Compra.id.desc()).limit(300).all(),
                           status=status, nomes=svc.STATUS, totais=svc.totais, abertas=almox.abertas(),
                           fornecedores=Fornecedor.query.filter_by(ativo=True).order_by(Fornecedor.nome).all())


@bp.post("/nova")
@login_obrigatorio("compras")
def nova():
    forn = achar(Fornecedor, request.form.get("fornecedor_id", type=int) or 0)
    o = os_do_form()
    if not o:
        return redirect(url_for("compras.lista"))
    c = svc.nova(forn, autor=autor(), os=o)
    db.session.commit()
    return redirect(url_for("compras.ver", cid=c.id))


@bp.get("/sugestao")
@login_obrigatorio("compras")
def sugestao():
    meses = request.args.get("meses", 1, type=int)
    return render_template("compras/sugestao.html", grupos=svc.sugestao(max(1, min(meses, 12))), meses=meses,
                           abertas=almox.abertas())


@bp.post("/sugestao")
@login_obrigatorio("compras")
def sugestao_gerar():
    forn = achar(Fornecedor, request.form.get("fornecedor_id", type=int) or 0)
    itens = []
    for chave, valor in request.form.items():
        if chave.startswith("qtd_") and valor.strip():
            try:
                q = numero(valor, MILESIMO)
            except ValueError:
                continue
            if q > 0:
                itens.append((achar(Produto, int(chave[4:])), q))
    if not itens:
        flash("Nenhuma quantidade informada.", "erro")
        return redirect(url_for("compras.sugestao"))
    o = os_do_form()
    if not o:
        return redirect(url_for("compras.sugestao"))
    c = svc.nova(forn, itens, autor(), os=o)
    db.session.commit()
    flash(f"Rascunho da compra #{c.numero} criado com {len(itens)} item(ns).", "ok")
    return redirect(url_for("compras.ver", cid=c.id))


@bp.route("/<int:cid>", methods=["GET", "POST"])
@login_obrigatorio("compras_ver")
def ver(cid):
    c = achar(Compra, cid)
    if request.method == "POST":
        acao = request.form.get("acao")
        if not g.usuario.pode("compras"):
            flash("Seu usuário só consulta as compras.", "erro")
        elif acao == "os":
            o = os_do_form()
            if o and c.status in svc.ABERTAS:
                c.os_id = o.id
                almox.registrar(o, "compra", f"Pedido de compra #{c.numero} ligado à OS", autor())
                db.session.commit()
        elif c.status not in svc.ABERTAS:
            flash("Compra já fechada.", "erro")
        elif acao == "incluir":
            termo = (request.form.get("produto") or "").strip()
            p = Produto.query.filter(db.or_(Produto.codigo == termo, Produto.ean == termo)).first() or \
                Produto.query.filter(Produto.nome.ilike(f"%{termo}%")).order_by(Produto.nome).first()
            try:
                q = numero(request.form.get("quantidade"), MILESIMO, Decimal(1))
            except ValueError:
                q = Decimal(1)
            if not termo or not p:
                flash("Produto não encontrado.", "erro")
            else:
                svc.incluir(c, p, q)
                db.session.commit()
        elif acao in ("salvar", "enviar"):
            erro = svc.ler_rascunho(c, request.form)
            if erro:
                db.session.rollback()
                flash(erro, "erro")
            else:
                if acao == "enviar":
                    c.status = "enviada"
                db.session.commit()
                flash("Compra salva." if acao == "salvar" else "Compra marcada como enviada.", "ok")
        elif acao == "receber":
            ok, msg = svc.receber(c, request.form, autor())
            if ok:
                db.session.commit()
            flash(msg, "ok" if ok else "erro")
        elif acao == "link":
            from erp.services import portal_fornecedor as pf
            if c.status != "enviada":
                flash("Envie o pedido primeiro.", "erro")
            else:
                url = pf.link(c)
                db.session.commit()
                return redirect(pf.whatsapp(c, url))
        elif acao == "cancelar":
            c.status = "cancelada"
            db.session.commit()
            flash("Compra cancelada.", "ok")
        return redirect(url_for("compras.ver", cid=c.id))
    from erp.services import portal_fornecedor as pf
    return render_template("compras/ver.html", c=c, t=svc.totais(c), nomes=svc.STATUS,
                           atrasado=pf.atrasado(c), certs=pf.certificados(c), nota_forn=pf.nota(c),
                           link_fornecedor=url_for("fornecedor.pedido", token=c.token, _external=True) if c.token else "",
                           texto=svc.texto_para_fornecedor(c), aberta=c.status in svc.ABERTAS and g.usuario.pode("compras"),
                           abertas=almox.abertas(),
                           tr=svc.totais(c, recebido=True) if c.status == "recebida" else None)


@bp.get("/precos")
@login_obrigatorio("compras_ver")
def precos():
    from erp.services import historico_preco
    meses = request.args.get("meses", type=int) or 12
    meses = meses if meses in (3, 6, 12, 24) else 12
    lista = historico_preco.variacoes(meses)
    termo = (request.args.get("q") or "").strip().lower()
    if termo:
        lista = [x for x in lista if termo in x["p"].nome_tecnico.lower() or termo in (x["p"].codigo or "").lower()]
    return render_template("compras/precos.html", lista=lista, meses=meses, termo=request.args.get("q", ""),
                           limite=historico_preco.LIMITE_ALTA)
