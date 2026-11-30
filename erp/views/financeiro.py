from datetime import timedelta

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from erp.models import Cliente, Fornecedor, Lancamento, db
from erp.seguranca import login_obrigatorio
from erp.services import financeiro as svc
from erp.util import brl, data, hoje
from erp.views import achar

bp = Blueprint("fin", __name__, url_prefix="/financeiro")


def _periodo(padrao_dias=30, futuro=False):
    try:
        de = data(request.args.get("de"))
        ate = data(request.args.get("ate"))
    except ValueError:
        de = ate = None
    if futuro:
        de = de or hoje()
        ate = ate or hoje() + timedelta(days=padrao_dias)
    else:
        ate = ate or hoje()
        de = de or ate.replace(day=1)
    return de, ate


@bp.get("/")
@login_obrigatorio("financeiro")
def inicio():
    tipo = request.args.get("tipo", "receber")
    tipo = tipo if tipo in svc.CATEGORIAS else "receber"
    situacao = request.args.get("situacao", "abertas")
    de, ate = (_periodo() if situacao == "pagas" else (None, None))
    return render_template("fin/inicio.html", tipo=tipo, situacao=situacao, de=de, ate=ate,
                           lista=svc.lista(tipo, situacao, de, ate), resumo=svc.resumo(), formas=svc.FORMAS,
                           categorias=svc.CATEGORIAS, hoje=hoje(),
                           clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome).all(),
                           fornecedores=Fornecedor.query.filter_by(ativo=True).order_by(Fornecedor.nome).all())


@bp.post("/novo")
@login_obrigatorio("financeiro")
def novo():
    dados, repetir, erro = svc.ler_lancamento(request.form)
    if not erro:
        if dados.get("cliente_id"):
            achar(Cliente, dados["cliente_id"])
        if dados.get("fornecedor_id"):
            achar(Fornecedor, dados["fornecedor_id"])
    if erro:
        flash(erro, "erro")
    else:
        svc.criar(dados, repetir, pago=bool(request.form.get("pago")))
        db.session.commit()
        flash("Conta lançada." if repetir == 1 else f"{repetir} contas lançadas (uma por mês).", "ok")
    return redirect(url_for("fin.inicio", tipo=request.form.get("tipo")))


@bp.post("/<int:lid>")
@login_obrigatorio("financeiro")
def acao(lid):
    l = achar(Lancamento, lid)
    a = request.form.get("acao")
    if a == "baixar":
        erro = svc.baixar(l, request.form)
        flash(erro or "Baixa registrada.", "erro" if erro else "ok")
    elif a == "estornar":
        svc.estornar(l)
        flash("Baixa desfeita.", "ok")
    elif a == "excluir":
        if l.venda_id or l.compra_id:
            flash("Conta de venda/compra: cancele a venda ou a compra.", "erro")
        else:
            db.session.delete(l)
            flash("Conta excluída.", "ok")
    db.session.commit()
    return redirect(request.referrer or url_for("fin.inicio", tipo=l.tipo))


@bp.get("/fluxo")
@login_obrigatorio("financeiro")
def fluxo():
    de, ate = _periodo(30, futuro=True)
    linhas, totais = svc.fluxo(de, ate)
    return render_template("fin/fluxo.html", linhas=linhas, totais=totais, de=de, ate=ate)


@bp.route("/saneamento", methods=["GET", "POST"])
@login_obrigatorio("financeiro")
def saneamento():
    from erp.services import saneamento as san
    if request.method == "POST":
        f = request.form
        ids = [int(x) for x in f.getlist("ids") if x.isdigit()]
        if not ids:
            flash("Marque os títulos.", "erro")
            return redirect(url_for("fin.saneamento"))
        for lid in ids:
            erro = san.sanear(achar(Lancamento, lid), f.get("acao"), f, g.usuario.nome)
            if erro:
                db.session.rollback()
                flash(erro, "erro")
                return redirect(url_for("fin.saneamento"))
        db.session.commit()
        flash(f"{len(ids)} título(s) corrigido(s). Ficou registrado no histórico abaixo.", "ok")
        return redirect(url_for("fin.saneamento"))
    return render_template("fin/saneamento.html", r=san.auditoria_receber(), nomes=san.NOMES_SUSPEITAS,
                           historico=san.historico(), hoje=hoje())


