import time
from datetime import timedelta

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for

from erp.models import Empresa, Usuario, agora_utc, db
from erp.seguranca import bloqueado, destino_seguro, entrar as fazer_login, limpar_falhas, registrar_falha
from erp.tenant import usar_empresa

bp = Blueprint("auth", __name__)


def nova_empresa(nome_empresa, nome, email, senha, confirmar=True):
    """Cria a empresa e o usuário dono. Devolve (usuario, erro). confirmar=False só grava junto com o resto (quem
    chama confirma ou desfaz tudo)."""
    nome_empresa, nome, email = (nome_empresa or "").strip(), (nome or "").strip(), (email or "").strip().lower()
    if not nome_empresa or not nome:
        return None, "Informe o nome da empresa e o seu."
    if "@" not in email or len(email) > 120:
        return None, "E-mail inválido."
    if len(senha or "") < 8:
        return None, "A senha precisa de pelo menos 8 caracteres."
    existe = db.session.execute(db.select(Usuario).filter_by(email=email),
                                execution_options={"todas_empresas": True}).first()
    if existe:
        return None, "Já existe um usuário com esse e-mail."
    emp = Empresa(nome=nome_empresa[:160])
    db.session.add(emp)
    db.session.flush()
    with usar_empresa(emp.id):
        u = Usuario(nome=nome[:120], email=email, papel="dono", empresa_id=emp.id)
        u.definir_senha(senha)
        db.session.add(u)
        if confirmar:
            db.session.commit()
        else:
            db.session.flush()
    return u, None


