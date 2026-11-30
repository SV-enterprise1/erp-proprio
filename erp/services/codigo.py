"""Entrada rápida por código (4 a 6 números) num aparelho lembrado: a pessoa entra uma vez com e-mail e senha,
marca "lembrar este aparelho" e, daí em diante, nesse aparelho entra só com o código. O cookie guarda um token
(no banco fica só o resumo dele). 5 códigos errados bloqueiam por 15 minutos; o aparelho pode ser esquecido a
qualquer momento (e quem desativa o usuário corta todos)."""
import hashlib
import re
import secrets
from datetime import timedelta

from erp.models import AparelhoConfiavel, Usuario, agora_utc, db

COOKIE = "erp_aparelho"
DIAS = 180
MAX_ERROS = 5
BLOQUEIO = timedelta(minutes=15)


class ErroCodigo(Exception):
    pass


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def validar_pin(pin):
    if not re.fullmatch(r"\d{4,6}", pin or ""):
        raise ErroCodigo("O código tem de 4 a 6 números.")
    if len(set(pin)) == 1 or pin in "0123456789" or pin in "9876543210":
        raise ErroCodigo("Código fácil demais (1111, 1234...): escolha outro.")
    return pin


def lembrar(u, nome):
    """Cria o aparelho e devolve o valor do cookie."""
    if not u.pin_hash:
        raise ErroCodigo("Defina o seu código antes de lembrar o aparelho.")
    token = secrets.token_urlsafe(32)
    a = AparelhoConfiavel(usuario_id=u.id, token_hash=_hash(token), nome=" ".join((nome or "").split())[:80] or "Aparelho",
                          empresa_id=u.empresa_id)
    db.session.add(a)
    db.session.flush()
    return f"{a.id}.{token}"


def aparelho_do_cookie(valor):
    """O aparelho lembrado (de qualquer empresa) se o cookie confere; senão None."""
    m = re.fullmatch(r"(\d+)\.([A-Za-z0-9_-]{20,80})", valor or "")
    if not m:
        return None
    a = db.session.execute(db.select(AparelhoConfiavel).filter_by(id=int(m.group(1)), ativo=True),
                           execution_options={"todas_empresas": True}).scalar_one_or_none()
    if a is None or not secrets.compare_digest(a.token_hash, _hash(m.group(2))):
        return None
    u = db.session.execute(db.select(Usuario).filter_by(id=a.usuario_id), execution_options={"todas_empresas": True}
                           ).scalar_one_or_none()
    if u is None or not u.ativo or not u.empresa.ativa or not u.pin_hash:
        return None
    return a


def entrar(a, pin):
    """Confere o código. Devolve o usuário ou levanta ErroCodigo."""
    from erp.services import auditoria
    u = db.session.execute(db.select(Usuario).filter_by(id=a.usuario_id), execution_options={"todas_empresas": True}
                           ).scalar_one()
    agora = agora_utc()
    if u.pin_bloqueado_ate and u.pin_bloqueado_ate > agora:
        auditoria.evento("falhou", u, f"Tentativa com o código bloqueado no aparelho {a.nome}")
        raise ErroCodigo("Muitos códigos errados. Espere 15 minutos ou entre com e-mail e senha.")
    if not u.confere_pin(pin):
        u.pin_erros = (u.pin_erros or 0) + 1
        if u.pin_erros >= MAX_ERROS:
            u.pin_bloqueado_ate, u.pin_erros = agora + BLOQUEIO, 0
        db.session.commit()
        auditoria.evento("falhou", u, f"Código errado no aparelho {a.nome}")
        raise ErroCodigo("Código errado." if not u.pin_bloqueado_ate or u.pin_bloqueado_ate <= agora else
                         "Muitos códigos errados. Espere 15 minutos ou entre com e-mail e senha.")
    u.pin_erros, u.pin_bloqueado_ate = 0, None
    a.ultimo_uso = agora
    db.session.commit()
    return u


def esquecer(u, aid=None):
    q = AparelhoConfiavel.query.filter_by(usuario_id=u.id, ativo=True)
    if aid:
        q = q.filter_by(id=aid)
    n = 0
    for a in q.all():
        a.ativo = False
        n += 1
    return n
