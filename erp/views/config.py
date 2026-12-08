"""Dados da empresa e usuários."""
from decimal import Decimal

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for, session

from erp.models import ACESSOS, AREA_MODULO, AREAS, MODULOS, PAPEIS, Empresa, Usuario, db
from erp.seguranca import login_obrigatorio
from erp.util import CENTAVO, numero, so_digitos
from erp.views import achar

bp = Blueprint("cfg", __name__, url_prefix="/config")


@bp.route("/", methods=["GET", "POST"])
@login_obrigatorio("config")
def empresa():
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        f = request.form
        try:
            markup = numero(f.get("markup_padrao"), CENTAVO, Decimal(60))
            imposto = numero(f.get("imposto_venda"), CENTAVO, Decimal(0))
        except ValueError:
            flash("Confira markup e imposto (%).", "erro")
            return redirect(request.url)
        e.nome = (f.get("nome") or e.nome).strip()[:160]
        e.documento = so_digitos(f.get("documento"))
        e.uf = (f.get("uf") or "").upper()[:2]
        e.telefone = (f.get("telefone") or "").strip()[:30]
        e.endereco = (f.get("endereco") or "").strip()[:300]
        e.markup_padrao, e.imposto_venda = markup, imposto
        try:
            dmax = numero(f.get("desconto_max"), CENTAVO, Decimal(e.desconto_max or 10))
        except (ValueError, ArithmeticError):
            dmax = Decimal(e.desconto_max or 10)
        e.desconto_max = min(max(dmax, Decimal(0)), Decimal(100))
        if f.get("modulos_no_form"):
            for m in MODULOS:
                e.ligar(m, bool(f.get(f"modulo_{m}")))
        db.session.commit()
        flash("Dados da empresa salvos.", "ok")
        return redirect(request.url)
    return render_template("cfg/empresa.html", e=e, modulos=MODULOS)


@bp.route("/usuarios", methods=["GET", "POST"])
@login_obrigatorio("config")
def usuarios():
    if request.method == "POST":
        f = request.form
        papel = f.get("papel") if f.get("papel") in PAPEIS else "vendedor"
        # só o dono cria dono, promove a dono ou mexe num dono (senha, 2 etapas): quem recebeu o acesso a
        # Configurações não vira dono nem toma a conta do dono
        if g.usuario.papel != "dono" and papel == "dono":
            flash("Só o dono pode dar o papel de dono.", "erro")
            return redirect(request.url)
        if f.get("id"):
            u = achar(Usuario, int(f["id"]))
            if u.papel == "dono" and g.usuario.papel != "dono":
                flash("Só o dono altera um usuário dono.", "erro")
                return redirect(request.url)
            if u.id == g.usuario.id and g.usuario.papel != "dono":
                flash("O seu próprio papel e as suas permissões só o dono muda.", "erro")
                return redirect(request.url)
            if u.id == g.usuario.id and (papel != "dono" or not f.get("ativo")):
                flash("Você não pode tirar o seu próprio acesso de dono.", "erro")
                return redirect(request.url)
            u.papel, u.ativo = papel, bool(f.get("ativo"))
            if f.get("personalizar") and papel != "dono":
                u.acessos = ",".join(a for a in AREAS if a in f.getlist("area"))
                if not u.acessos:
                    flash("Marque pelo menos uma permissão (ou desative o usuário).", "erro")
                    db.session.rollback()
                    return redirect(request.url)
            elif "personalizar_no_form" in f:
                u.acessos = ""
            if f.get("senha"):
                if len(f["senha"]) < 8:
                    flash("A senha precisa de pelo menos 8 caracteres.", "erro")
                    return redirect(request.url)
                u.definir_senha(f["senha"])
            if f.get("desligar_duas") and u.totp_ativo:
                from erp.services import duas_etapas
                duas_etapas.desligar(u)
                u.sessao_versao = (u.sessao_versao or 0) + 1
            db.session.commit()
            flash("Usuário atualizado.", "ok")
            return redirect(request.url)
        email = (f.get("email") or "").strip().lower()
        nome = (f.get("nome") or "").strip()[:120]
        existe = db.session.execute(db.select(Usuario).filter_by(email=email),
                                    execution_options={"todas_empresas": True}).first()
        if not nome or "@" not in email:
            flash("Informe nome e e-mail.", "erro")
        elif existe:
            flash("Esse e-mail já é usado.", "erro")
        elif len(f.get("senha") or "") < 8:
            flash("A senha precisa de pelo menos 8 caracteres.", "erro")
        else:
            u = Usuario(nome=nome, email=email, papel=papel)
            u.definir_senha(f["senha"])
            db.session.add(u)
            db.session.commit()
            flash(f"Usuário {nome} criado. Passe o e-mail e a senha para ele entrar.", "ok")
        return redirect(request.url)
    e = g.usuario.empresa
    areas = {a: n for a, n in AREAS.items()
             if not AREA_MODULO.get(a[:-4] if a.endswith("_ver") else a) or e.tem(AREA_MODULO[a.replace("_ver", "")])}
    return render_template("cfg/usuarios.html", usuarios=Usuario.query.order_by(Usuario.nome).all(), papeis=PAPEIS,
                           areas=areas, padroes={p: ACESSOS[p] for p in ACESSOS})