@bp.route("/entrar", methods=["GET", "POST"])
def entrar():
    if g.usuario:
        return redirect(url_for("painel.inicio"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        chave = f"{request.remote_addr}|{email}"
        if bloqueado(chave):
            flash("Muitas tentativas. Espere 15 minutos.", "erro")
            return render_template("auth/entrar.html", email=email), 429
        u = db.session.execute(db.select(Usuario).filter_by(email=email),
                               execution_options={"todas_empresas": True}).scalar_one_or_none()
        if u and conta_bloqueada(u):
            flash("Muitas tentativas. Espere 15 minutos.", "erro")
            return render_template("auth/entrar.html", email=email), 429
        if u and u.ativo and u.confere(request.form.get("senha") or ""):
            limpar_falhas(chave)
            proximo = destino_seguro(request.args.get("proximo"), url_for("painel.inicio"))
            if u.totp_ativo:  # falta o código do aplicativo
                session.clear()
                session.update(pre_uid=u.id, pre_em=int(time.time()), pre_prox=proximo)
                return redirect(url_for("auth.verificar"))
            _zerar(u)
            fazer_login(u)
            from erp.services import auditoria
            auditoria.evento("entrou", u, "Entrou com e-mail e senha")
            return redirect(proximo)
        registrar_falha(chave)
        if u:
            falha_da_conta(u)
            from erp.services import auditoria
            auditoria.evento("falhou", u, "Senha errada")
        flash("E-mail ou senha incorretos.", "erro")
        return render_template("auth/entrar.html", email=email), 401
    from erp.services import codigo
    a = codigo.aparelho_do_cookie(request.cookies.get(codigo.COOKIE))
    return render_template("auth/entrar.html", aparelho=a, nome_aparelho=_nome_usuario(a))


# ---------- bloqueio da conta (vale para tentativas de qualquer IP e sobrevive a reinícios) ----------
MAX_ERROS_CONTA, BLOQUEIO_CONTA = 10, timedelta(minutes=15)


def conta_bloqueada(u):
    return bool(u.senha_bloqueado_ate and u.senha_bloqueado_ate > agora_utc())


def falha_da_conta(u):
    u.senha_erros = (u.senha_erros or 0) + 1
    if u.senha_erros >= MAX_ERROS_CONTA:
        u.senha_bloqueado_ate, u.senha_erros = agora_utc() + BLOQUEIO_CONTA, 0
    with usar_empresa(u.empresa_id):
        db.session.commit()


def _zerar(u):
    if u.senha_erros or u.senha_bloqueado_ate:
        u.senha_erros, u.senha_bloqueado_ate = 0, None
        with usar_empresa(u.empresa_id):
            db.session.commit()


# ---------- segunda etapa ----------
@bp.route("/entrar/verificar", methods=["GET", "POST"])
def verificar():
    from erp.services import auditoria, duas_etapas
    uid, em = session.get("pre_uid"), session.get("pre_em") or 0
    if not uid or time.time() - em > 300:
        session.clear()
        flash("Entre de novo com e-mail e senha.", "erro")
        return redirect(url_for("auth.entrar"))
    u = db.session.execute(db.select(Usuario).filter_by(id=uid), execution_options={"todas_empresas": True}
                           ).scalar_one_or_none()
    if u is None or not u.ativo or conta_bloqueada(u):
        session.clear()
        flash("Muitas tentativas. Espere 15 minutos." if u and conta_bloqueada(u) else "Entre de novo.", "erro")
        return redirect(url_for("auth.entrar"))
    if request.method == "POST":
        if duas_etapas.conferir(u, request.form.get("codigo")):
            proximo = session.get("pre_prox") or url_for("painel.inicio")
            _zerar(u)
            with usar_empresa(u.empresa_id):
                db.session.commit()
            fazer_login(u)
            auditoria.evento("entrou", u, "Entrou com e-mail, senha e código do aplicativo")
            return redirect(destino_seguro(proximo, url_for("painel.inicio")))
        falha_da_conta(u)
        auditoria.evento("falhou", u, "Código do aplicativo errado")
        flash("Código errado. Use o código que está aparecendo agora no aplicativo.", "erro")
        return render_template("auth/verificar.html"), 401
    return render_template("auth/verificar.html")


def _nome_usuario(a):
    if a is None:
        return ""
    u = db.session.execute(db.select(Usuario).filter_by(id=a.usuario_id), execution_options={"todas_empresas": True}
                           ).scalar_one_or_none()
    return u.nome.split()[0] if u else ""


@bp.post("/entrar/codigo")
def entrar_codigo():
    from erp.services import auditoria, codigo
    a = codigo.aparelho_do_cookie(request.cookies.get(codigo.COOKIE))
    if a is None:
        flash("Este aparelho não está mais lembrado: entre com e-mail e senha.", "erro")
        return redirect(url_for("auth.entrar"))
    try:
        u = codigo.entrar(a, (request.form.get("codigo") or "").strip())
    except codigo.ErroCodigo as e:
        flash(str(e), "erro")
        return redirect(url_for("auth.entrar"))
    fazer_login(u)
    auditoria.evento("entrou", u, f"Entrou com o código no aparelho {a.nome}")
    return redirect(destino_seguro(request.args.get("proximo"), url_for("painel.inicio")))


def cadastro_liberado():
    """Cadastro aberto, ou o primeiro acesso de um sistema recém-publicado (nenhuma empresa ainda)."""
    return bool(current_app.config["CADASTRO_ABERTO"]) or db.session.query(Empresa.id).first() is None


@bp.route("/criar-conta", methods=["GET", "POST"])
def criar_conta():
    if not cadastro_liberado():
        flash("O cadastro de novas empresas está fechado.", "erro")
        return redirect(url_for("auth.entrar"))
    if request.method == "POST":
        f = request.form
        u, erro = nova_empresa(f.get("empresa"), f.get("nome"), f.get("email"), f.get("senha") or "")
        if erro:
            flash(erro, "erro")
            return render_template("auth/criar.html", f=f), 400
        fazer_login(u)
        flash("Empresa criada! Comece cadastrando seus produtos.", "ok")
        return redirect(url_for("painel.inicio"))
    return render_template("auth/criar.html", f={})


@bp.post("/sair")
def sair():
    session.clear()
    return redirect(url_for("auth.entrar"))
