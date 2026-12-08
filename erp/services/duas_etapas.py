"""Verificação em duas etapas (TOTP, RFC 6238): depois da senha, o código de 6 números do aplicativo autenticador
(Google Authenticator, Microsoft Authenticator, Authy...). O segredo fica cifrado com a SECRET_KEY; o mesmo código não
vale duas vezes. Perdeu o celular: outro usuário com acesso a Configurações desliga em Usuários (ou, se for o único
dono, o comando `flask desligar-duas-etapas EMAIL` no servidor)."""
import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from urllib.parse import quote

PASSO = 30
DIGITOS = 6
JANELA = 1  # aceita o código de 30 s antes e depois (relógio do celular um pouco fora)


class ErroDuasEtapas(Exception):
    pass


def novo_segredo():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _codigo(segredo, passo):
    chave = base64.b32decode(segredo + "=" * (-len(segredo) % 8))
    h = hmac.new(chave, struct.pack(">Q", passo), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITOS).zfill(DIGITOS)


def _passo_valido(segredo, codigo, ultimo=0, agora=None):
    """O passo de tempo do código, se valer (e for mais novo que o último usado); senão None."""
    codigo = "".join(c for c in (codigo or "") if c.isdigit())
    if len(codigo) != DIGITOS:
        return None
    p = int((agora or time.time()) // PASSO)
    for d in range(-JANELA, JANELA + 1):
        if p + d > ultimo and hmac.compare_digest(_codigo(segredo, p + d), codigo):
            return p + d
    return None


def uri(u, segredo, emissor="ERP"):
    return (f"otpauth://totp/{quote(emissor)}:{quote(u.email)}?secret={segredo}&issuer={quote(emissor)}"
            f"&digits={DIGITOS}&period={PASSO}")


def qr_png_dataurl(texto):
    import qrcode
    img = qrcode.make(texto, box_size=6, border=2)
    b = io.BytesIO()
    img.save(b, format="PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


def ativar(u, segredo, codigo):
    from erp.services.fiscal import cifrar
    passo = _passo_valido(segredo, codigo)
    if passo is None:
        raise ErroDuasEtapas("Código não confere. Confira a hora do celular e digite o código que está aparecendo.")
    u.totp_segredo, u.totp_ativo, u.totp_ultimo = cifrar(segredo), True, passo


def conferir(u, codigo):
    """True se o código vale (e marca como usado)."""
    from erp.services.fiscal import decifrar
    if not u.totp_ativo:
        return True
    segredo = decifrar(u.totp_segredo)
    if not segredo:
        return False
    passo = _passo_valido(segredo, codigo, u.totp_ultimo or 0)
    if passo is None:
        return False
    u.totp_ultimo = passo
    return True


def desligar(u):
    u.totp_segredo, u.totp_ativo, u.totp_ultimo = "", False, 0
