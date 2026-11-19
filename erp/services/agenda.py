"""Avisos de vencimento na Agenda do Google.

Cada conta a pagar/receber em aberto vira um evento de dia inteiro, no dia do vencimento, numa agenda da empresa
compartilhada com o celular da empresa e do financeiro, com aviso N dias antes e na véspera (às 9h). Paga,
excluída ou com valor/data mudados, o evento é apagado ou atualizado na próxima sincronização.

A ligação usa uma conta de serviço do Google Cloud (arquivo JSON): a agenda é compartilhada com o e-mail dessa
conta, com permissão para fazer alterações nos eventos. Nenhuma senha do Google fica no sistema."""
import hashlib
import json
from datetime import timedelta
from decimal import Decimal

from erp.models import AgendaConfig, AgendaEvento, Lancamento, agora_utc, db
from erp.util import brl, hoje

JANELA_PASSADO, JANELA_FUTURO = 60, 90  # dias: vencidos ainda abertos e os próximos
LIMITE_POR_VEZ = 300  # chamadas ao Google por sincronização (o resto vai na próxima)
ESCOPO = ["https://www.googleapis.com/auth/calendar.events"]


class ErroAgenda(Exception):
    pass


def config():
    c = AgendaConfig.query.first()
    if not c:
        c = AgendaConfig()
        db.session.add(c)
        db.session.flush()
    return c


def salvar_credencial(c, conteudo):
    """Guarda o JSON da conta de serviço (cifrado). Levanta ErroAgenda se o arquivo não for o certo."""
    from erp.services.fiscal import cifrar
    try:
        dados = json.loads(conteudo.decode("utf-8") if isinstance(conteudo, bytes) else conteudo)
    except (ValueError, UnicodeDecodeError):
        raise ErroAgenda("O arquivo não é um JSON. Baixe a chave da conta de serviço no Google Cloud (formato JSON).")
    if dados.get("type") != "service_account" or not dados.get("client_email") or not dados.get("private_key"):
        raise ErroAgenda("Esse JSON não é a chave de uma conta de serviço (precisa de type, client_email e private_key).")
    c.credencial = cifrar(json.dumps(dados))
    c.conta_servico = dados["client_email"][:200]


class GoogleAgenda:
    """Acesso à Agenda do Google pela API oficial (google-api-python-client)."""

    def __init__(self, credencial, calendario_id):
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        cred = service_account.Credentials.from_service_account_info(credencial, scopes=ESCOPO)
        self.api = build("calendar", "v3", credentials=cred, cache_discovery=False).events()
        self.cal = calendario_id

    def _executar(self, pedido, ignorar=()):
        from googleapiclient.errors import HttpError
        try:
            return pedido.execute(num_retries=2)
        except HttpError as e:
            status = getattr(e.resp, "status", 0)
            if status in ignorar:
                return None
            if status in (403, 404):
                raise ErroAgenda("A conta de serviço não tem acesso a essa agenda: compartilhe a agenda com o e-mail "
                                 "dela, com a permissão \"Fazer alterações nos eventos\", e confira o ID da agenda.")
            if status == 401:
                raise ErroAgenda("O Google recusou a chave da conta de serviço: envie o JSON de novo.")
            raise ErroAgenda(f"O Google respondeu com erro {status}. Tente de novo mais tarde.")
        except OSError:
            raise ErroAgenda("Sem conexão com o Google.")

    def testar(self):
        self._executar(self.api.list(calendarId=self.cal, maxResults=1))

    def criar(self, corpo):
        return self._executar(self.api.insert(calendarId=self.cal, body=corpo))["id"]

    def atualizar(self, evento_id, corpo):
        r = self._executar(self.api.update(calendarId=self.cal, eventId=evento_id, body=corpo), ignorar=(404, 410))
        return r["id"] if r else self.criar(corpo)  # apagado à mão na agenda: cria de novo

    def apagar(self, evento_id):
        self._executar(self.api.delete(calendarId=self.cal, eventId=evento_id), ignorar=(404, 410))


def conectar(c):
    """O cliente da agenda (trocado nos testes)."""
    from erp.services.fiscal import decifrar
    if not c.credencial or not c.calendario_id:
        raise ErroAgenda("Envie a chave da conta de serviço e informe o ID da agenda.")
    return GoogleAgenda(json.loads(decifrar(c.credencial)), c.calendario_id)