@bp.route("/minha-senha", methods=["GET", "POST"])
@login_obrigatorio()
def minha_senha():
    from erp.models import AparelhoConfiavel
    from erp.services import codigo
    u = g.usuario
    if request.method == "POST":
        f = request.form
        acao = f.get("acao") or "senha"
        if acao == "lembrar":
            try:
                valor = codigo.lembrar(u, f.get("nome") or request.user_agent.string[:60])
                db.session.commit()
            except codigo.ErroCodigo as e:
                flash(str(e), "erro")
                return redirect(url_for("cfg.minha_senha"))
            flash("Aparelho lembrado: da próxima vez, entre só com o código.", "ok")
            resp = redirect(url_for("cfg.minha_senha"))
            resp.set_cookie(codigo.COOKIE, valor, max_age=codigo.DIAS * 86400, httponly=True, samesite="Lax",
                            secure=current_app.config.get("SESSION_COOKIE_SECURE", False))
            return resp
        if acao == "esquecer":
            codigo.esquecer(u, f.get("aparelho", type=int))
            db.session.commit()
            flash("Aparelho esquecido: nele, só com e-mail e senha.", "ok")
            return redirect(url_for("cfg.minha_senha"))
        if acao == "duas_ativar":
            from erp.services import duas_etapas
            segredo = session.get("totp_novo")
            if not segredo:
                flash("Comece de novo a ativação.", "erro")
                return redirect(url_for("cfg.minha_senha"))
            try:
                duas_etapas.ativar(u, segredo, f.get("codigo"))
                session.pop("totp_novo", None)
                db.session.commit()
                flash("Verificação em duas etapas ligada: a partir de agora, depois da senha, o código do aplicativo.",
                      "ok")
            except duas_etapas.ErroDuasEtapas as e:
                flash(str(e), "erro")
            return redirect(url_for("cfg.minha_senha"))
        if not u.confere(f.get("atual") or ""):
            flash("Senha atual incorreta.", "erro")
        elif acao == "duas_iniciar":
            from erp.services import duas_etapas
            session["totp_novo"] = duas_etapas.novo_segredo()
            return redirect(url_for("cfg.minha_senha") + "#duas-etapas")
        elif acao == "duas_desligar":
            from erp.services import duas_etapas
            if not duas_etapas.conferir(u, f.get("codigo")):
                flash("Código do aplicativo errado.", "erro")
            else:
                duas_etapas.desligar(u)
                db.session.commit()
                flash("Verificação em duas etapas desligada.", "ok")
            return redirect(url_for("cfg.minha_senha"))
        elif acao == "sair_outros":
            u.sessao_versao = (u.sessao_versao or 0) + 1
            session["sv"] = u.sessao_versao
            atual = codigo.aparelho_do_cookie(request.cookies.get(codigo.COOKIE))
            for a in AparelhoConfiavel.query.filter_by(usuario_id=u.id, ativo=True).all():
                if not atual or a.id != atual.id:
                    a.ativo = False  # o código rápido também deixa de valer nos outros aparelhos
            db.session.commit()
            flash("Pronto: todos os outros aparelhos e navegadores saíram do sistema.", "ok")
            return redirect(url_for("cfg.minha_senha"))
        elif acao == "codigo":
            try:
                if f.get("tirar"):
                    u.definir_pin("")
                    codigo.esquecer(u)
                    msg = "Código retirado e aparelhos esquecidos."
                else:
                    pin = codigo.validar_pin((f.get("codigo") or "").strip())
                    if pin != (f.get("confirmar") or "").strip():
                        raise codigo.ErroCodigo("Os dois códigos não são iguais.")
                    u.definir_pin(pin)
                    msg = "Código definido. Agora marque \"lembrar este aparelho\" nos aparelhos que você usa."
                db.session.commit()
                flash(msg, "ok")
            except codigo.ErroCodigo as e:
                flash(str(e), "erro")
            return redirect(url_for("cfg.minha_senha"))
        elif len(f.get("nova") or "") < 8:
            flash("A nova senha precisa de pelo menos 8 caracteres.", "erro")
        else:
            u.definir_senha(f["nova"])
            session["sv"] = u.sessao_versao  # este navegador continua; os outros saem
            db.session.commit()
            flash("Senha trocada. Os outros aparelhos com o seu login saíram do sistema.", "ok")
            return redirect(url_for("painel.inicio"))
    aparelhos = AparelhoConfiavel.query.filter_by(usuario_id=u.id, ativo=True).order_by(AparelhoConfiavel.id.desc()).all()
    atual = codigo.aparelho_do_cookie(request.cookies.get(codigo.COOKIE))
    novo, qr = session.get("totp_novo"), None
    if novo and not u.totp_ativo:
        from erp.services import duas_etapas
        qr = duas_etapas.qr_png_dataurl(duas_etapas.uri(u, novo, f"ERP {u.empresa.nome}"[:40]))
    return render_template("cfg/senha.html", aparelhos=aparelhos, atual=atual if atual and atual.usuario_id == u.id else None,
                           totp_novo=novo if qr else None, totp_qr=qr)


