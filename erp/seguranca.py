"""Login, permissões por papel, CSRF e limite de tentativas de senha."""
import secrets
import time
from functools import wraps

from flask import abort, flash, g, redirect, request, session, url_for
from markupsafe import Markup

from erp.models import Usuario, db
from erp.tenant import definir_empresa

_falhas = {}  # chave -> [falhas, bloqueado_ate]
MAX_FALHAS, BLOQUEIO = 5, 15 * 60


def bloqueado(chave):
    f = _falhas.get(chave)
    return bool(f and f[1] > time.time())


def registrar_falha(chave):
    f = _falhas.setdefault(chave, [0, 0])
    f[0] += 1
    if f[0] >= MAX_FALHAS:
        f[:] = [0, time.time() + BLOQUEIO]


def limpar_falhas(chave):
    _falhas.pop(chave, None)


_envios = {}


def excedeu(chave, maximo=20, janela=3600):
    """Limite de envios nas páginas abertas (links de cliente e fornecedor): no máximo `maximo` por `janela` segundos."""
    agora = time.time()
    lista = [t for t in _envios.get(chave, []) if agora - t < janela]
    lista.append(agora)
    _envios[chave] = lista
    if len(_envios) > 5000:  # não deixa a memória crescer sem fim
        for k in list(_envios)[:2500]:
            _envios.pop(k, None)
    return len(lista) > maximo


def destino_seguro(proximo, padrao):
    """Só volta para endereços do próprio sistema (nada de //site, /\\site ou esquemas)."""
    p = proximo or ""
    if p.startswith("/") and not p.startswith("//") and "\\" not in p and not any(ord(c) < 32 for c in p):
        return p
    return padrao


def entrar(u):
    session.clear()
    session["uid"] = u.id
    session["sv"] = u.sessao_versao or 0
    session["csrf"] = secrets.token_urlsafe(24)
    session.permanent = True


def token_csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def campo_csrf():
    return Markup(f'<input type="hidden" name="_csrf" value="{token_csrf()}">')


def ligar(app):
    app.jinja_env.globals["csrf"] = campo_csrf
    app.jinja_env.globals["token_csrf"] = token_csrf

    @app.before_request
    def _antes():
        g.usuario = None
        uid = session.get("uid")
        if uid:
            u = db.session.execute(db.select(Usuario).filter_by(id=uid),
                                   execution_options={"todas_empresas": True}).scalar_one_or_none()
            if u and u.ativo and u.empresa.ativa and session.get("sv", 0) == (u.sessao_versao or 0):
                g.usuario = u
                definir_empresa(u.empresa_id)
            else:
                session.clear()
        # /rotinas/* não usa sessão: é chamada pelo agendador com a senha ROTINAS_TOKEN no cabeçalho
        if request.method == "POST" and not request.path.startswith("/rotinas/") and not app.config.get("TESTING_SEM_CSRF"):
            enviado = request.form.get("_csrf") or request.headers.get("X-CSRF")
            if not enviado or not secrets.compare_digest(enviado, session.get("csrf", "")):
                abort(400, "Formulário expirado. Recarregue a página e tente de novo.")

    @app.after_request
    def _cabecalhos(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                                "frame-ancestors 'none'")
        if app.config.get("PRODUCAO"):
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return resp


def login_obrigatorio(area=None):
    def deco(fn):
        @wraps(fn)
        def interno(*a, **kw):
            if not g.get("usuario"):
                return redirect(url_for("auth.entrar", proximo=request.path))
            if area and not g.usuario.pode(area):
                flash("Seu usuário não tem acesso a esta área.", "erro")
                return redirect(url_for("painel.inicio"))
            return fn(*a, **kw)
        return interno
    return deco