def avisos(dias):
    """Minutos antes do início do dia do vencimento: N dias antes e na véspera, às 9h."""
    minutos = sorted({max(1, d) * 1440 - 9 * 60 for d in (dias, 1)}, reverse=True)
    return [{"method": "popup", "minutes": m} for m in minutos if 0 < m <= 40320]


def corpo_evento(l, c):
    pessoa = l.fornecedor or l.cliente
    acao = "PAGAR" if l.tipo == "pagar" else "RECEBER"
    titulo = f"{acao} {brl(l.valor)} · {pessoa.nome if pessoa else l.descricao}"
    linhas = [l.descricao + (f" (parcela {l.parcela})" if l.parcela else ""),
              f"Valor: {brl(l.valor)} · vencimento {l.vencimento:%d/%m/%Y}"]
    if l.documento:
        linhas.append(f"Documento/NF: {l.documento}" + (f" · emitida em {l.data_emissao:%d/%m/%Y}" if l.data_emissao
                                                          else ""))
    if l.categoria:
        linhas.append(f"Categoria: {l.categoria}")
    linhas.append("Criado pelo ERP: ao baixar a conta no sistema, este evento some.")
    return {"summary": titulo[:250], "description": "\n".join(linhas),
            "start": {"date": l.vencimento.isoformat()}, "end": {"date": (l.vencimento + timedelta(days=1)).isoformat()},
            "colorId": "11" if l.tipo == "pagar" else "10", "transparency": "transparent",
            "reminders": {"useDefault": False, "overrides": avisos(c.dias_antes)},
            "extendedProperties": {"private": {"erp_lancamento": str(l.id)}}}


def _assinatura(corpo):
    return hashlib.sha256(json.dumps(corpo, sort_keys=True).encode()).hexdigest()


def alvos(c):
    tipos = [t for t, sim in (("pagar", c.pagar), ("receber", c.receber)) if sim]
    d = hoje()
    return (Lancamento.query.filter(Lancamento.pago_em.is_(None), Lancamento.tipo.in_(tipos),
                                    Lancamento.vencimento >= d - timedelta(days=JANELA_PASSADO),
                                    Lancamento.vencimento <= d + timedelta(days=JANELA_FUTURO))
            .order_by(Lancamento.vencimento).all()) if tipos else []


def sincronizar(c=None):
    """Cria, atualiza e apaga os eventos. Devolve {"criados", "atualizados", "apagados"}. Levanta ErroAgenda."""
    c = c or config()
    api = conectar(c)
    feitos = {"criados": 0, "atualizados": 0, "apagados": 0}
    chamadas = 0
    existentes = {e.lancamento_id: e for e in AgendaEvento.query.all()}
    querem = {}
    for l in alvos(c):
        querem[l.id] = l
    try:
        for lid, ev in list(existentes.items()):
            if lid not in querem and chamadas < LIMITE_POR_VEZ:
                api.apagar(ev.evento_id)
                db.session.delete(ev)
                feitos["apagados"] += 1
                chamadas += 1
        for lid, l in querem.items():
            if chamadas >= LIMITE_POR_VEZ:
                break
            corpo = corpo_evento(l, c)
            ass = _assinatura(corpo)
            ev = existentes.get(lid)
            if ev is None:
                db.session.add(AgendaEvento(lancamento_id=lid, evento_id=api.criar(corpo), assinatura=ass))
                feitos["criados"] += 1
                chamadas += 1
            elif ev.assinatura != ass:
                ev.evento_id, ev.assinatura = api.atualizar(ev.evento_id, corpo), ass
                feitos["atualizados"] += 1
                chamadas += 1
    except ErroAgenda as e:
        c.ultimo_erro = str(e)[:500]
        db.session.commit()  # guarda o que já foi feito, para não duplicar eventos
        raise
    c.ultima_sync, c.ultimo_erro = agora_utc(), ""
    return feitos


def desligar(c):
    """Apaga os eventos criados pelo sistema e desliga."""
    api = conectar(c)
    n = 0
    for ev in AgendaEvento.query.all():
        api.apagar(ev.evento_id)
        db.session.delete(ev)
        n += 1
    c.ligada = False
    return n


def resumo_proximos(c, dias=None):
    """O que vai aparecer na agenda (para mostrar na tela antes de ligar)."""
    lista = alvos(c)
    total = {t: sum((Decimal(l.valor) for l in lista if l.tipo == t), Decimal(0)) for t in ("pagar", "receber")}
    return lista[:30], total