@bp.get("/alertas")
@login_obrigatorio("financeiro")
def alertas():
    from erp.services import saneamento as san
    return render_template("fin/alertas.html", a=san.alertas(), hoje=hoje())


@bp.get("/dre")
@login_obrigatorio("relatorios")
def dre():
    de, ate = _periodo()
    return render_template("fin/dre.html", r=svc.dre(de, ate, g.usuario.empresa_id), de=de, ate=ate)


@bp.route("/custo-hora", methods=["GET", "POST"])
@login_obrigatorio("financeiro")
def custo_hora():
    from erp.models import Empresa
    from erp.services import custo_hora as svc_ch
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "calcular":
                svc_ch.salvar_config(e, request.form)
                flash("Cálculo atualizado.", "ok")
            elif acao == "aplicar":
                r = svc_ch.calcular(e)
                n = svc_ch.aplicar(e, r["custo_hora"], colaboradores=bool(request.form.get("colaboradores")))
                flash(f"Custo-hora da oficina: {brl(e.custo_hora)}"
                      + (f"; valor da hora de {n} colaborador(es) atualizado." if n else
                         ". Vale para quem não tem valor próprio e para as linhas de mão de obra sem valor no "
                         "orçamento."), "ok")
            db.session.commit()
        except svc_ch.ErroCustoHora as ex:
            db.session.rollback()
            flash(str(ex), "erro")
        return redirect(url_for("fin.custo_hora"))
    return render_template("fin/custo_hora.html", r=svc_ch.calcular(e), e=e)


@bp.route("/cobranca/<int:lid>", methods=["GET", "POST"])
@login_obrigatorio()
def cobranca(lid):
    """PIX próprio (QR e copia e cola) e, se ligado, boleto/PIX pelo Asaas de uma parcela a receber."""
    from erp.models import Empresa, OrdemServico
    from erp.services import asaas, pix
    if not (g.usuario.pode("financeiro") or g.usuario.pode("os")):
        flash("Seu usuário não tem acesso às cobranças.", "erro")
        return redirect(url_for("painel.inicio"))
    l = achar(Lancamento, lid)
    if l.tipo != "receber":
        flash("Cobrança é de conta a receber.", "erro")
        return redirect(url_for("fin.inicio", tipo="pagar"))
    e = db.session.get(Empresa, g.usuario.empresa_id)
    o = db.session.get(OrdemServico, l.os_id) if l.os_id else None
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "emitir":
                asaas.emitir(e, l)
                flash("Cobrança criada no Asaas: mande o link ao cliente.", "ok")
            elif acao == "atualizar":
                flash("Pagamento confirmado: parcela baixada." if asaas.atualizar(e, l)
                      else f"Situação no Asaas: {asaas.SITUACOES.get(l.cobranca_status, l.cobranca_status)}.", "ok")
            elif acao == "cancelar":
                asaas.cancelar(e, l)
                flash("Cobrança cancelada no Asaas.", "ok")
            db.session.commit()
        except asaas.ErroAsaas as ex:
            db.session.rollback()
            flash(str(ex), "erro")
        return redirect(url_for("fin.cobranca", lid=l.id))
    pix_dados, pix_erro = None, None
    if pix.da_empresa(e) and not l.pago_em:
        try:
            pix_dados = pix.cobranca(e, l, o.numero if o else None)
        except pix.ErroPix as ex:
            pix_erro = str(ex)
    from urllib.parse import quote
    from erp.services import pedido_preco
    texto = f"Olá! Segue a cobrança de {brl(l.valor)} (vencimento {l.vencimento:%d/%m/%Y})" + (
        f" da OS {o.numero}" if o else "") + ".\n" + (
        f"Pagar por boleto ou PIX: {l.cobranca_url}\n" if l.cobranca_url else "") + (
        f"PIX copia e cola:\n{pix_dados['copia_cola']}" if pix_dados else "")
    tel = pedido_preco.numero_whatsapp(l.cliente.telefone if l.cliente else "")
    from erp.models import CobrancaLembrete
    lembretes = CobrancaLembrete.query.filter_by(lancamento_id=l.id).order_by(CobrancaLembrete.enviado_em).all()
    from erp.services import regua as svc_regua
    return render_template("fin/cobranca.html", l=l, o=o, e=e, pix=pix_dados, pix_erro=pix_erro,
                           lembretes=lembretes, quando=svc_regua.quando,
                           asaas_ligado=asaas.ligado(e), situacoes=asaas.SITUACOES, pagos=asaas.PAGO,
                           whatsapp=f"https://wa.me/{tel}?text={quote(texto)}" if tel else f"https://wa.me/?text={quote(texto)}")


