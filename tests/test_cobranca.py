"""Cobrança: PIX próprio (BR Code conferido com o exemplo do Banco Central), boleto/PIX pelo Asaas (API simulada),
tela da parcela, configuração e o PIX no portal do cliente."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from erp.models import Cliente, Empresa, Lancamento, db
from erp.services import almox, asaas, pix, portal
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class Resp:
    def __init__(self, dados, status=200):
        self.dados, self.status_code = dados, status

    def json(self):
        return self.dados


class TestPix(BaseAlmox):
    def test_payload_do_banco_central(self):
        # exemplo do manual do BR Code (BCB): chave aleatória, sem valor
        t = pix.payload("123e4567-e12b-12d1-a456-426655440000", "Fulano de Tal", "BRASILIA")
        self.assertEqual(t, "00020126580014br.gov.bcb.pix0136123e4567-e12b-12d1-a456-426655440000"
                            "5204000053039865802BR5913Fulano de Tal6008BRASILIA62070503***63041D3D")
        com_valor = pix.payload("12.345.678/0001-95", "Metalúrgica São José", "Piracicaba", Decimal("1500"), "OS12P3")
        self.assertIn("54071500.00", com_valor)
        self.assertIn("5920Metalurgica Sao Jose", com_valor)
        self.assertIn("0506OS12P3", com_valor)
        self.assertEqual(com_valor[-4:], pix.crc16(com_valor[:-4]))
        self.assertEqual(pix.normalizar_chave("(19) 99999-1234"), "+5519999991234")
        self.assertEqual(pix.normalizar_chave("Financeiro@Empresa.com"), "financeiro@empresa.com")
        for ruim in ("", "abc", "123"):
            with self.assertRaises(pix.ErroPix):
                pix.normalizar_chave(ruim)
        svg = pix.qr_svg(com_valor)
        self.assertTrue(svg.startswith('<svg class="qr-pix"'))
        self.assertNotIn("style=", svg)


class TestCobranca(BaseAlmox):
    def preparar(self, pix_ligado=True, asaas_ligado=False):
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            if pix_ligado:
                e.pix_chave, e.pix_nome, e.pix_cidade = "12345678000195", "Metalurgica", "Piracicaba"
            if asaas_ligado:
                asaas.salvar_chave(e, "$aact_teste", "sandbox")
            c = Cliente(nome="Construtora Alfa", documento="11222333000181", telefone="19999991234")
            db.session.add(c)
            db.session.flush()
            o = almox.nova_os("Escada", "Ana", cliente_id=c.id)
            l = Lancamento(tipo="receber", descricao=f"OS {o.numero}", valor=Decimal("2400"), cliente_id=c.id,
                           os_id=o.id, vencimento=hoje() + timedelta(days=10), parcela="1/2")
            db.session.add(l)
            db.session.commit()
            return o.id, l.id

    def test_tela_com_pix(self):
        oid, lid = self.preparar()
        h = self.cliente_http("um@x.com")
        html = h.get(f"/financeiro/cobranca/{lid}").get_data(as_text=True)
        self.assertIn("PIX copia e cola", html)
        self.assertIn("54072400.00", html)
        self.assertIn("wa.me/5519999991234", html)
        self.assertNotIn("style=", html)
        self.assertIn(f"/financeiro/cobranca/{lid}", h.get(f"/os/{oid}").get_data(as_text=True))

    def test_asaas_emite_baixa_e_cancela(self):
        oid, lid = self.preparar(asaas_ligado=True)
        h = self.cliente_http("um@x.com")
        respostas = [Resp({"id": "cus_1"}), Resp({"id": "pay_1", "status": "PENDING",
                                                  "invoiceUrl": "https://sandbox.asaas.com/i/pay_1",
                                                  "bankSlipUrl": "https://sandbox.asaas.com/b/pdf/pay_1"})]
        with mock.patch.object(asaas.requests, "request", side_effect=respostas) as req:
            h.post(f"/financeiro/cobranca/{lid}", data={"_csrf": h.token, "acao": "emitir"})
        cliente_post, pagamento_post = req.call_args_list
        self.assertTrue(cliente_post.args[1].startswith("https://api-sandbox.asaas.com/v3/customers"))
        self.assertEqual(cliente_post.kwargs["headers"]["access_token"], "$aact_teste")
        self.assertEqual(pagamento_post.kwargs["json"]["billingType"], "UNDEFINED")
        self.assertEqual(pagamento_post.kwargs["json"]["value"], 2400.0)
        with usar_empresa(self.e1):
            l = db.session.get(Lancamento, lid)
            self.assertEqual((l.cobranca_id, l.cobranca_url), ("pay_1", "https://sandbox.asaas.com/i/pay_1"))
            self.assertEqual(db.session.get(Cliente, l.cliente_id).asaas_id, "cus_1")
            self.assertNotEqual(db.session.get(Empresa, self.e1).asaas_chave, "$aact_teste")  # cifrada
        # o link aparece no portal do cliente, com o PIX
        with usar_empresa(self.e1):
            from erp.models import OrdemServico
            token = portal.gerar_link(db.session.get(OrdemServico, oid))
            db.session.commit()
        pag = self.app.test_client().get(f"/acompanhar/{token}").get_data(as_text=True)
        self.assertIn("Pagamentos", pag)
        self.assertIn("https://sandbox.asaas.com/i/pay_1", pag)
        self.assertIn("54072400.00", pag)
        self.assertNotIn("style=", pag)
        # rotina: pago no Asaas, baixa sozinho
        from erp import rotinas
        pago = Resp({"id": "pay_1", "status": "RECEIVED", "value": 2400, "billingType": "PIX",
                     "clientPaymentDate": hoje().isoformat()})
        with mock.patch.object(asaas.requests, "request", return_value=pago):
            linhas = rotinas.cobrancas()
        self.assertTrue(any("1 baixada" in x for x in linhas), linhas)
        with usar_empresa(self.e1):
            l = db.session.get(Lancamento, lid)
            self.assertEqual((l.pago_em, l.forma, l.valor_pago), (hoje(), "pix", Decimal("2400")))
        self.assertNotIn("Pagamentos", self.app.test_client().get(f"/acompanhar/{token}").get_data(as_text=True))

    def test_asaas_erros(self):
        oid, lid = self.preparar(asaas_ligado=True)
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            l = db.session.get(Lancamento, lid)
            db.session.get(Cliente, l.cliente_id).documento = ""
            with self.assertRaises(asaas.ErroAsaas) as erro:
                asaas.emitir(e, l)
            self.assertIn("CPF ou CNPJ", str(erro.exception))
            db.session.get(Cliente, l.cliente_id).documento = "11222333000181"
            with mock.patch.object(asaas.requests, "request", return_value=Resp({}, 401)):
                with self.assertRaises(asaas.ErroAsaas) as erro:
                    asaas.emitir(e, l)
            self.assertIn("recusou a chave", str(erro.exception))
            with mock.patch.object(asaas.requests, "request", side_effect=[
                    Resp({"id": "cus_1"}), Resp({"errors": [{"description": "Data de vencimento inválida"}]}, 400)]):
                with self.assertRaises(asaas.ErroAsaas) as erro:
                    asaas.emitir(e, l)
            self.assertIn("Data de vencimento inválida", str(erro.exception))

    def test_configuracao_e_permissao(self):
        h = self.cliente_http("um@x.com")
        r = h.post("/config/cobranca", data={"_csrf": h.token, "pix_chave": "chave errada", "pix_nome": "X",
                                             "pix_cidade": "Y"}, follow_redirects=True)
        self.assertIn("Chave PIX não reconhecida", r.get_data(as_text=True))
        h.post("/config/cobranca", data={"_csrf": h.token, "pix_chave": "(19) 99999-1234", "pix_nome": "Metalúrgica",
                                         "pix_cidade": "Piracicaba", "asaas_chave": "$aact_x", "asaas_ambiente": "sandbox"})
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            self.assertEqual((e.pix_chave, e.asaas_ambiente), ("+5519999991234", "sandbox"))
            self.assertTrue(asaas.ligado(e))
        self.assertNotIn("$aact_x", h.get("/config/cobranca").get_data(as_text=True))
        _, lid = self.preparar(pix_ligado=False)
        self.usuario("almoxarife", "alm@x.com")
        a = self.cliente_http("alm@x.com")
        self.assertEqual(a.get(f"/financeiro/cobranca/{lid}").status_code, 302)
        self.assertNotEqual(a.get("/config/cobranca").status_code, 200)
