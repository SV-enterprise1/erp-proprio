"""E-mail pelo SMTP configurado (SMTP_HOST, SMTP_PORTA, SMTP_USUARIO, SMTP_SENHA, SMTP_REMETENTE)."""
import smtplib
from email.message import EmailMessage

from flask import current_app


class ErroCorreio(Exception):
    pass


def ligado():
    return bool(current_app.config.get("SMTP_HOST"))


def enviar(para, assunto, texto, anexos=()):
    """anexos = [(nome, tipo mime, bytes)]."""
    cfg = current_app.config
    if not ligado():
        raise ErroCorreio("E-mail não configurado (SMTP_HOST).")
    msg = EmailMessage()
    msg["Subject"], msg["To"] = assunto, para
    msg["From"] = cfg.get("SMTP_REMETENTE") or cfg.get("SMTP_USUARIO")
    msg.set_content(texto)
    for nome, mime, conteudo in anexos:
        principal, _, sub = (mime or "application/octet-stream").partition("/")
        msg.add_attachment(conteudo, maintype=principal, subtype=sub or "octet-stream", filename=nome)
    try:
        with smtplib.SMTP(cfg["SMTP_HOST"], int(cfg.get("SMTP_PORTA") or 587), timeout=20) as s:
            s.starttls()
            if cfg.get("SMTP_USUARIO"):
                s.login(cfg["SMTP_USUARIO"], cfg.get("SMTP_SENHA") or "")
            s.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        raise ErroCorreio(type(e).__name__)
