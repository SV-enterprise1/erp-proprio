"""Régua de cobrança: lembretes ao cliente antes e depois do vencimento das parcelas a receber (padrão: 3 dias
antes, no dia, 3 e 10 dias depois), com o PIX da empresa e o link do Asaas.

Quem tem e-mail recebe sozinho (rotina de hora em hora, a partir das 8h, se o SMTP estiver configurado). Quem não tem
aparece na tela da régua com o botão do WhatsApp já com a mensagem pronta. Cada lembrete sai uma vez só."""
import re
from datetime import timedelta

from erp.models import Cliente, CobrancaLembrete, Empresa, Lancamento, OrdemServico, agora_utc, db
from erp.util import brl, hoje

HORA = 8
PADRAO = "-3,0,3,10"


class ErroRegua(Exception):
    pass


def dias(e):
    """Os dias da régua, em ordem (negativo = antes do vencimento)."""
    saida = set()
    for x in re.split(r"[,;\s]+", (e.regua_dias or PADRAO).strip()):
        if re.fullmatch(r"[+-]?\d{1,3}", x or ""):
            saida.add(int(x))
    return sorted(saida)


def normalizar_dias(texto):
    partes = [x for x in re.split(r"[,;\s]+", (texto or "").strip()) if x]
    if not partes or any(not re.fullmatch(r"[+-]?\d{1,3}", x) for x in partes):
        raise ErroRegua("Dias da régua: números separados por vírgula, negativos antes do vencimento (ex.: -3,0,3,10).")
    return ",".join(str(x) for x in sorted({int(x) for x in partes}))[:40]


def quando(n):
    if n < 0:
        return f"{-n} dia(s) antes do vencimento"
    return "no dia do vencimento" if n == 0 else f"{n} dia(s) depois do vencimento"


def pendentes(e, d=None):
    """Lembretes de hoje ainda não enviados: [{"l", "dias", "cliente", "email"}]."""
    d = d or hoje()
    regua = dias(e)
    if not regua:
        return []
    datas = [d - timedelta(days=n) for n in regua]  # vencimento que cai em cada dia da régua hoje
    feitos = {(x.lancamento_id, x.dias) for x in CobrancaLembrete.query.all()}
    saida = []
    q = (Lancamento.query.join(Cliente, Cliente.id == Lancamento.cliente_id)
         .filter(Lancamento.tipo == "receber", Lancamento.pago_em.is_(None), Lancamento.vencimento.in_(datas),
                 Cliente.regua_pausada.is_(False))
         .order_by(Lancamento.vencimento, Lancamento.id))
    for l in q.all():
        n = (d - l.vencimento).days
        if (l.id, n) in feitos:
            continue
        saida.append({"l": l, "dias": n, "cliente": l.cliente, "email": (l.cliente.email or "").strip()})
    return saida


def mensagem(e, l, n, url_base=""):
    """(assunto, texto) do lembrete."""
    from erp.services import pix
    o = db.session.get(OrdemServico, l.os_id) if l.os_id else None
    ref = f" da OS {o.numero}" if o else (f" ({l.descricao})" if l.descricao else "")
    if n < 0:
        abertura = f"passando para lembrar que a parcela de {brl(l.valor)}{ref} vence em {l.vencimento:%d/%m/%Y}."
        assunto = f"Lembrete: vencimento em {l.vencimento:%d/%m}"
    elif n == 0:
        abertura = f"a parcela de {brl(l.valor)}{ref} vence hoje ({l.vencimento:%d/%m/%Y})."
        assunto = "Vencimento hoje"
    else:
        abertura = (f"não identificamos o pagamento da parcela de {brl(l.valor)}{ref}, vencida em "
                    f"{l.vencimento:%d/%m/%Y}. Se já pagou, desconsidere esta mensagem.")
        assunto = f"Parcela vencida em {l.vencimento:%d/%m}"
    nome = (l.cliente.nome if l.cliente else "").split(" ")[0]
    linhas = [f"Olá{', ' + nome if nome else ''}! Aqui é da {e.nome}: {abertura}", ""]
    if l.cobranca_url and l.cobranca_status not in ("DELETED", "REFUNDED"):
        linhas.append(f"Pagar por boleto ou PIX: {l.cobranca_url}")
    if pix.da_empresa(e):
        try:
            linhas += ["PIX copia e cola:", pix.cobranca(e, l, o.numero if o else None)["copia_cola"]]
        except pix.ErroPix:
            pass
    if o and o.acomp_token and url_base:
        linhas.append(f"Acompanhe a obra e os pagamentos: {url_base}/acompanhar/{o.acomp_token}")
    linhas += ["", "Qualquer dúvida, é só responder. Obrigado!"]
    return f"{assunto} · {e.nome}", "\n".join(linhas)


def whatsapp(e, l, n, url_base=""):
    from urllib.parse import quote

    from erp.services import pedido_preco
    _, texto = mensagem(e, l, n, url_base)
    tel = pedido_preco.numero_whatsapp(l.cliente.telefone if l.cliente else "")
    return f"https://wa.me/{tel}?text={quote(texto)}" if tel else f"https://wa.me/?text={quote(texto)}"


def registrar(l, n, canal, para="", autor=""):
    if CobrancaLembrete.query.filter_by(lancamento_id=l.id, dias=n).first():
        return None
    x = CobrancaLembrete(lancamento_id=l.id, dias=n, canal=canal, para=(para or "")[:160], autor=(autor or "")[:120])
    db.session.add(x)
    db.session.flush()
    return x


def rotina(agora_brasilia=None, url_base=""):
    """Manda por e-mail os lembretes de hoje (empresa atual). Devolve as linhas do que fez."""
    from erp.services import correio
    from erp.tenant import empresa_atual_id
    e = db.session.get(Empresa, empresa_atual_id())
    agora_brasilia = agora_brasilia or (agora_utc() - timedelta(hours=3))
    if not (e and e.regua_ligada) or agora_brasilia.hour < HORA or not correio.ligado():
        return []
    enviados, falhas = 0, 0
    for p in pendentes(e, agora_brasilia.date()):
        if not p["email"]:
            continue  # fica na tela para mandar pelo WhatsApp
        assunto, texto = mensagem(e, p["l"], p["dias"], url_base)
        try:
            correio.enviar(p["email"], assunto, texto)
        except correio.ErroCorreio:
            falhas += 1
            continue
        registrar(p["l"], p["dias"], "email", p["email"], "rotina")
        enviados += 1
    if not (enviados or falhas):
        return []
    return [f"régua de cobrança: {enviados} e-mail(s)" + (f", {falhas} falha(s)" if falhas else "")]
