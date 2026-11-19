"""Banco conectado pela Pluggy (Open Finance), com a API simulada no formato da documentação (docs.pluggy.ai)."""
import json
from decimal import Decimal
from urllib.parse import urlparse

from erp.models import ContaBancaria, Cliente, ExtratoLinha, Lancamento, db
from erp.services import pluggy
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_erp import Base


class Resposta:
    def __init__(self, status, dados):
        self.status_code, self._dados = status, dados

    def json(self):
        return self._dados


class PluggyFalsa:
    """Responde como a api.pluggy.ai: /auth, /connect_token, /items, /accounts e /v2/transactions (com cursor)."""
    chamadas = []
    chave_valida = "chave-1"
    transacoes = []

    @classmethod
    def post(cls, url, json=None, timeout=None):
        cls.chamadas.append(("POST", urlparse(url).path, json))
        if json.get("clientSecret") != "segredo":
            return Resposta(401, {"message": "CLIENT_KEYS_UNAUTHORIZED"})
        return Resposta(200, {"apiKey": cls.chave_valida})

    @classmethod
    def request(cls, metodo, url, headers=None, params=None, json=None, timeout=None):
        caminho = urlparse(url).path
        cls.chamadas.append((metodo, caminho, params or json))
        if headers.get("X-API-KEY") != cls.chave_valida:
            return Resposta(401, {"message": "expired"})
        if caminho == "/connect_token":
            return Resposta(200, {"accessToken": "token-widget"})
        if caminho.startswith("/items/"):
            return Resposta(200, {"id": caminho.split("/")[-1], "status": "UPDATED", "connector": {"name": "Itaú"}})
        if caminho == "/accounts":
            return Resposta(200, {"page": 1, "total": 2, "totalPages": 1, "results": [
                {"id": "acc-cc", "type": "BANK", "subtype": "CHECKING_ACCOUNT", "number": "12345-6", "name": "Conta",
                 "balance": 21480.55, "currencyCode": "BRL"},
                {"id": "acc-cartao", "type": "CREDIT", "subtype": "CREDIT_CARD", "number": "1234", "balance": 900}]})
        if caminho == "/v2/transactions":
            if params.get("after") == "c2":
                return Resposta(200, {"results": cls.transacoes[2:], "next": None})
            return Resposta(200, {"results": cls.transacoes[:2], "next": f"?accountId={params['accountId']}&after=c2"})
        return Resposta(404, {})


def tx(i, valor, tipo, desc, pagador=None, doc=None):
    t = {"id": f"tx{i}", "description": desc, "descriptionRaw": None, "amount": valor, "type": tipo,
         "date": f"{hoje().isoformat()}T00:00:00.000Z", "status": "POSTED", "currencyCode": "BRL", "paymentData": None}
    if pagador:
        t["paymentData"] = {"payer": {"name": pagador, "documentNumber": {"type": "CNPJ", "value": doc}},
                            "receiver": {"name": "METALURGICA DEMO"}, "paymentMethod": "PIX", "referenceNumber": "E123"}
    return t


