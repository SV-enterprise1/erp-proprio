"""Contas bancárias, importação do extrato OFX e conciliação com o contas a pagar/receber."""
from flask import Blueprint, flash, g, jsonify, make_response, redirect, render_template, request, url_for

from erp.models import ContaBancaria, ExtratoLinha, Lancamento, db
from erp.seguranca import login_obrigatorio
from erp.services import banco as svc, pluggy
from erp.services.financeiro import CATEGORIAS
from erp.views import achar, autor

bp = Blueprint("banco", __name__, url_prefix="/financeiro/banco")
BANCOS = ["C6 Bank", "Itaú", "Bradesco", "Banco do Brasil", "Caixa", "Santander", "Inter", "Sicoob", "Sicredi", "Outro"]


@bp.get("/")
@login_obrigatorio("financeiro")
def inicio():
    situacao = request.args.get("situacao", "pendente")
    conta_id = request.args.get("conta", type=int)
    q = ExtratoLinha.query
    if situacao in ("pendente", "conciliada", "ignorada"):
        q = q.filter_by(status=situacao)
    if conta_id:
        q = q.filter_by(conta_id=conta_id)
    linhas = q.order_by(ExtratoLinha.data.desc(), ExtratoLinha.id.desc()).limit(300).all()
    sugestoes = {x.id: svc.sugestoes(x) for x in linhas if x.status == "pendente"}
    abertos = {t: Lancamento.query.filter(Lancamento.tipo == t, Lancamento.pago_em.is_(None))
               .order_by(Lancamento.vencimento).limit(300).all() for t in ("receber", "pagar")}
    saldo, contas = svc.saldo_total()
    pc = pluggy.config()
    html = render_template("banco/inicio.html", linhas=linhas, sugestoes=sugestoes, abertos=abertos, contas=contas,
                           saldo=saldo, situacao=situacao, conta_id=conta_id, bancos=BANCOS, categorias=CATEGORIAS,
                           pc=pc, widget=pluggy.WIDGET, status_pluggy=pluggy.STATUS)
    db.session.commit()
    resp = make_response(html)
    # só nesta página: o widget da Pluggy (script da CDN e a janela de conexão em connect.pluggy.ai)
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline' https://*.pluggy.ai; "
        "script-src 'self' https://cdn.pluggy.ai; frame-src https://*.pluggy.ai; "
        "connect-src 'self' https://*.pluggy.ai; font-src 'self' data: https:; frame-ancestors 'none'")
    return resp


# ---------- banco conectado (Pluggy / Open Finance) ----------
@bp.post("/pluggy/chaves")
@login_obrigatorio("financeiro")
def pluggy_chaves():
    c = pluggy.config()
    f = request.form
    try:
        pluggy.salvar_chaves(c, f.get("client_id"), f.get("client_secret"), f.get("sandbox"))
        pluggy.cliente(c).testar()
    except pluggy.ErroPluggy as e:
        db.session.rollback()
        flash(str(e), "erro")
        return redirect(url_for("banco.inicio"))
    db.session.commit()
    flash("Chaves da Pluggy conferidas. Agora clique em \"Conectar banco\".", "ok")
    return redirect(url_for("banco.inicio"))


@bp.post("/pluggy/token")
@login_obrigatorio("financeiro")
def pluggy_token():
    """Token de 30 minutos para abrir o widget (nova conexão ou reconectar a de uma conta)."""
    item_id = ""
    if request.form.get("conta", type=int):
        item_id = achar(ContaBancaria, request.form.get("conta", type=int)).pluggy_item_id
    try:
        token = pluggy.cliente().connect_token(item_id or None, f"empresa-{g.usuario.empresa_id}")
    except pluggy.ErroPluggy as e:
        return jsonify(ok=False, erro=str(e)), 400
    return jsonify(ok=True, token=token, sandbox=pluggy.config().sandbox, item=item_id)


@bp.post("/pluggy/item")
@login_obrigatorio("financeiro")
def pluggy_item():
    """O widget conectou um banco: liga as contas e já traz o extrato."""
    dados = request.get_json(silent=True) or {}
    item_id = str(dados.get("item") or "")[:64]
    if not item_id:
        return jsonify(ok=False, erro="Conexão sem identificador."), 400
    try:
        r = pluggy.vincular_item(item_id, autor())
    except pluggy.ErroPluggy as e:
        db.session.rollback()
        return jsonify(ok=False, erro=str(e)), 400
    db.session.commit()
    flash(f"Banco conectado: {r['contas']} conta(s), {r['novas']} lançamento(s) do extrato, {r['automaticas']} "
          "baixado(s) sozinho(s).", "ok")
    return jsonify(ok=True)


