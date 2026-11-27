"""Envio de notificação Web Push (o padrão dos navegadores), sem serviço pago e sem biblioteca extra.

- Chave do servidor (VAPID, RFC 8292): derivada da SECRET_KEY (não precisa configurar nada; se a SECRET_KEY mudar, os
  aparelhos precisam ativar as notificações de novo). VAPID_PRIVATE_KEY (32 bytes em base64url) troca por outra.
- Conteúdo cifrado para o aparelho (RFC 8291, aes128gcm): só o aparelho lê o texto; o serviço de push do navegador
  (Google, Apple, Mozilla, Microsoft) só repassa.
- Só manda para os serviços de push conhecidos (o endereço vem do navegador e não pode ser um site qualquer)."""
import base64
import json
import os
import struct
import time
from urllib.parse import urlparse

import requests
from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import current_app

ORDEM_P256 = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
SERVICOS = ("fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com",
            "push.services.mozilla.com", "web.push.apple.com", "notify.windows.com")


class Expirada(Exception):
    """O aparelho cancelou ou a inscrição venceu (404/410): apagar."""


class FalhaEnvio(Exception):
    pass


def b64(dados):
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode()


def de_b64(texto):
    texto = (texto or "").strip()
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def _hmac(chave, dados):
    h = hmac.HMAC(chave, hashes.SHA256())
    h.update(dados)
    return h.finalize()


def chave_privada():
    texto = os.getenv("VAPID_PRIVATE_KEY") or current_app.config.get("VAPID_PRIVATE_KEY")
    if texto:
        numero = int.from_bytes(de_b64(texto), "big")
    else:
        segredo = (current_app.config.get("SECRET_KEY") or "").encode()
        bruto = HKDF(hashes.SHA256(), 32, salt=b"erp-vapid", info=b"vapid-p256").derive(segredo)
        numero = int.from_bytes(bruto, "big") % (ORDEM_P256 - 1) + 1
    return ec.derive_private_key(numero, ec.SECP256R1())


def _ponto(chave_publica):
    return chave_publica.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def chave_publica_b64():
    """A chave que o navegador usa ao se inscrever (applicationServerKey)."""
    return b64(_ponto(chave_privada().public_key()))


def endpoint_valido(endpoint):
    try:
        u = urlparse(endpoint or "")
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and len(endpoint) <= 600 and any(host == s or host.endswith("." + s) for s in SERVICOS)


def _vapid(endpoint, contato):
    u = urlparse(endpoint)
    cabeca = b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    corpo = b64(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": contato},
                           separators=(",", ":")).encode())
    privada = chave_privada()
    assinatura = privada.sign(f"{cabeca}.{corpo}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(assinatura)
    jwt = f"{cabeca}.{corpo}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={jwt}, k={b64(_ponto(privada.public_key()))}"


def cifrar(mensagem, p256dh, auth, salt=None, efemera=None):
    """Conteúdo aes128gcm (RFC 8291/8188) para o aparelho dono de `p256dh` e `auth`."""
    ua_publica_bytes = de_b64(p256dh)
    segredo_auth = de_b64(auth)
    ua_publica = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_publica_bytes)
    efemera = efemera or ec.generate_private_key(ec.SECP256R1())
    as_publica_bytes = _ponto(efemera.public_key())
    ecdh = efemera.exchange(ec.ECDH(), ua_publica)
    prk_chave = _hmac(segredo_auth, ecdh)
    ikm = _hmac(prk_chave, b"WebPush: info\x00" + ua_publica_bytes + as_publica_bytes + b"\x01")
    salt = salt or os.urandom(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    cifrado = AESGCM(cek).encrypt(nonce, mensagem + b"\x02", None)
    cabecalho = salt + struct.pack("!L", 4096) + bytes([len(as_publica_bytes)]) + as_publica_bytes
    return cabecalho + cifrado


def enviar(inscricao, dados, contato, ttl=24 * 3600, urgencia="normal"):
    """Manda `dados` (dict, vira JSON) para uma inscrição {endpoint, p256dh, auth}. Levanta Expirada ou FalhaEnvio."""
    endpoint = inscricao["endpoint"]
    if not endpoint_valido(endpoint):
        raise Expirada("endereço de push desconhecido")
    corpo = cifrar(json.dumps(dados, ensure_ascii=False).encode(), inscricao["p256dh"], inscricao["auth"])
    try:
        r = requests.post(endpoint, data=corpo, timeout=15, headers={
            "Authorization": _vapid(endpoint, contato), "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream", "TTL": str(ttl), "Urgency": urgencia})
    except requests.RequestException as e:
        raise FalhaEnvio(type(e).__name__)
    if r.status_code in (404, 410):
        raise Expirada(str(r.status_code))
    if r.status_code >= 300:
        raise FalhaEnvio(f"{r.status_code} {r.text[:120]}")
    return r.status_code