@bp.route("/regua", methods=["GET", "POST"])
@login_obrigatorio("financeiro")
def regua():
    """Régua de cobrança: configuração, lembretes de hoje (WhatsApp para quem não tem e-mail) e o que já foi."""
    from erp.models import CobrancaLembrete, Empresa
    from erp.services import correio
    from erp.services import regua as svc_regua
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "config":
                e.regua_ligada = bool(request.form.get("ligada"))
                e.regua_dias = svc_regua.normalizar_dias(request.form.get("dias"))
                flash("Régua de cobrança salva.", "ok")
            elif acao in ("pausar", "retomar"):
                c = achar(Cliente, int(request.form.get("cliente") or 0))
                c.regua_pausada = acao == "pausar"
                flash(f"Lembretes {'pausados' if c.regua_pausada else 'retomados'} para {c.nome}.", "ok")
            elif acao == "whatsapp":
                l = achar(Lancamento, int(request.form.get("lancamento") or 0))
                n = int(request.form.get("dias") or 0)
                svc_regua.registrar(l, n, "whatsapp", l.cliente.telefone if l.cliente else "", g.usuario.nome)
                db.session.commit()
                return redirect(svc_regua.whatsapp(e, l, n, request.host_url.rstrip("/")))
            elif acao == "feito":
                l = achar(Lancamento, int(request.form.get("lancamento") or 0))
                svc_regua.registrar(l, int(request.form.get("dias") or 0), "manual", "", g.usuario.nome)
                flash("Lembrete marcado como feito.", "ok")
            db.session.commit()
        except (svc_regua.ErroRegua, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, svc_regua.ErroRegua) else "Dado inválido.", "erro")
        return redirect(url_for("fin.regua"))
    hoje_lista = svc_regua.pendentes(e) if svc_regua.dias(e) else []
    historico = CobrancaLembrete.query.order_by(CobrancaLembrete.enviado_em.desc()).limit(60).all()
    pausados = Cliente.query.filter_by(regua_pausada=True).order_by(Cliente.nome).all()
    return render_template("fin/regua.html", e=e, hoje_lista=hoje_lista, historico=historico, pausados=pausados,
                           quando=svc_regua.quando, email_ligado=correio.ligado(), hora=svc_regua.HORA)


@bp.route("/previsao", methods=["GET", "POST"])
@login_obrigatorio("financeiro")
def previsao():
    """Previsão de caixa por semana, com o aviso de saldo apertado e o que fazer."""
    from erp.models import Empresa
    from erp.services import previsao_caixa as svc_prev
    from erp.util import numero
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        try:
            if (request.form.get("saldo") or "").strip():
                e.caixa_saldo = numero(request.form.get("saldo"))
                e.caixa_saldo_em = hoje()
            e.caixa_minimo = numero(request.form.get("minimo"), padrao=None) if (request.form.get("minimo") or "").strip() else None
            db.session.commit()
            flash("Previsão atualizada.", "ok")
        except ValueError:
            db.session.rollback()
            flash("Valor inválido.", "erro")
        return redirect(url_for("fin.previsao"))
    a = request.args
    filtros = {"vencidas": a.get("vencidas", "1") == "1", "a_faturar": a.get("a_faturar", "1") == "1",
               "propostas": a.get("propostas") == "1"}
    r = svc_prev.calcular(e, **filtros)
    from erp.models import ContaBancaria
    tem_banco = ContaBancaria.query.filter(ContaBancaria.ativa.is_(True), ContaBancaria.saldo.isnot(None)).count()
    return render_template("fin/previsao.html", r=r, e=e, f=filtros, tem_banco=tem_banco)


