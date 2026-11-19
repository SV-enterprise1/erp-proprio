"""Banco conectado pela Pluggy (Open Finance): o extrato do Itaú, C6 ou outro banco entra sozinho no sistema e
passa pela mesma conciliação automática do OFX.

Fluxo: a empresa cria uma conta em dashboard.pluggy.ai e cola aqui o Client ID e o Client Secret. Na tela de
conciliação, "Conectar banco" abre o widget da Pluggy (Pluggy Connect), onde a pessoa escolhe o banco e autoriza no
próprio app do banco. A Pluggy devolve um "item"; cada conta corrente dele vira uma ContaBancaria ligada, e as
transações (GET /v2/transactions) viram linhas do extrato. A Pluggy atualiza os dados com o banco sozinha; o
sistema busca o que for novo a cada sincronização (botão ou comando agendado).

Referência: docs.pluggy.ai (POST /auth, POST /connect_token, GET /items/{id}, PATCH /items/{id}, GET /accounts,
GET /v2/transactions)."""
import time
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

import requests

from erp.models import ContaBancaria, PluggyConfig, agora_utc, db
from erp.services import banco
from erp.util import CENTAVO, hoje

API = "https://api.pluggy.ai"
WIDGET = "https://cdn.pluggy.ai/pluggy-connect/v2.8.2/pluggy-connect.js"
DIAS_INICIAIS = 90  # na primeira vez, busca 90 dias de extrato
SOBREPOSICAO = 5  # nas seguintes, volta 5 dias (lançamentos que o banco registra com atraso)
_chaves = {}  # client_id -> (apiKey, vale_até): a chave da Pluggy vale 2 horas


class ErroPluggy(Exception):
    pass


def config():
    c = PluggyConfig.query.first()
    if not c:
        c = PluggyConfig()
        db.session.add(c)
        db.session.flush()
    return c


def salvar_chaves(c, client_id, client_secret, sandbox=False):
    from erp.services.fiscal import cifrar
    client_id = (client_id or "").strip()
    if not client_id:
        raise ErroPluggy("Informe o Client ID da Pluggy.")
    if client_secret:
        c.client_secret = cifrar(client_secret.strip())
    elif not c.client_secret or client_id != c.client_id:
        raise ErroPluggy("Informe o Client Secret da Pluggy.")
    c.client_id, c.sandbox = client_id[:64], bool(sandbox)
    _chaves.pop(c.client_id, None)


class Pluggy:
    """Cliente da API da Pluggy. `sessao` pode ser trocada nos testes."""
    sessao = requests

    def __init__(self, client_id, client_secret):
        if not client_id or not client_secret:
            raise ErroPluggy("Configure o Client ID e o Client Secret da Pluggy.")
        self.client_id, self.client_secret = client_id, client_secret

    def _resposta(self, r):
        if r.status_code in (401, 403):
            raise ErroPluggy("A Pluggy recusou as chaves (Client ID / Client Secret): confira no dashboard.pluggy.ai.")
        if r.status_code == 404:
            raise ErroPluggy("A Pluggy não encontrou essa conexão (pode ter sido removida): conecte o banco de novo.")
        if r.status_code == 429:
            raise ErroPluggy("Muitas consultas à Pluggy agora: tente de novo em alguns minutos.")
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = ""
            raise ErroPluggy(f"A Pluggy respondeu com erro {r.status_code}{': ' + msg if msg else ''}.")
        return r.json()

    def _chave(self, nova=False):
        guardada = _chaves.get(self.client_id)
        if guardada and not nova and guardada[1] > time.time():
            return guardada[0]
        try:
            r = self.sessao.post(f"{API}/auth", json={"clientId": self.client_id, "clientSecret": self.client_secret},
                                 timeout=30)
        except requests.RequestException:
            raise ErroPluggy("Sem conexão com a Pluggy.")
        chave = self._resposta(r)["apiKey"]
        _chaves[self.client_id] = (chave, time.time() + 110 * 60)  # renova antes das 2 horas
        return chave

    def _pedir(self, metodo, caminho, **kw):
        for tentativa in (1, 2):
            try:
                r = self.sessao.request(metodo, f"{API}{caminho}", headers={"X-API-KEY": self._chave(tentativa == 2)},
                                        timeout=60, **kw)
            except requests.RequestException:
                raise ErroPluggy("Sem conexão com a Pluggy.")
            if r.status_code == 401 and tentativa == 1:
                continue  # chave vencida: pede outra e tenta de novo
            return self._resposta(r)

    def testar(self):
        self._chave(nova=True)

    def connect_token(self, item_id=None, cliente=""):
        corpo = {"options": {"clientUserId": cliente[:100]}} if cliente else {}
        if item_id:
            corpo["itemId"] = item_id
        return self._pedir("POST", "/connect_token", json=corpo)["accessToken"]

    def item(self, item_id):
        return self._pedir("GET", f"/items/{item_id}")

    def atualizar_item(self, item_id):
        return self._pedir("PATCH", f"/items/{item_id}", json={})

    def contas(self, item_id):
        r = self._pedir("GET", "/accounts", params={"itemId": item_id, "type": "BANK"})
        return r.get("results", [])

    def transacoes(self, conta_id, de, ate):
        lista, params = [], {"accountId": conta_id, "dateFrom": de.isoformat(), "dateTo": ate.isoformat()}
        for _ in range(100):  # limite de páginas, por segurança
            r = self._pedir("GET", "/v2/transactions", params=params)
            lista += r.get("results", [])
            proximo = r.get("next")
            if not proximo:
                break
            params = {"accountId": conta_id, "after": _cursor(proximo)}
        return lista


