"""Boleto e PIX pelo Asaas (opcional): a parcela do contas a receber vira uma cobrança no Asaas, com uma página de
pagamento onde o cliente escolhe boleto ou PIX. Quando o cliente paga, a parcela é baixada sozinha (as rotinas de
hora em hora conferem as cobranças em aberto; o botão "Atualizar" confere na hora).

A chave da API fica cifrada com a SECRET_KEY. Ambiente "sandbox" serve para testar sem cobrar de verdade."""
import re

import requests

from erp.models import Cliente, agora_utc, db
from erp.services import fiscal

URL = {"producao": "https://api.asaas.com/v3", "sandbox": "https://api-sandbox.asaas.com/v3"}
PAGO = {"RECEIVED", "CONFIRMED", "RECEIVED_IN_CASH"}
SITUACOES = {"PENDING": "aguardando pagamento", "RECEIVED": "pago", "CONFIRMED": "pago (compensando)",
             "RECEIVED_IN_CASH": "pago em dinheiro", "OVERDUE": "vencida", "REFUNDED": "estornada",
             "DELETED": "cancelada", "REFUND_REQUESTED": "estorno pedido", "CHARGEBACK_REQUESTED": "contestada"}
FORMA = {"BOLETO": "boleto", "PIX": "pix", "CREDIT_CARD": "credito"}


class ErroAsaas(Exception):
    pass


def ligado(e):
    return bool(e and e.asaas_chave)


def salvar_chave(e, chave, ambiente):
    chave = (chave or "").strip()
    if chave:
        e.asaas_chave = fiscal.cifrar(chave)
    e.asaas_ambiente = ambiente if ambiente in URL else "producao"


def _pedir(e, metodo, caminho, **kw):
    chave = fiscal.decifrar(e.asaas_chave)
    if not chave:
        raise ErroAsaas("Cadastre a chave da API do Asaas em Configurações → Cobrança.")
    try:
        r = requests.request(metodo, URL.get(e.asaas_ambiente, URL["producao"]) + caminho, timeout=20,
                             headers={"access_token": chave, "User-Agent": "erp-proprio", "Content-Type": "application/json"},
                             **kw)
    except requests.RequestException:
        raise ErroAsaas("O Asaas não respondeu agora; tente de novo em instantes.")
    if r.status_code == 401:
        raise ErroAsaas("O Asaas recusou a chave da API: confira em Configurações → Cobrança.")
    try:
        dados = r.json()
    except ValueError:
        dados = {}
    if r.status_code >= 400:
        erros = "; ".join(x.get("description", "") for x in dados.get("errors", []) if isinstance(x, dict))
        raise ErroAsaas(f"O Asaas não aceitou: {erros or r.status_code}")
    return dados


def testar(e):
    """Confere a chave: devolve o nome da conta."""
    d = _pedir(e, "GET", "/myAccount")
    return d.get("name") or d.get("companyName") or "conta ok"


def _cliente(e, c):
    if c.asaas_id:
        return c.asaas_id
    doc = re.sub(r"\D", "", c.documento or "")
    if len(doc) not in (11, 14):
        raise ErroAsaas(f"Cadastre o CPF ou CNPJ de {c.nome}: o Asaas exige para emitir boleto.")
    corpo = {"name": c.nome[:100], "cpfCnpj": doc, "externalReference": f"cliente:{c.id}"}
    if c.email:
        corpo["email"] = c.email
    tel = re.sub(r"\D", "", c.telefone or "")
    if len(tel) in (10, 11):
        corpo["mobilePhone"] = tel
    d = _pedir(e, "POST", "/customers", json=corpo)
    c.asaas_id = d["id"]
    return c.asaas_id


def emitir(e, l):
    """Cria a cobrança (boleto e PIX à escolha do cliente) da parcela a receber."""
    if l.tipo != "receber" or l.pago_em:
        raise ErroAsaas("Só parcela a receber em aberto vira cobrança.")
    if l.cobranca_id and l.cobranca_status not in ("DELETED", "REFUNDED"):
        raise ErroAsaas("Esta parcela já tem cobrança no Asaas.")
    c = db.session.get(Cliente, l.cliente_id) if l.cliente_id else None
    if c is None:
        raise ErroAsaas("A parcela não tem cliente.")
    from erp.util import hoje
    corpo = {"customer": _cliente(e, c), "billingType": "UNDEFINED", "value": float(l.valor),
             "dueDate": max(l.vencimento, hoje()).isoformat(), "description": (l.descricao or "")[:500],
             "externalReference": f"lancamento:{l.id}"}
    d = _pedir(e, "POST", "/payments", json=corpo)
    l.cobranca_id, l.cobranca_status = d["id"], d.get("status", "PENDING")
    l.cobranca_url, l.boleto_url = (d.get("invoiceUrl") or "")[:300], (d.get("bankSlipUrl") or "")[:300]
    return l


def atualizar(e, l):
    """Confere a cobrança no Asaas; paga, baixa a parcela. Devolve True se baixou agora."""
    if not l.cobranca_id:
        return False
    d = _pedir(e, "GET", f"/payments/{l.cobranca_id}")
    l.cobranca_status = d.get("status", l.cobranca_status)
    if d.get("bankSlipUrl"):
        l.boleto_url = d["bankSlipUrl"][:300]
    if l.cobranca_status in PAGO and not l.pago_em:
        from datetime import date
        quando = d.get("clientPaymentDate") or d.get("paymentDate") or d.get("confirmedDate")
        l.pago_em = date.fromisoformat(quando[:10]) if quando else agora_utc().date()
        l.valor_pago = d.get("value") or l.valor
        l.forma = FORMA.get(d.get("billingType"), "boleto")
        return True
    return False


def cancelar(e, l):
    if not l.cobranca_id:
        return
    if l.cobranca_status not in PAGO:
        _pedir(e, "DELETE", f"/payments/{l.cobranca_id}")
    l.cobranca_status = "DELETED"


def sincronizar(e):
    """Rotina: confere as cobranças em aberto. Devolve quantas foram baixadas."""
    from erp.models import Lancamento
    n = 0
    for l in Lancamento.query.filter(Lancamento.cobranca_id != "", Lancamento.cobranca_id.isnot(None),
                                     Lancamento.pago_em.is_(None),
                                     Lancamento.cobranca_status.notin_(("DELETED", "REFUNDED"))).limit(200).all():
        if atualizar(e, l):
            n += 1
    return n
