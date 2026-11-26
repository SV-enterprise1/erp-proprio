"""Orçado × realizado da OS: orçamento com taxas editáveis, custos realizados e comparação."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from erp.models import OrdemServico, OSCusto, db
from erp.seguranca import login_obrigatorio
from erp.services import almox
from erp.services import orcamento as svc
from erp.util import hoje
from erp.views import achar, autor

bp = Blueprint("orc", __name__)


def pode_ver():
    return g.usuario.pode("os") or g.usuario.pode("financeiro")


@bp.route("/os/<int:oid>/orcamento", methods=["GET", "POST"])
@login_obrigatorio()
def ver(oid):
    if not pode_ver():
        flash("Seu usuário não tem acesso aos custos da OS.", "erro")
        return redirect(url_for("almox.ver", oid=oid) if g.usuario.pode("os_ver") else url_for("painel.inicio"))
    o = achar(OrdemServico, oid)
    if request.method == "POST":
        if not g.usuario.pode("os"):
            flash("Só quem abre e encerra OS (supervisor, gerente, dono) altera o orçamento e os custos.", "erro")
            return redirect(url_for("orc.ver", oid=o.id))
        acao = request.form.get("acao")
        ancora = ""
        try:
            if acao == "salvar":
                svc.salvar_orcamento(o, request.form)
                almox.registrar(o, "orcamento", "Orçamento atualizado", autor())
                flash("Orçamento salvo.", "ok")
                ancora = "#orcamento"
            elif acao == "usar_sugerido":
                r = svc.calcular(o)
                if r["sugerido"]:
                    o.valor_venda = r["sugerido"]
                    flash("O valor de venda passou a ser o preço sugerido; você pode mudá-lo.", "ok")
                ancora = "#orcamento"
            elif acao == "copiar_taxas":
                origem = achar(OrdemServico, request.form.get("origem", type=int) or 0)
                svc.copiar_taxas(o, origem)
                flash(f"Taxas copiadas da OS {origem.numero}. Ajuste o que precisar e salve.", "ok")
                ancora = "#orcamento"
            elif acao == "lancar":
                svc.lancar_custo(o, request.form, autor())
                flash("Custo lançado.", "ok")
                ancora = "#realizado"
            elif acao == "excluir_custo":
                c = achar(OSCusto, request.form.get("custo", type=int) or 0)
                if c.os_id != o.id:
                    abort(404)
                almox.registrar(o, "custo", f"Custo excluído: {c.descricao}", autor())
                db.session.delete(c)
                flash("Custo excluído.", "ok")
                ancora = "#realizado"
            db.session.commit()
        except svc.ErroOrcamento as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("orc.ver", oid=o.id) + ancora)
    return render_template("os/orcamento.html", o=o, r=svc.calcular(o), grupos=svc.GRUPOS, bases=svc.BASES,
                           copiar_de=None if o.taxas else svc.ultima_com_taxas(o), hoje=hoje(),
                           edita=g.usuario.pode("os"), nomes=almox.STATUS_OS)


@bp.post("/os/<int:oid>/faturamento")
@login_obrigatorio("financeiro")
def faturamento(oid):
    from erp.models import Lancamento
    from erp.services import faturamento as fat
    o = achar(OrdemServico, oid)
    try:
        if request.form.get("acao") == "cancelar":
            fat.cancelar(o, achar(Lancamento, request.form.get("lancamento", type=int) or 0), autor())
            flash("Parcela cancelada.", "ok")
        else:
            criadas = fat.faturar(o, request.form, autor())
            flash(f"OS faturada: {len(criadas)} parcela(s) no contas a receber.", "ok")
        db.session.commit()
    except fat.ErroFaturamento as e:
        db.session.rollback()
        flash(str(e), "erro")
    return redirect(url_for("almox.ver", oid=o.id) + "#faturamento")
