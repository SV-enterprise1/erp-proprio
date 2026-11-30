"""Módulos por empresa, permissões por pessoa e avisos na Agenda do Google."""
import json
from datetime import timedelta
from decimal import Decimal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from erp.models import AgendaEvento, Fornecedor, Lancamento, Usuario, db
from erp.services import agenda
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_erp import Base


def chave_de_servico():
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()).decode()
    return json.dumps({"type": "service_account", "project_id": "teste", "private_key_id": "1", "private_key": pem,
                       "client_email": "erp-agenda@teste.iam.gserviceaccount.com", "client_id": "1",
                       "token_uri": "https://oauth2.googleapis.com/token"})


class AgendaFalsa:
    eventos, chamadas = {}, []

    def testar(self):
        AgendaFalsa.chamadas.append("testar")

    def criar(self, corpo):
        eid = f"ev{len(AgendaFalsa.eventos) + 1}"
        AgendaFalsa.eventos[eid] = corpo
        AgendaFalsa.chamadas.append("criar")
        return eid

    def atualizar(self, eid, corpo):
        AgendaFalsa.eventos[eid] = corpo
        AgendaFalsa.chamadas.append("atualizar")
        return eid

    def apagar(self, eid):
        AgendaFalsa.eventos.pop(eid, None)
        AgendaFalsa.chamadas.append("apagar")


class TestModulosEPermissoes(Base):
    def setUp(self):
        super().setUp()
        with usar_empresa(self.e1):
            self.u1.empresa.modulos = ""  # empresa nova: só o que foi pedido (OS, estoque, compras, financeiro)
            for nome, email, papel in (("Marcos", "almox@x.com", "almoxarife"), ("Paula", "compras@x.com", "estoquista"),
                                       ("Bruno", "vendas@x.com", "vendedor")):
                u = Usuario(nome=nome, email=email, papel=papel)
                u.definir_senha("senha12345")
                db.session.add(u)
            db.session.commit()

    def test_modulos_desligados_somem(self):
        c = self.cliente_http()
        # o menu mostra as seções; as opções ficam na página de cada seção
        menu = c.get("/painel").get_data(as_text=True) + "".join(
            c.get(f"/secao/{s}").get_data(as_text=True) for s in ("producao", "vendas", "compras", "financeiro", "config"))
        for some in ("Vendas e orçamentos", "Notas emitidas", "Lucro e curva ABC", "Abrir PDV"):
            self.assertNotIn(some, menu)
        for fica in ("Ordens de serviço", "Saída de material", "Cotações", "Conciliação bancária", "Agenda Google"):
            self.assertIn(fica, menu)
        fiscal = c.get("/secao/fiscal").get_data(as_text=True)  # sem NF-e, a seção fica só com a NFS-e
        self.assertIn("NFS-e (serviço)", fiscal)
        self.assertNotIn("Notas emitidas", fiscal)
        self.assertEqual(c.get("/vendas").status_code, 302)
        c.post("/config/", data={"nome": "Empresa Um", "modulos_no_form": "1", "modulo_vendas": "1", "_csrf": c.token})
        self.assertIn("Vendas e orçamentos", c.get("/secao/vendas").get_data(as_text=True))
        self.assertEqual(c.get("/vendas").status_code, 200)

    def test_cada_um_so_mexe_na_sua_parte(self):
        almox = self.cliente_http("almox@x.com")
        self.assertEqual(almox.get("/almoxarifado/saida").status_code, 200)
        for url in ("/financeiro/", "/compras/cotacoes/", "/compras/notas/", "/config/usuarios"):
            self.assertEqual(almox.get(url).status_code, 302, url)
        vendedor = self.cliente_http("vendas@x.com")  # sem o módulo de vendas, o vendedor não vê nada de vendas
        self.assertEqual(vendedor.get("/vendas").status_code, 302)
        self.assertEqual(vendedor.get("/fiscal/config").status_code, 302)
        compras = self.cliente_http("compras@x.com")  # compras usa o certificado para buscar notas na SEFAZ
        self.assertEqual(compras.get("/fiscal/config").status_code, 200)
        self.assertIn("Certificado e SEFAZ", compras.get("/secao/config").get_data(as_text=True))

    def test_permissoes_personalizadas(self):
        with usar_empresa(self.e1):
            uid = Usuario.query.filter_by(email="almox@x.com").one().id
        dono = self.cliente_http()
        self.assertIn("Usar as permissões marcadas", dono.get("/config/usuarios").get_data(as_text=True))
        dono.post("/config/usuarios", data={"id": uid, "papel": "almoxarife", "ativo": "1", "personalizar_no_form": "1",
                                            "personalizar": "1", "area": ["almoxarifado", "estoque_ver", "os_ver"],
                                            "_csrf": dono.token})
        with usar_empresa(self.e1):
            u = db.session.get(Usuario, uid)
            self.assertEqual(u.acessos, "os_ver,almoxarifado,estoque_ver")
            self.assertFalse(u.pode("estoque"))  # tirou o ajuste de estoque
            self.assertTrue(u.pode("estoque_ver"))
        almox = self.cliente_http("almox@x.com")
        self.assertEqual(almox.get("/estoque/inventario").status_code, 302)
        self.assertEqual(almox.get("/almoxarifado/saida").status_code, 200)
        dono.post("/config/usuarios", data={"id": uid, "papel": "almoxarife", "ativo": "1", "personalizar_no_form": "1",
                                            "_csrf": dono.token})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(Usuario, uid).acessos, "")  # voltou ao padrão do papel