# ---------- conta a pagar pela foto do boleto/nota ----------
@bp.route("/ler-conta", methods=["GET", "POST"])
@login_obrigatorio("financeiro")
def ler_conta():
    from erp.models import DocumentoConta
    from erp.services import correspondencia
    from erp.services import ler_conta as svc_ler
    if request.method == "POST":
        arquivos = [a for a in request.files.getlist("arquivos") if a and a.filename][:5]
        if not arquivos:
            flash("Tire a foto ou escolha o arquivo do boleto/nota.", "erro")
            return redirect(url_for("fin.ler_conta"))
        lidos = []
        for arq in arquivos:
            try:
                doc = svc_ler.receber_arquivo(arq.filename, arq.read(), g.usuario.nome)
                db.session.commit()
            except svc_ler.ErroConta as e:
                db.session.rollback()
                flash(str(e), "erro")
                continue
            try:
                svc_ler.ler(doc)
            except correspondencia.ErroIA as e:
                doc.status, doc.erro = "erro", str(e)[:300]
            db.session.commit()
            lidos.append(doc)
        if len(lidos) == 1:
            return redirect(url_for("fin.conta_lida", did=lidos[0].id))
        flash(f"{len(lidos)} documento(s) lido(s): confira cada um abaixo.", "ok")
        return redirect(url_for("fin.ler_conta"))
    pendentes = DocumentoConta.query.filter(DocumentoConta.status.in_(("lido", "erro"))).order_by(DocumentoConta.id.desc()).all()
    recentes = DocumentoConta.query.filter_by(status="lancado").order_by(DocumentoConta.id.desc()).limit(20).all()
    return render_template("fin/ler_conta.html", pendentes=pendentes, recentes=recentes, dados=svc_ler.dados,
                           ia_ligada=correspondencia.ia_ligada())


@bp.route("/ler-conta/<int:did>", methods=["GET", "POST"])
@login_obrigatorio("financeiro")
def conta_lida(did):
    from erp.models import DocumentoConta
    from erp.services import correspondencia
    from erp.services import ler_conta as svc_ler
    doc = achar(DocumentoConta, did)
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "descartar":
                doc.status = "descartado"
                db.session.commit()
                flash("Documento descartado.", "ok")
                return redirect(url_for("fin.ler_conta"))
            if acao == "reler":
                svc_ler.ler(doc)
                db.session.commit()
                return redirect(url_for("fin.conta_lida", did=doc.id))
            criados = svc_ler.lancar(doc, request.form, g.usuario.nome)
            db.session.commit()
            flash(f"{len(criados)} conta(s) a pagar lançada(s).", "ok")
            return redirect(url_for("fin.inicio", tipo="pagar"))
        except (svc_ler.ErroConta, correspondencia.ErroIA) as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(url_for("fin.conta_lida", did=doc.id))
    d = svc_ler.dados(doc)
    forn = svc_ler.fornecedor_para(d.get("fornecedor_nome"), d.get("fornecedor_cnpj")) if d else None
    parcelas = d.get("parcelas") or [{"vencimento": "", "valor": d.get("valor_total") or ""}]
    from erp.models import Lancamento
    lancados = Lancamento.query.filter_by(documento_conta_id=doc.id).all()
    return render_template("fin/conta_lida.html", doc=doc, d=d, forn=forn, parcelas=parcelas, lancados=lancados,
                           categorias=svc.CATEGORIAS["pagar"])


@bp.get("/ler-conta/<int:did>/arquivo")
@login_obrigatorio("financeiro")
def conta_arquivo(did):
    from flask import Response

    from erp.models import DocumentoConta
    doc = achar(DocumentoConta, did)
    return Response(doc.conteudo, mimetype=doc.mime, headers={"Content-Disposition": "inline",
                                                              "X-Content-Type-Options": "nosniff"})