def _cursor(proximo):
    """O campo "next" vem como "?accountId=...&after=..." (ou só o cursor)."""
    from urllib.parse import parse_qs
    if "after=" in proximo:
        return parse_qs(proximo.lstrip("?")).get("after", [""])[0]
    return proximo


def cliente(c=None):
    from erp.services.fiscal import decifrar
    c = c or config()
    return Pluggy(c.client_id, decifrar(c.client_secret) if c.client_secret else "")


def _decimal(v):
    try:
        return Decimal(str(v)).quantize(CENTAVO)
    except (InvalidOperation, ValueError, TypeError):
        return None


def linha_do_extrato(t):
    """Transação da Pluggy -> linha do extrato. Conta corrente: valor negativo = saiu (tipo DEBIT)."""
    valor = _decimal(t.get("amount"))
    if valor is None or not t.get("id") or not t.get("date"):
        return None
    if t.get("type") == "DEBIT" and valor > 0:
        valor = -valor
    elif t.get("type") == "CREDIT" and valor < 0:
        valor = -valor
    pag = t.get("paymentData") or {}
    outro = (pag.get("payer") if valor > 0 else pag.get("receiver")) or {}
    doc = (outro.get("documentNumber") or {}).get("value", "")
    partes = [t.get("description") or t.get("descriptionRaw") or "", outro.get("name") or "", doc]
    descricao = " · ".join(dict.fromkeys(p.strip() for p in partes if p and p.strip()))
    return {"fitid": f"pluggy:{t['id']}"[:80], "data": date.fromisoformat(t["date"][:10]), "valor": valor,
            "descricao": descricao[:300], "documento": (pag.get("referenceNumber") or "")[:60]}


def vincular_item(item_id, autor=""):
    """Depois do widget: cada conta corrente do banco conectado vira (ou atualiza) uma conta bancária no sistema."""
    p = cliente()
    item = p.item(item_id)
    banco_nome = ((item.get("connector") or {}).get("name") or "Banco")[:40]
    contas = [a for a in p.contas(item_id) if a.get("type", "BANK") == "BANK"]
    if not contas:
        raise ErroPluggy("A conexão não trouxe nenhuma conta corrente (talvez ainda esteja sincronizando: tente "
                         "\"Atualizar\" em alguns minutos).")
    ligadas = []
    for a in contas:
        conta = ContaBancaria.query.filter_by(pluggy_conta_id=a["id"]).first()
        if not conta:
            nome = f"{banco_nome} {a.get('number') or ''}".strip()
            conta = ContaBancaria(nome=nome[:80], banco=banco_nome, conta=(a.get("number") or "")[:20])
            db.session.add(conta)
        conta.pluggy_item_id, conta.pluggy_conta_id = item_id, a["id"]
        conta.pluggy_status, conta.ativa = item.get("status", ""), True
        ligadas.append(conta)
    db.session.flush()
    resumo = {"contas": len(ligadas), "novas": 0, "automaticas": 0}
    for conta in ligadas:
        r = sincronizar_conta(conta, p, contas)
        resumo["novas"] += r["novas"]
        resumo["automaticas"] += r["automaticas"]
    return resumo


def sincronizar_conta(conta, p=None, contas=None, autor=""):
    """Busca o extrato novo da conta conectada e concilia."""
    p = p or cliente()
    if not conta.pluggy_conta_id:
        raise ErroPluggy("Esta conta não está conectada pela Pluggy.")
    item = p.item(conta.pluggy_item_id)
    conta.pluggy_status = item.get("status", "")
    desde = (conta.ultima_sync.date() - timedelta(days=SOBREPOSICAO) if conta.ultima_sync
             else hoje() - timedelta(days=DIAS_INICIAIS))
    linhas = [l for l in (linha_do_extrato(t) for t in p.transacoes(conta.pluggy_conta_id, desde, hoje()))
              if l and l["data"] <= hoje()]
    contas = contas if contas is not None else p.contas(conta.pluggy_item_id)
    dados = next((a for a in contas if a.get("id") == conta.pluggy_conta_id), {})
    saldo = _decimal(dados.get("balance")) if dados.get("balance") is not None else None
    r = banco.gravar_linhas(conta, linhas, saldo, hoje(), autor)
    conta.ultima_sync = agora_utc()
    return r


def atualizar_no_banco(conta):
    """Pede à Pluggy para buscar no banco agora (os dados chegam em alguns minutos)."""
    item = cliente().atualizar_item(conta.pluggy_item_id)
    conta.pluggy_status = item.get("status", "")
    return conta.pluggy_status


def sincronizar_tudo(autor=""):
    """Todas as contas conectadas da empresa ativa. Devolve (resumo, erros)."""
    resumo, erros = {"contas": 0, "novas": 0, "automaticas": 0}, []
    contas = ContaBancaria.query.filter(ContaBancaria.pluggy_conta_id != "", ContaBancaria.ativa.is_(True)).all()
    if not contas:
        return resumo, erros
    p = cliente()
    for conta in contas:
        try:
            r = sincronizar_conta(conta, p, autor=autor)
        except ErroPluggy as e:
            erros.append(f"{conta.nome}: {e}")
            continue
        resumo["contas"] += 1
        resumo["novas"] += r["novas"]
        resumo["automaticas"] += r["automaticas"]
    return resumo, erros


STATUS = {"UPDATED": "em dia", "UPDATING": "atualizando", "OUTDATED": "com erro (tentará de novo)",
          "LOGIN_ERROR": "autorização expirou: reconecte", "WAITING_USER_INPUT": "esperando o código do banco"}