class TestAgenda(Base):
    def setUp(self):
        super().setUp()
        AgendaFalsa.eventos, AgendaFalsa.chamadas = {}, []
        self._conectar = agenda.conectar
        agenda.conectar = lambda c: AgendaFalsa()

    def tearDown(self):
        agenda.conectar = self._conectar
        super().tearDown()

    def test_sincroniza_cria_atualiza_e_apaga(self):
        with usar_empresa(self.e1):
            d = hoje()
            f = Fornecedor(nome="Aços Exemplo")
            pagar = Lancamento(tipo="pagar", descricao="Compra #3 · NF 1501", valor=Decimal("2000"),
                               vencimento=d + timedelta(days=10), fornecedor=f, documento="1501", data_emissao=d)
            receber = Lancamento(tipo="receber", descricao="Venda #1", valor=Decimal("9250"), vencimento=d + timedelta(days=5))
            longe = Lancamento(tipo="pagar", descricao="Daqui a 6 meses", valor=Decimal(1), vencimento=d + timedelta(days=180))
            pago = Lancamento(tipo="pagar", descricao="Já pago", valor=Decimal(1), vencimento=d, pago_em=d)
            db.session.add_all([f, pagar, receber, longe, pago])
            c = agenda.config()
            c.calendario_id, c.dias_antes = "x@group.calendar.google.com", 3
            self.assertEqual(agenda.sincronizar(c), {"criados": 2, "atualizados": 0, "apagados": 0})
            ev = next(e for e in AgendaFalsa.eventos.values() if e["summary"].startswith("PAGAR"))
            self.assertEqual(ev["summary"], "PAGAR R$ 2.000,00 · Aços Exemplo")
            self.assertEqual(ev["start"], {"date": (d + timedelta(days=10)).isoformat()})
            self.assertEqual([a["minutes"] for a in ev["reminders"]["overrides"]], [3780, 900])  # 3 dias e véspera, 9h
            self.assertIn("NF: 1501", ev["description"])
            self.assertEqual(agenda.sincronizar(c)["criados"], 0)  # nada mudou: não chama o Google de novo
            pagar.valor = Decimal("2100")
            receber.pago_em = d
            self.assertEqual(agenda.sincronizar(c), {"criados": 0, "atualizados": 1, "apagados": 1})
            self.assertEqual(len(AgendaFalsa.eventos), 1)
            c.receber = False
            db.session.delete(pagar)
            agenda.sincronizar(c)
            self.assertEqual((AgendaFalsa.eventos, AgendaEvento.query.count()), ({}, 0))

    def test_credencial_e_tela(self):
        with usar_empresa(self.e1):
            c = agenda.config()
            with self.assertRaises(agenda.ErroAgenda):
                agenda.salvar_credencial(c, b"nao e json")
            with self.assertRaises(agenda.ErroAgenda):
                agenda.salvar_credencial(c, b'{"type": "authorized_user"}')
            agenda.salvar_credencial(c, chave_de_servico())
            self.assertEqual(c.conta_servico, "erp-agenda@teste.iam.gserviceaccount.com")
            self.assertNotIn("PRIVATE KEY", c.credencial)  # guardada cifrada
            db.session.add(Lancamento(tipo="pagar", descricao="Aluguel", valor=Decimal(6800), vencimento=hoje()))
            db.session.commit()
        h = self.cliente_http()
        html = h.get("/config/agenda").get_data(as_text=True)
        self.assertIn("erp-agenda@teste.iam.gserviceaccount.com", html)
        self.assertIn("3 dia(s) antes às 9h", html)
        r = h.post("/config/agenda", data={"acao": "salvar", "calendario_id": "x@group.calendar.google.com",
                                           "dias_antes": "5", "pagar": "1", "ligada": "1", "_csrf": h.token})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(AgendaFalsa.chamadas[:2], ["testar", "criar"])

    def test_requisicao_real_da_api_do_google(self):
        """Monta (sem enviar) a chamada da biblioteca oficial, para conferir agenda, método e corpo do evento."""
        with usar_empresa(self.e1):
            c = agenda.config()
            agenda.salvar_credencial(c, chave_de_servico())
            c.calendario_id = "contas@group.calendar.google.com"
            g = self._conectar(c)
            l = Lancamento(id=7, tipo="receber", descricao="Venda", valor=Decimal(10), vencimento=hoje())
            pedido = g.api.insert(calendarId=g.cal, body=agenda.corpo_evento(l, c))
            self.assertEqual(pedido.method, "POST")
            self.assertIn("/calendars/contas%40group.calendar.google.com/events", pedido.uri)
            self.assertEqual(json.loads(pedido.body)["colorId"], "10")
