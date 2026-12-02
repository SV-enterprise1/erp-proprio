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
            elif acao == "salvar_proposta":
                from erp.services import proposta
                try:
                    proposta.salvar(o, request.form)
                except proposta.ErroProposta as e:
                    raise svc.ErroOrcamento(str(e))
                flash("Proposta salva. Use Gerar PDF para baixar.", "ok")
                ancora = "#proposta"
            elif acao == "prazo_capacidade":
                from erp.services import capacidade, proposta
                try:
                    proposta.salvar(o, request.form)  # guarda o que já foi digitado no formulário
                except proposta.ErroProposta as e:
                    raise svc.ErroOrcamento(str(e))
                pz = capacidade.prazo_proposta(o)
                if pz is None:
                    raise svc.ErroOrcamento("Sem prazo pela capacidade: orce as horas de mão de obra e marque a "
                                            "equipe da produção em Capacidade da oficina.")
                o.proposta_prazo = pz["texto"]
                flash(f"Prazo pela capacidade da oficina: {pz['texto']}.", "ok")
                ancora = "#proposta"
            elif acao == "proposta_ia":
                from erp.services import correspondencia, proposta, proposta_ia
                try:
                    d = proposta_ia.escrever(o, request.form.get("pedido_ia", ""))
                    pontos = proposta_ia.aplicar(o, d)
                except (proposta.ErroProposta, correspondencia.ErroIA) as e:
                    raise svc.ErroOrcamento(str(e))
                almox.registrar(o, "orcamento", "Textos da proposta escritos pela IA", autor())
                flash("A IA escreveu a proposta: revise os textos antes de gerar o PDF ou enviar ao cliente."
                      + (" Confirme: " + "; ".join(pontos[:6]) if pontos else ""), "ok")
                ancora = "#proposta"
            elif acao == "link_proposta":
                from erp.services import proposta
                try:
                    if request.form.get("proposta_escopo") is not None:  # salva os textos do mesmo formulário
                        proposta.salvar(o, request.form)
                    proposta.gerar_link(o, autor())
                except proposta.ErroProposta as e:
                    raise svc.ErroOrcamento(str(e))
                flash("Link da proposta pronto: mande ao cliente pelo WhatsApp, e-mail ou copie.", "ok")
                ancora = "#proposta"
            elif acao in ("resposta_aprovada", "resposta_recusada"):
                from erp.services import funil
                try:
                    funil.registrar_resposta(o, acao == "resposta_aprovada", g.usuario,
                                             request.form.get("resposta_obs") or "")
                except funil.ErroFunil as e:
                    raise svc.ErroOrcamento(str(e))
                flash("Resposta do cliente registrada." + (" Material reservado e cotação do que falta aberta, quando "
                                                          "havia o que reservar/comprar." if acao == "resposta_aprovada" else ""), "ok")
                ancora = "#proposta"
            elif acao == "gerar_cotacao":
                from erp.services import cotacao
                if not g.usuario.pode("compras"):
                    raise svc.ErroOrcamento("Só quem faz compras gera a cotação.")
                try:
                    c, n, avisos = cotacao.do_orcamento(o, autor(), so_falta=request.form.get("so_falta") == "1")
                except cotacao.ErroCotacao as e:
                    raise svc.ErroOrcamento(str(e))
                db.session.commit()
                flash(f"Cotação #{c.numero} gerada com {n} item(ns)." + (" " + " ".join(avisos) if avisos else ""),
                      "ok")
                return redirect(url_for("cot.ver", cid=c.id))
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
    from erp.models import Produto
    prazo_cap = None
    if not o.interna and o.cliente_id and o.status == "aberta":
        from erp.services import capacidade
        prazo_cap = capacidade.prazo_proposta(o)
    return render_template("os/orcamento.html", o=o, r=svc.calcular(o), grupos=svc.GRUPOS, bases=svc.BASES,
                           prazo_cap=prazo_cap,
                           produtos=Produto.query.filter(Produto.ativo.is_(True)).order_by(Produto.nome).limit(2000).all()
                           if g.usuario.pode("os") else [], rotulo_produto=svc.rotulo_produto,
                           pode_cotar=g.usuario.pode("compras"),
                           tem_material=any(i.grupo == "material" for i in o.orcamento),
                           copiar_de=None if o.taxas else svc.ultima_com_taxas(o), hoje=hoje(),
                           edita=g.usuario.pode("os"), nomes=almox.STATUS_OS, link=_link_proposta(o),
                           ia_ligada=__import__("erp.services.correspondencia", fromlist=["x"]).ia_ligada())


def _link_proposta(o):
    """Link do cliente e mensagens prontas (WhatsApp/e-mail), se a proposta já foi para o link."""
    from urllib.parse import quote

    from erp.services import pedido_preco, proposta
    if not o.proposta_token or not o.cliente:
        return None
    url = url_for("cliente.proposta", token=o.proposta_token, _external=True)
    texto = (f"Olá! Segue a proposta {o.numero} da {g.usuario.empresa.nome} ({o.descricao}). Você pode ver, baixar o "
             f"PDF e aprovar por este link:\n{url}")
    tel = pedido_preco.numero_whatsapp(o.cliente.telefone)
    return {"url": url, "texto": texto, "vencida": proposta.vencida(o), "valida_ate": proposta.valida_ate(o),
            "mudou": proposta.valor_mudou(o),
            "whatsapp": f"https://wa.me/{tel}?text={quote(texto)}" if tel else f"https://wa.me/?text={quote(texto)}",
            "email": f"mailto:{quote(o.cliente.email or '')}?subject={quote(f'Proposta {o.numero}')}&body={quote(texto)}"}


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


