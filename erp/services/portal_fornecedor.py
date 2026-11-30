"""Portal do fornecedor no pedido de compra: pelo link (sem login), o fornecedor vê o pedido, confirma o prazo de
entrega, manda o XML da nota fiscal (cai em Notas de fornecedores para dar entrada) e os certificados da usina de
cada material (entram na rastreabilidade). Pedido que passa do prazo vira aviso para compras e aparece na OS."""
import re
import secrets
from datetime import timedelta
from urllib.parse import quote

from flask import url_for

from erp.models import Compra, Empresa, agora_utc, db
from erp.tenant import definir_empresa
from erp.util import hoje


class ErroPortalFornecedor(Exception):
    pass


def garantir_token(c):
    if not c.token:
        c.token = secrets.token_urlsafe(32)
    return c.token


def link(c):
    return url_for("fornecedor.pedido", token=garantir_token(c), _external=True)


def whatsapp(c, url):
    from erp.services.pedido_preco import numero_whatsapp
    e = db.session.get(Empresa, c.empresa_id)
    texto = (f"Olá! Segue o pedido de compra #{c.numero} da {e.nome}"
             + (f" (entrega até {c.previsao:%d/%m})" if c.previsao else "") + ".\n\n"
             f"Por este link você confirma o prazo de entrega e manda o XML da nota e os certificados de qualidade "
             f"do material:\n{url}\n\nObrigado!")
    n = numero_whatsapp(c.fornecedor.telefone)
    return f"https://wa.me/{n}?text={quote(texto)}" if n else f"https://wa.me/?text={quote(texto)}"


def achar(token):
    if not token or len(token) < 20:
        return None
    c = db.session.execute(db.select(Compra).filter_by(token=token),
                           execution_options={"todas_empresas": True}).scalar_one_or_none()
    if c is not None:
        definir_empresa(c.empresa_id)
    return c


def prazo(c):
    return c.prazo_confirmado or c.previsao


def atrasado(c, d=None):
    p = prazo(c)
    return c.status == "enviada" and p is not None and p < (d or hoje())


def atrasados(d=None):
    d = d or hoje()
    return [c for c in Compra.query.filter_by(status="enviada").order_by(Compra.numero).all() if atrasado(c, d)]


def _registrar(c, texto):
    if c.os:
        from erp.services import almox
        almox.registrar(c.os, "compra", texto, c.fornecedor.nome)


def _avisar(c, titulo, texto):
    from erp.services import avisos
    avisos.avisar("fornecedor_pedido", titulo, texto, f"/compras/{c.id}", f"pedido-{c.id}")


def confirmar(c, data, obs=""):
    if c.status != "enviada":
        raise ErroPortalFornecedor("Este pedido não está mais em aberto.")
    if data is None:
        raise ErroPortalFornecedor("Informe a data de entrega.")
    if data < hoje() - timedelta(days=1):
        raise ErroPortalFornecedor("A data de entrega não pode ser no passado.")
    mudou = c.prazo_confirmado != data
    c.prazo_confirmado, c.confirmado_em = data, agora_utc()
    c.fornecedor_obs = " ".join((obs or "").split())[:500]
    if mudou:
        atraso = c.previsao and data > c.previsao
        texto = f"{c.fornecedor.nome} confirmou a entrega do pedido #{c.numero} para {data:%d/%m}" + (
            f" (pedido era para {c.previsao:%d/%m})" if atraso else "")
        _registrar(c, texto)
        _avisar(c, f"Pedido #{c.numero}: entrega {data:%d/%m}" + (" (depois do pedido)" if atraso else ""), texto)


def enviar_nota(c, nome, conteudo):
    from erp.services import entrada
    if not (nome or "").lower().endswith(".xml") or not conteudo:
        raise ErroPortalFornecedor("Envie o arquivo XML da nota fiscal (o PDF da DANFE não serve para dar entrada).")
    if len(conteudo) > 2 * 1024 * 1024:
        raise ErroPortalFornecedor("XML grande demais.")
    try:
        dados = entrada.ler_xml(conteudo.decode("utf-8", "replace"))
    except entrada.ErroEntrada as e:
        raise ErroPortalFornecedor(str(e))
    doc = re.sub(r"\D", "", c.fornecedor.documento or "")
    if doc and dados["emitente"]["cnpj"] and dados["emitente"]["cnpj"] != doc:
        raise ErroPortalFornecedor("Esta nota foi emitida por outro CNPJ; envie a nota deste pedido.")
    try:
        n, _ = entrada.registrar(conteudo, "fornecedor", autor=c.fornecedor.nome)
    except entrada.ErroEntrada as e:
        raise ErroPortalFornecedor(str(e))
    if n.compra_id is None and n.status == "pendente":
        n.compra_id = c.id  # a conferência já abre com este pedido
    c.nota, c.chave_nfe = str(n.numero or "")[:60], n.chave
    texto = f"{c.fornecedor.nome} mandou a nota {n.numero} do pedido #{c.numero}"
    _registrar(c, texto)
    _avisar(c, f"Nota do pedido #{c.numero} chegou", texto + ": confira em Notas de fornecedores.")
    return n


def enviar_certificado(c, item_id, corrida, norma, usina, arquivo):
    from erp.services import rastreio
    item = next((i for i in c.itens if i.id == item_id), None)
    if item is None:
        raise ErroPortalFornecedor("Escolha o material do certificado.")
    if not (arquivo and arquivo[1]):
        raise ErroPortalFornecedor("Anexe o certificado (PDF ou foto).")
    try:
        cert = rastreio.cadastrar(item.produto, corrida, norma, usina, c.nota, c.fornecedor_id, hoje(), "", arquivo,
                                  c.fornecedor.nome)
    except rastreio.ErroRastreio as e:
        raise ErroPortalFornecedor(str(e))
    cert.compra_id = c.id
    texto = f"{c.fornecedor.nome} mandou o certificado da corrida {cert.corrida} ({item.produto.nome})"
    _registrar(c, texto)
    _avisar(c, f"Certificado do pedido #{c.numero}", texto)
    return cert


def certificados(c):
    from erp.models import CertificadoMaterial
    return CertificadoMaterial.query.filter_by(compra_id=c.id).order_by(CertificadoMaterial.id).all()


def nota(c):
    from erp.models import NotaEntrada
    return NotaEntrada.query.filter_by(chave=c.chave_nfe).first() if c.chave_nfe else None
