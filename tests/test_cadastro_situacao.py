"""Clientes e fornecedores: desativar, reativar e excluir (só sem nenhum uso)."""
from decimal import Decimal

from erp.models import Cliente, Fornecedor, Lancamento, db
from erp.services import almox
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestCadastroSituacao(BaseAlmox):
    def test_cliente(self):
        with usar_empresa(self.e1):
            usado, novo = Cliente(nome="Construtora Usada", ativo=True), Cliente(nome="Repetido por engano", ativo=True)
            db.session.add_all([usado, novo])
            db.session.flush()
            almox.nova_os("Escada", "Ana", cliente_id=usado.id)
            db.session.add(Lancamento(tipo="receber", descricao="x", valor=Decimal(10), vencimento=hoje(),
                                      cliente_id=usado.id))
            db.session.commit()
            uid, nid = usado.id, novo.id
        h = self.cliente_http("um@x.com")
        tela = h.get(f"/clientes/{uid}").get_data(as_text=True)
        self.assertIn("Não dá para excluir", tela)
        self.assertNotIn("style=", tela)
        h.post(f"/clientes/{uid}", data={"_csrf": h.token, "acao": "excluir"})  # recusa
        h.post(f"/clientes/{uid}", data={"_csrf": h.token, "acao": "desativar"})
        with usar_empresa(self.e1):
            self.assertFalse(db.session.get(Cliente, uid).ativo)
        lista = h.get("/clientes").get_data(as_text=True)
        lista = h.get("/clientes").get_data(as_text=True)  # já sem os avisos da ação
        self.assertNotIn("Construtora Usada", lista.split("<table>")[1])
        self.assertIn("Construtora Usada", h.get("/clientes?inativos=1").get_data(as_text=True))
        self.assertIn("Construtora Usada", h.get("/clientes?q=Usada").get_data(as_text=True))
        escolha = h.get("/os").get_data(as_text=True).split('name="cliente_id"')[1].split("</select>")[0]
        self.assertNotIn("Construtora Usada", escolha)  # some da escolha; a OS antiga continua mostrando o nome
        # salvar o cadastro não reativa nem desativa sozinho
        h.post(f"/clientes/{uid}", data={"_csrf": h.token, "nome": "Construtora Usada Ltda"})
        with usar_empresa(self.e1):
            c = db.session.get(Cliente, uid)
            self.assertEqual((c.nome, c.ativo), ("Construtora Usada Ltda", False))
        h.post(f"/clientes/{uid}", data={"_csrf": h.token, "acao": "reativar"})
        h.post(f"/clientes/{nid}", data={"_csrf": h.token, "acao": "excluir"})
        with usar_empresa(self.e1):
            self.assertTrue(db.session.get(Cliente, uid).ativo)
            self.assertIsNone(db.session.get(Cliente, nid))
            self.assertIsNotNone(db.session.get(Cliente, uid))
        # outra empresa não mexe
        x = self.cliente_http("dois@x.com")
        self.assertEqual(x.post(f"/clientes/{uid}", data={"_csrf": x.token, "acao": "excluir"}).status_code, 404)

    def test_fornecedor_e_permissao(self):
        with usar_empresa(self.e1):
            f = Fornecedor(nome="Aços Sem Uso", ativo=True)
            db.session.add(f)
            db.session.commit()
            fid = f.id
            self.usuario("vendedor", "vend@x.com")
        v = self.cliente_http("vend@x.com", "senha12345")
        v.post(f"/fornecedores/{fid}", data={"_csrf": v.token, "acao": "excluir"})
        with usar_empresa(self.e1):
            self.assertIsNotNone(db.session.get(Fornecedor, fid))  # vendedor não mexe em fornecedor
        h = self.cliente_http("um@x.com")
        h.post(f"/fornecedores/{fid}", data={"_csrf": h.token, "acao": "excluir"})
        with usar_empresa(self.e1):
            self.assertIsNone(db.session.get(Fornecedor, fid))