@bp.route("/agenda", methods=["GET", "POST"])
@login_obrigatorio("config")
def agenda():
    from erp.services import agenda as svc
    c = svc.config()
    if request.method == "POST":
        f = request.form
        acao = f.get("acao")
        try:
            if acao == "credencial":
                arq = request.files.get("arquivo")
                if not arq or not arq.filename:
                    raise svc.ErroAgenda("Escolha o arquivo JSON da conta de serviço.")
                svc.salvar_credencial(c, arq.read())
                flash(f"Chave salva. Agora compartilhe a agenda com {c.conta_servico}.", "ok")
            elif acao == "salvar":
                c.calendario_id = (f.get("calendario_id") or "").strip()[:200]
                dias = f.get("dias_antes", type=int) or 3
                c.dias_antes = max(1, min(dias, 28))
                c.pagar, c.receber = bool(f.get("pagar")), bool(f.get("receber"))
                if f.get("ligada"):
                    svc.conectar(c).testar()
                    c.ligada = True
                    r = svc.sincronizar(c)
                    flash(f"Agenda ligada: {r['criados']} evento(s) criado(s), {r['atualizados']} atualizado(s), "
                          f"{r['apagados']} apagado(s).", "ok")
                else:
                    c.ligada = False
                    flash("Configuração salva (agenda desligada).", "ok")
            elif acao == "sincronizar":
                r = svc.sincronizar(c)
                flash(f"Sincronizado: {r['criados']} criado(s), {r['atualizados']} atualizado(s), "
                      f"{r['apagados']} apagado(s).", "ok")
            elif acao == "desligar":
                n = svc.desligar(c)
                flash(f"Agenda desligada e {n} evento(s) apagado(s) dela.", "ok")
        except svc.ErroAgenda as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(request.url)
        db.session.commit()
        return redirect(request.url)
    proximos, total = svc.resumo_proximos(c)
    return render_template("cfg/agenda.html", c=c, proximos=proximos, total=total, avisos=svc.avisos(c.dias_antes))


