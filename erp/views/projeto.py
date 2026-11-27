"""Projeto do cliente lido pela IA: lista de materiais → orçamento, plano de corte e cotação."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from erp.models import OrdemServico, OSAnexo, OSProjeto, OSProjetoItem, Produto, db
from erp.seguranca import login_obrigatorio
from erp.services import almox, anexos, cotacao as svc_cotacao, projeto_ia as svc, segundo_plano
from erp.services.correspondencia import ErroIA, candidatos, ia_ligada
from erp.services.cotacao_ia import ETAPAS
from erp.services.orcamento import rotulo_produto
from erp.views import achar, autor

bp = Blueprint("projeto", __name__)
ERROS = (ErroIA, svc.ErroProjeto, anexos.ErroAnexo, almox.ErroAlmox, svc_cotacao.ErroCotacao)


def _projeto(o, pid):
    p = achar(OSProjeto, pid)
    if p.os_id != o.id:
        abort(404)
    return p


@bp.route("/os/<int:oid>/projeto", methods=["GET", "POST"])
@login_obrigatorio("os")
def ver(oid):
    o = achar(OrdemServico, oid)
    projetos = OSProjeto.query.filter_by(os_id=o.id).order_by(OSProjeto.id.desc()).all()
    p = _projeto(o, request.args.get("p", type=int)) if request.args.get("p", type=int) else (projetos[0] if projetos else None)
    if request.method == "POST":
        f = request.form
        acao = f.get("acao") or ""
        if acao in ("enviar", "exemplo", "anexo"):
            try:
                if acao == "exemplo":
                    p = svc.enviar_exemplo(o, autor())
                elif acao == "anexo":
                    a = achar(OSAnexo, f.get("anexo_id", type=int) or 0)
                    p = svc.enviar(o, a.nome, None, autor(), anexo=a)
                else:
                    arq = request.files.get("arquivo")
                    if not arq or not arq.filename:
                        raise svc.ErroProjeto("Escolha o arquivo do projeto (PDF ou foto).")
                    p = svc.enviar(o, arq.filename, arq.read(), autor())
            except ERROS as e:
                db.session.rollback()
                flash(str(e), "erro")
                return redirect(url_for("projeto.ver", oid=o.id))
            db.session.commit()
            return redirect(url_for("projeto.ver", oid=o.id, p=p.id))
        if p is None:
            abort(404)
        p = _projeto(o, f.get("projeto_id", type=int) or 0)
        if segundo_plano.ocupado(p):
            flash("A IA ainda está lendo este projeto; aguarde.", "erro")
            return redirect(url_for("projeto.ver", oid=o.id, p=p.id))
        try:
            if acao == "salvar" or acao.startswith("ligar-"):
                for x in p.itens:
                    svc.editar(p, x, f)
                if acao.startswith("ligar-"):
                    x = _item(p, acao)
                    prod = Produto.query.filter_by(id=f.get(f"produto_{x.id}", type=int) or 0).first()
                    if prod is None:
                        raise svc.ErroProjeto("Escolha o produto do item (ou cadastre o material).")
                    svc.ligar(p, x, prod)
                else:
                    for x in p.itens:  # corrigir uma medida pode resolver a pendência (ou criar uma)
                        if x.status == "ligado" and svc.quantidade_estoque(x)[0] is None:
                            x.status = "pendente"
                    flash("Itens salvos.", "ok")
            elif acao.startswith("ignorar-"):
                x = _item(p, acao)
                x.status = "ignorado"
            elif acao.startswith("voltar-"):
                x = _item(p, acao)
                x.status = "ligado" if x.produto and svc.quantidade_estoque(x)[0] is not None else "pendente"
            elif acao.startswith("soltar-"):
                x = _item(p, acao)
                x.status, x.como = "pendente", ""
            elif acao == "orcamento":
                novas, atualizadas = svc.para_orcamento(p, autor())
                db.session.commit()
                flash(f"Orçamento da OS {o.numero}: {novas} linha(s) nova(s), {atualizadas} atualizada(s). "
                      "Confira os valores e as taxas.", "ok")
                return redirect(url_for("orc.ver", oid=o.id))
            elif acao == "cotacao":
                c = svc.para_cotacao(p, autor(), descontar_estoque=bool(f.get("descontar")))
                db.session.commit()
                flash(f"Cotação #{c.numero} criada com os materiais do projeto.", "ok")
                return redirect(url_for("cot.ver", cid=c.id))
            elif acao == "limpar-aviso":
                p.ia_situacao = ""
            elif acao == "excluir":
                db.session.delete(p)
                db.session.commit()
                flash("Leitura apagada (o arquivo continua nos anexos da OS).", "ok")
                return redirect(url_for("projeto.ver", oid=o.id))
        except ERROS as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(url_for("projeto.ver", oid=o.id, p=p.id, _anchor="itens"))
        db.session.commit()
        return redirect(url_for("projeto.ver", oid=o.id, p=p.id, _anchor="itens"))

    r = svc.resumo(p) if p and p.itens else None
    sugestoes = {}
    if p and any(x.status == "pendente" for x in p.itens):
        produtos = Produto.query.filter(Produto.ativo.is_(True)).all()
        for x in p.itens:
            if x.status == "pendente":
                cands = [c for c, _, _ in candidatos(x.descricao, limite=6, produtos=produtos)]
                if x.produto and x.produto not in cands:
                    cands.insert(0, x.produto)
                sugestoes[x.id] = cands
    lidos = [a for a in o.anexos if a.mime in ("application/pdf", "image/jpeg", "image/png", "image/webp")]
    return render_template("os/projeto.html", o=o, p=p, projetos=projetos, r=r, sugestoes=sugestoes,
                           situacao=segundo_plano.situacao(p) if p else None,
                           ocupado=segundo_plano.ocupado(p) if p else False, ia=ia_ligada(), etapas=ETAPAS,
                           arquivos=lidos, rotulo_produto=rotulo_produto,
                           pode_compras=g.usuario.pode("compras"))


def _item(p, acao):
    x = achar(OSProjetoItem, int(acao.rsplit("-", 1)[1]))
    if x.projeto_id != p.id:
        abort(404)
    return x