class TestPluggy(Base):
    def setUp(self):
        super().setUp()
        pluggy._chaves.clear()
        PluggyFalsa.chamadas, PluggyFalsa.chave_valida = [], "chave-1"
        PluggyFalsa.transacoes = [tx(1, 9250.0, "CREDIT", "PIX RECEBIDO", "CONSTRUTORA HORIZONTE", "12345678000190"),
                                  tx(2, -2350.0, "DEBIT", "PAGTO CONTA ENERGIA"),
                                  tx(3, 27.8, "DEBIT", "TARIFA")]  # sinal errado de propósito: vale o "type"
        pluggy.Pluggy.sessao = PluggyFalsa

    def tearDown(self):
        import requests
        pluggy.Pluggy.sessao = requests
        super().tearDown()

    def preparar(self):
        c = pluggy.config()
        pluggy.salvar_chaves(c, "id-da-empresa", "segredo")
        cli = Cliente(nome="Construtora Horizonte", documento="12345678000190")
        db.session.add_all([cli, Lancamento(tipo="receber", descricao="Venda #1", valor=Decimal("9250"),
                                            vencimento=hoje(), cliente=cli),
                            Lancamento(tipo="pagar", descricao="Energia", valor=Decimal("2350"), vencimento=hoje())])
        db.session.commit()

    def test_conecta_traz_extrato_e_baixa_sozinho(self):
        with usar_empresa(self.e1):
            self.preparar()
            r = pluggy.vincular_item("item-1")
            self.assertEqual(r, {"contas": 1, "novas": 3, "automaticas": 2})  # só a conta corrente, não o cartão
            conta = ContaBancaria.query.one()
            self.assertEqual((conta.nome, conta.pluggy_conta_id, conta.saldo, conta.pluggy_status),
                             ("Itaú 12345-6", "acc-cc", Decimal("21480.55"), "UPDATED"))
            linhas = {x.fitid: x for x in ExtratoLinha.query.all()}
            self.assertEqual(linhas["pluggy:tx3"].valor, Decimal("-27.80"))
            self.assertIn("CONSTRUTORA HORIZONTE", linhas["pluggy:tx1"].descricao)
            self.assertEqual(linhas["pluggy:tx1"].status, "conciliada")
            self.assertTrue(all(l.pago_em for l in Lancamento.query.all()))
            # paginou pelo cursor "next"
            paginas = [p for m, c, p in PluggyFalsa.chamadas if c == "/v2/transactions"]
            self.assertEqual(paginas[1], {"accountId": "acc-cc", "after": "c2"})
            # de novo: nada duplicado; a chave da Pluggy (2 h) é reaproveitada
            self.assertEqual(pluggy.sincronizar_conta(conta)["novas"], 0)
            self.assertEqual(sum(1 for m, c, _ in PluggyFalsa.chamadas if c == "/auth"), 1)

    def test_chave_vencida_e_chaves_erradas(self):
        with usar_empresa(self.e1):
            self.preparar()
            pluggy.cliente().testar()
            PluggyFalsa.chave_valida = "chave-2"  # a Pluggy expirou a chave: pede outra e repete
            self.assertEqual(pluggy.cliente().connect_token(), "token-widget")
            with self.assertRaises(pluggy.ErroPluggy):
                pluggy.Pluggy("id", "errado").testar()
            with self.assertRaises(pluggy.ErroPluggy):
                pluggy.salvar_chaves(pluggy.config(), "outro-id", "")  # trocar o ID exige o segredo

    def test_telas(self):
        with usar_empresa(self.e1):
            self.preparar()
        h = self.cliente_http()
        r = h.get("/financeiro/banco/")
        self.assertIn("Conectar banco", r.get_data(as_text=True))
        self.assertIn("https://cdn.pluggy.ai", r.headers["Content-Security-Policy"])
        self.assertNotIn("pluggy", h.get("/painel").headers["Content-Security-Policy"])  # só nessa página
        d = h.post("/financeiro/banco/pluggy/token", data={"_csrf": h.token}).get_json()
        self.assertEqual((d["ok"], d["token"]), (True, "token-widget"))
        criou = [j for m, c, j in PluggyFalsa.chamadas if c == "/connect_token"][0]
        self.assertEqual(criou, {"options": {"clientUserId": f"empresa-{self.e1}"}})
        d = h.post("/financeiro/banco/pluggy/item", headers={"X-CSRF": h.token},
                   data=json.dumps({"item": "item-1"}), content_type="application/json").get_json()
        self.assertTrue(d["ok"], d)
        html = h.get("/financeiro/banco/").get_data(as_text=True)
        self.assertIn("Banco conectado: 1 conta(s)", html)
        self.assertIn("Buscar extrato", html)
        with usar_empresa(self.e1):
            cid = ContaBancaria.query.one().id
        h.post(f"/financeiro/banco/pluggy/conta/{cid}", data={"acao": "banco", "_csrf": h.token})
        self.assertIn(("PATCH", "/items/item-1", {}), PluggyFalsa.chamadas)
        h.post(f"/financeiro/banco/pluggy/conta/{cid}", data={"acao": "desconectar", "_csrf": h.token})
        with usar_empresa(self.e1):
            self.assertEqual(ContaBancaria.query.one().pluggy_conta_id, "")
            self.assertEqual(ExtratoLinha.query.count(), 3)  # o extrato já importado fica