@bp.get("/os/margem")
@login_obrigatorio()
def margem():
    from flask import Response

    from erp.models import Cliente
    from erp.services import margem as svc_margem
    from erp.util import data
    if not pode_ver():
        flash("Seu usuário não tem acesso aos custos das OS.", "erro")
        return redirect(url_for("painel.inicio"))
    de_padrao, ate_padrao = svc_margem.padrao_periodo(hoje())
    try:
        de = data(request.args.get("de"), de_padrao)
        ate = data(request.args.get("ate"), ate_padrao)
    except ValueError:
        de, ate = de_padrao, ate_padrao
    filtros = {"situacao": request.args.get("situacao") if request.args.get("situacao") in svc_margem.SITUACOES
               else "todas",
               "cliente_id": request.args.get("cliente", type=int),
               "so_estouro": request.args.get("estouro") == "1",
               "internas": request.args.get("internas") == "1",
               "ordem": request.args.get("ordem") if request.args.get("ordem") in svc_margem.ORDENS else "margem"}
    r = svc_margem.painel(de, ate, **filtros)
    if request.args.get("planilha"):
        return Response(svc_margem.planilha(r, de, ate),
                        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f"attachment; filename=margem_os_{de}_{ate}.xlsx"})
    return render_template("os/margem.html", r=r, de=de, ate=ate, f=filtros, situacoes=svc_margem.SITUACOES,
                           ordens=svc_margem.ORDENS, nomes=almox.STATUS_OS,
                           clientes=Cliente.query.order_by(Cliente.nome).all())


@bp.get("/os/<int:oid>/proposta.pdf")
@login_obrigatorio()
def proposta_pdf(oid):
    from flask import Response

    from erp.services import proposta
    if not pode_ver():
        flash("Seu usuário não tem acesso à proposta da OS.", "erro")
        return redirect(url_for("painel.inicio"))
    o = achar(OrdemServico, oid)
    try:
        conteudo = proposta.gerar_pdf(o, g.usuario.empresa, autor())
    except proposta.ErroProposta as e:
        flash(str(e), "erro")
        return redirect(url_for("orc.ver", oid=o.id) + "#proposta")
    db.session.commit()
    return Response(conteudo, mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=proposta_os_{o.numero}.pdf"})


@bp.get("/os/propostas")
@login_obrigatorio()
def funil():
    from erp.models import Cliente
    from erp.services import funil as svc_funil
    from erp.util import data
    if not (g.usuario.pode("os") or g.usuario.pode("vendas")):
        flash("Seu usuário não tem acesso às propostas.", "erro")
        return redirect(url_for("painel.inicio"))
    de_padrao, ate_padrao = svc_funil.periodo_padrao()
    try:
        de = data(request.args.get("de"), de_padrao)
        ate = data(request.args.get("ate"), ate_padrao)
    except ValueError:
        de, ate = de_padrao, ate_padrao
    cliente_id = request.args.get("cliente", type=int)
    return render_template("os/funil.html", r=svc_funil.painel(de, ate, cliente_id), etapas=svc_funil.ETAPAS,
                           cliente_id=cliente_id, clientes=Cliente.query.order_by(Cliente.nome).all())


@bp.route("/os/orcamento-rapido", methods=["GET", "POST"])
@login_obrigatorio()
def rapido():
    """Preço por kg a partir do histórico das OS encerradas; a IA estima o peso pela descrição."""
    from erp.services import correspondencia
    from erp.services import orcamento_rapido as svc
    from erp.util import numero
    if not (g.usuario.pode("os") or g.usuario.pode("vendas")):
        flash("Seu usuário não faz orçamentos.", "erro")
        return redirect(url_for("painel.inicio"))
    f = request.values  # a visita técnica abre esta tela já com a descrição
    descricao = " ".join((f.get("descricao") or "").split())[:3000]
    peso_txt = (f.get("peso") or "").strip()
    r = ia = erro = None
    if request.method == "POST":
        try:
            if f.get("acao") == "ia":
                ia = svc.peso_ia(descricao)
                peso_txt = str(ia["peso"]).replace(".", ",")
            peso = numero(peso_txt, padrao=0) or None
            if peso is not None and peso <= 0:
                raise svc.ErroOrcamentoRapido("Peso precisa ser maior que zero.")
            r = svc.estimar(descricao, peso)
        except ValueError:
            erro = "Peso inválido: use só números (ex.: 350 ou 350,5)."
        except (svc.ErroOrcamentoRapido, correspondencia.ErroIA) as ex:
            erro = str(ex)
    return render_template("os/orcamento_rapido.html", r=r, ia=ia, erro=erro, descricao=descricao,
                           peso=peso_txt,
                           ia_ligada=correspondencia.ia_ligada())