@bp.route("/cobranca", methods=["GET", "POST"])
@login_obrigatorio("config")
def cobranca():
    from erp.services import asaas, pix
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        f = request.form
        try:
            if f.get("acao") == "testar":
                flash(f"Asaas conectado: {asaas.testar(e)}.", "ok")
            else:
                chave = (f.get("pix_chave") or "").strip()
                e.pix_chave = pix.normalizar_chave(chave) if chave else ""
                e.pix_nome = " ".join((f.get("pix_nome") or "").split())[:25]
                e.pix_cidade = " ".join((f.get("pix_cidade") or "").split())[:15]
                if e.pix_chave:
                    pix.payload(e.pix_chave, e.pix_nome, e.pix_cidade, 1)  # confere se gera um PIX válido
                if f.get("asaas_remover"):
                    e.asaas_chave = ""
                else:
                    asaas.salvar_chave(e, f.get("asaas_chave"), f.get("asaas_ambiente"))
                flash("Cobrança salva.", "ok")
            db.session.commit()
        except (pix.ErroPix, asaas.ErroAsaas) as ex:
            db.session.rollback()
            flash(str(ex), "erro")
        return redirect(url_for("cfg.cobranca"))
    return render_template("cfg/cobranca.html", e=e, asaas_ligado=asaas.ligado(e))


@bp.route("/backup", methods=["GET", "POST"])
@login_obrigatorio("config")
def backup():
    from erp.services import backup as svc_backup
    from erp.services import saude
    if request.method == "POST" and request.form.get("acao") == "testar":
        arquivo, _nome, _ = svc_backup.gerar(g.usuario.empresa_id)
        with arquivo:
            resultado = svc_backup.testar(arquivo)
        r = saude.registrar_teste_copia(g.usuario.empresa_id, resultado, "manual")
        if r["ok"]:
            flash(f"Restauração testada: {r['tabelas']} tabelas e {r['registros']} registros voltaram completos.", "ok")
        else:
            flash("A cópia não restaurou completa: veja os problemas abaixo.", "erro")
        return redirect(url_for("cfg.backup"))
    if request.args.get("baixar"):
        arquivo, nome, _ = svc_backup.gerar(g.usuario.empresa_id, arquivos=request.args.get("arquivos") == "1")
        from flask import send_file
        return send_file(arquivo, mimetype="application/zip", as_attachment=True, download_name=nome)
    e = db.session.get(Empresa, g.usuario.empresa_id)
    return render_template("cfg/backup.html", e=e, tc=saude.estado(f"teste_copia:{e.id}"))


