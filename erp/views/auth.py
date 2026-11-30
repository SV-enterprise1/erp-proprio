from flask import Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for

from erp.models import Empresa, Usuario, db
from erp.seguranca import bloqueado, entrar as fazer_login, limpar_falhas, registrar_falha
from erp.tenant import usar_empresa

bp = Blueprint("auth", __name__)


def nova_empresa(nome_empresa, nome, email, senha):
    """Cria a empresa e o usuário dono. Devolve (usuario, erro)."""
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
        db.session.commit()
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
        if u and u.ativo and u.confere(request.form.get("senha") or ""):
            limpar_falhas(chave)
            fazer_login(u)
            from erp.services import auditoria
            auditoria.evento("entrou", u, "Entrou com e-mail e senha")
            proximo = request.args.get("proximo") or ""
            return redirect(proximo if proximo.startswith("/") and not proximo.startswith("//")
                            else url_for("painel.inicio"))
        registrar_falha(chave)
        if u:
            from erp.services import auditoria
            auditoria.evento("falhou", u, "Senha errada")
        flash("E-mail ou senha incorretos.", "erro")
        return render_template("auth/entrar.html", email=email), 401
    from erp.services import codigo
    a = codigo.aparelho_do_cookie(request.cookies.get(codigo.COOKIE))
    return render_template("auth/entrar.html", aparelho=a, nome_aparelho=_nome_usuario(a))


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
    proximo = request.args.get("proximo") or ""
    return redirect(proximo if proximo.startswith("/") and not proximo.startswith("//") else url_for("painel.inicio"))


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