@bp.post("/pluggy/conta/<int:cid>")
@login_obrigatorio("financeiro")
def pluggy_conta(cid):
    conta = achar(ContaBancaria, cid)
    acao = request.form.get("acao")
    try:
        if acao == "sincronizar":
            r = pluggy.sincronizar_conta(conta, autor=autor())
            flash(f"{conta.nome}: {r['novas']} lançamento(s) novo(s), {r['automaticas']} baixado(s) sozinho(s).", "ok")
        elif acao == "banco":
            status = pluggy.atualizar_no_banco(conta)
            flash(f"Pedido enviado ao banco ({pluggy.STATUS.get(status, status)}). Os lançamentos novos chegam em "
                  "alguns minutos: depois clique em \"Buscar extrato\".", "ok")
        elif acao == "desconectar":
            conta.pluggy_item_id = conta.pluggy_conta_id = conta.pluggy_status = ""
            flash(f"{conta.nome} desconectada (o extrato já importado continua). Para revogar o acesso de vez, "
                  "remova a conexão também no app do banco.", "ok")
    except pluggy.ErroPluggy as e:
        db.session.rollback()
        flash(str(e), "erro")
        return redirect(url_for("banco.inicio"))
    db.session.commit()
    return redirect(url_for("banco.inicio"))


@bp.post("/conta")
@login_obrigatorio("financeiro")
def conta():
    f = request.form
    nome = " ".join((f.get("nome") or "").split())[:80]
    if not nome:
        flash("Dê um nome para a conta (ex.: C6 movimento).", "erro")
    else:
        db.session.add(ContaBancaria(nome=nome, banco=(f.get("banco") or "")[:40], agencia=(f.get("agencia") or "")[:10],
                                     conta=(f.get("conta") or "")[:20]))
        db.session.commit()
        flash("Conta bancária cadastrada. Agora importe o extrato OFX dela.", "ok")
    return redirect(url_for("banco.inicio"))


@bp.post("/importar")
@login_obrigatorio("financeiro")
def importar():
    c = achar(ContaBancaria, request.form.get("conta_id", type=int) or 0)
    arq = request.files.get("arquivo")
    if not arq or not arq.filename:
        flash("Escolha o arquivo OFX do extrato.", "erro")
        return redirect(url_for("banco.inicio"))
    try:
        r = svc.importar(c, arq.read(), autor())
    except svc.ErroBanco as e:
        db.session.rollback()
        flash(str(e), "erro")
        return redirect(url_for("banco.inicio"))
    db.session.commit()
    flash(f"Extrato de {c.nome}: {r['lidas']} lançamento(s) no arquivo, {r['novas']} novo(s); {r['automaticas']} "
          f"baixado(s) sozinho(s), {r['pendentes']} para conciliar.", "ok")
    return redirect(url_for("banco.inicio", conta=c.id))


@bp.post("/linha/<int:xid>")
@login_obrigatorio("financeiro")
def linha(xid):
    x = achar(ExtratoLinha, xid)
    f = request.form
    acao = f.get("acao")
    try:
        if acao == "baixar":
            ids = [int(i) for i in (f.get("lancamento_id") or "").split(",") if i.strip().isdigit()][:6]
            if not ids:
                raise svc.ErroBanco("Escolha o título.")
            titulos = [achar(Lancamento, i) for i in ids]
            svc.baixar_varios(x, titulos, autor())
            flash(f"Conciliado: {len(titulos)} título(s) baixado(s) na data do banco.", "ok")
        elif acao == "criar":
            cat = f.get("categoria") or "Outros"
            svc.criar_lancamento(x, f.get("descricao"), cat, autor())
            flash("Lançamento criado e conciliado.", "ok")
        elif acao == "ignorar" and x.status == "pendente":
            x.status = "ignorada"
        elif acao == "desfazer":
            svc.desfazer(x, autor())
            flash("Conciliação desfeita: o título voltou a ficar em aberto.", "ok")
    except svc.ErroBanco as e:
        db.session.rollback()
        flash(str(e), "erro")
        return redirect(request.referrer or url_for("banco.inicio"))
    db.session.commit()
    return redirect(request.referrer or url_for("banco.inicio"))