@bp.route("/saude", methods=["GET", "POST"])
@login_obrigatorio("config")
def saude():
    from erp.models import ErroSistema
    from erp.services import saude as svc_saude
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "checar":
            r = svc_saude.checar(empresa_id=g.usuario.empresa_id)
            flash(f"Checagem: {r['total']} tela(s) abertas, " + ("nenhuma com erro." if r["ok"] else
                  f"{len(r['falhas'])} com erro."), "ok" if r["ok"] else "erro")
        elif acao == "testar_email":
            from erp.services import correio
            try:
                correio.enviar(g.usuario.email, "Teste do e-mail do sistema",
                               "Se você recebeu esta mensagem, o e-mail do sistema está funcionando: resumo semanal, "
                               "régua de cobrança e pacote do contador já podem sair por e-mail.")
                flash(f"E-mail de teste enviado para {g.usuario.email}. Confira a caixa de entrada (e o spam).", "ok")
            except correio.ErroCorreio as e:
                flash(f"O e-mail não saiu: {str(e).rstrip('.')}. Confira as variáveis SMTP no Render.", "erro")
        elif acao in ("resolver", "resolver_todos"):
            q = ErroSistema.query.filter(ErroSistema.empresa_id == g.usuario.empresa_id, ErroSistema.resolvido.is_(False))
            if acao == "resolver":
                q = q.filter(ErroSistema.id == (request.form.get("erro", type=int) or 0))
            for e in q.all():
                e.resolvido = True
            db.session.commit()
            flash("Marcado como resolvido.", "ok")
        return redirect(url_for("cfg.saude"))
    from erp.services import correio
    return render_template("cfg/saude.html", s=svc_saude.resumo(g.usuario.empresa_id), email_ligado=correio.ligado())


@bp.get("/auditoria")
@login_obrigatorio("config")
def auditoria():
    from datetime import datetime, timedelta

    from erp.models import Auditoria
    from erp.services import auditoria as svc_aud
    from erp.util import data
    a = request.args
    q = Auditoria.query
    if a.get("entidade") in svc_aud.ROTULOS:
        q = q.filter(Auditoria.entidade == a["entidade"])
    if a.get("id", type=int):
        q = q.filter(Auditoria.entidade_id == a.get("id", type=int))
    if (a.get("usuario") or "").strip():
        q = q.filter(Auditoria.usuario.ilike(f"%{a['usuario'].strip()}%"))
    if (a.get("busca") or "").strip():
        q = q.filter(db.or_(Auditoria.resumo.ilike(f"%{a['busca'].strip()}%"), Auditoria.mudancas.ilike(f"%{a['busca'].strip()}%")))
    try:
        de, ate = data(a.get("de")), data(a.get("ate"))
    except ValueError:
        de = ate = None
    if de:
        q = q.filter(Auditoria.quando >= datetime.combine(de, datetime.min.time()) + timedelta(hours=3))
    if ate:
        q = q.filter(Auditoria.quando < datetime.combine(ate + timedelta(days=1), datetime.min.time()) + timedelta(hours=3))
    itens = q.order_by(Auditoria.quando.desc(), Auditoria.id.desc()).limit(300).all()
    return render_template("cfg/auditoria.html", itens=itens, rotulos=svc_aud.ROTULOS, mudancas=svc_aud.mudancas, f=a)


@bp.route("/treino", methods=["GET", "POST"])
@login_obrigatorio("config")
def treino():
    from erp.services import treino as svc
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if e.treino_de:
        flash("Você está na empresa de treino. Para criar ou apagar o treino, entre na empresa de verdade.", "erro")
        return redirect(url_for("painel.inicio"))
    acessos, senha = None, None
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "criar":
                _t, senha, acessos = svc.criar(e)
                flash("Empresa de treino criada. Anote a senha abaixo: ela não aparece de novo.", "ok")
            elif acao == "senhas":
                senha, acessos = svc.novas_senhas(e)
                flash("Senhas novas do treino. Anote: elas não aparecem de novo.", "ok")
            elif acao == "apagar":
                svc.apagar(e)
                flash("Empresa de treino apagada, com tudo o que tinha.", "ok")
                return redirect(url_for("cfg.treino"))
        except svc.ErroTreino as ex:
            db.session.rollback()
            flash(str(ex), "erro")
            return redirect(url_for("cfg.treino"))
    t = svc.da_empresa(e.id)
    resp = render_template("cfg/treino.html", t=t, usuarios=svc.usuarios(t) if t else [], acessos=acessos,
                           senha=senha)
    if senha:  # a senha só aparece nesta resposta: não fica em cache
        from flask import make_response
        resp = make_response(resp)
        resp.headers["Cache-Control"] = "no-store"
    return resp
