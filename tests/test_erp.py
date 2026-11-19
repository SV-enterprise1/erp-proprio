"""Testes do ERP: python -m unittest discover -s . -p "test_*.py" -t . (SQLite em memória; com TEST_DATABASE_URL,
num PostgreSQL, como no GitHub Actions)."""
import os
import re
import unittest
from decimal import Decimal

from erp import create_app
from erp.models import Compra, Lancamento, MovimentoEstoque, Produto, Usuario, Venda, db
from erp.services import compras, estoque, vendas
from erp.tenant import OutraEmpresa, usar_empresa
from erp.views.auth import nova_empresa


class Base(unittest.TestCase):
    def setUp(self):
        self.app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": os.getenv("TEST_DATABASE_URL", "sqlite://")})
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.u1, _ = nova_empresa("Empresa Um", "Dono Um", "um@x.com", "senha12345")
        self.u2, _ = nova_empresa("Empresa Dois", "Dono Dois", "dois@x.com", "senha12345")
        self.e1, self.e2 = self.u1.empresa_id, self.u2.empresa_id
        for e in (self.u1.empresa, self.u2.empresa):  # módulos opcionais vêm desligados; estes testes os usam
            e.modulos = "nfe,pdv,relatorios,vendas"
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def cliente_http(self, email="um@x.com", senha="senha12345"):
        c = self.app.test_client()
        html = c.get("/entrar").get_data(as_text=True)
        token = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
        r = c.post("/entrar", data={"email": email, "senha": senha, "_csrf": token})
        self.assertEqual(r.status_code, 302)
        html = c.get("/painel").get_data(as_text=True)
        c.token = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
        return c


class TestMultiempresa(Base):
    def test_cada_empresa_ve_so_os_seus_produtos(self):
        with usar_empresa(self.e1):
            db.session.add(Produto(nome="Só da um", preco=10))
            db.session.commit()
        with usar_empresa(self.e2):
            self.assertEqual(Produto.query.count(), 0)
        with usar_empresa(self.e1):
            self.assertEqual(Produto.query.count(), 1)

    def test_nao_grava_em_outra_empresa(self):
        with usar_empresa(self.e1):
            p = Produto(nome="X", preco=1, empresa_id=self.e2)
            db.session.add(p)
            with self.assertRaises(OutraEmpresa):
                db.session.flush()
            db.session.rollback()

    def test_url_de_outra_empresa_da_404(self):
        with usar_empresa(self.e2):
            p = Produto(nome="Segredo", preco=1)
            db.session.add(p)
            db.session.commit()
            pid = p.id
        c = self.cliente_http()
        self.assertEqual(c.get(f"/produtos/{pid}").status_code, 404)
        self.assertNotIn("Segredo", c.get("/produtos").get_data(as_text=True))


class TestFluxo(Base):
    def test_compra_venda_cancelamento(self):
        with usar_empresa(self.e1):
            from erp.models import Fornecedor
            f = Fornecedor(nome="F", frete_pct=0)
            p = Produto(nome="Caneta", preco=Decimal("5.00"), estoque=0)
            db.session.add_all([f, p])
            db.session.flush()
            c = compras.nova(f, [(p, 10)])
            c.itens[0].preco = Decimal("2.00")
            ok, _ = compras.receber(c, {"condicao": "30/60"})
            self.assertTrue(ok)
            self.assertEqual(p.estoque, 10)
            self.assertEqual(p.custo_medio, Decimal("2.0000"))
            pagar = Lancamento.query.filter_by(tipo="pagar").all()
            self.assertEqual(len(pagar), 2)
            self.assertEqual(sum(l.valor for l in pagar), Decimal("20.00"))
            # segunda compra mais cara: custo médio
            c2 = compras.nova(f, [(p, 10)])
            c2.itens[0].preco = Decimal("4.00")
            compras.receber(c2, {})
            self.assertEqual(p.custo_medio, Decimal("3.0000"))
            # venda no PDV
            v = vendas.nova("pdv", self.u1)
            vendas.incluir(v, p, 3)
            vendas.confirmar(v, "dinheiro")
            db.session.commit()
            self.assertEqual(p.estoque, 17)
            self.assertEqual(v.total, Decimal("15.00"))
            self.assertEqual(v.itens[0].custo_unitario, Decimal("3.0000"))
            self.assertIsNotNone(v.lancamentos[0].pago_em)
            vendas.cancelar(v)
            db.session.commit()
            self.assertEqual(p.estoque, 20)
            self.assertEqual(Lancamento.query.filter_by(tipo="receber").count(), 0)
            self.assertEqual(MovimentoEstoque.query.filter_by(produto_id=p.id).count(), 4)

    def test_venda_a_prazo_respeita_limite(self):
        with usar_empresa(self.e1):
            from erp.models import Cliente
            cli = Cliente(nome="C", limite_credito=Decimal("50"))
            p = Produto(nome="P", preco=Decimal("30"), estoque=10)
            db.session.add_all([cli, p])
            db.session.flush()
            v = vendas.nova("pedido", self.u1, cli)
            vendas.incluir(v, p, 1)
            vendas.confirmar(v, "prazo", "30/60")
            self.assertEqual([l.valor for l in v.lancamentos], [Decimal("15.00"), Decimal("15.00")])
            v2 = vendas.nova("pedido", self.u1, cli)
            vendas.incluir(v2, p, 1)
            with self.assertRaises(vendas.ErroVenda):
                vendas.confirmar(v2, "prazo", "30")

    def test_preco_pelo_markup(self):
        with usar_empresa(self.e1):
            from erp.models import Fornecedor, ProdutoFornecedor
            f = Fornecedor(nome="F", frete_pct=0)
            p = Produto(nome="P", preco=0, preco_auto=True, markup=Decimal(50))
            p.custos.append(ProdutoFornecedor(fornecedor=f, preco_compra=Decimal("10"), ipi_pct=Decimal(10), principal=True))
            db.session.add(p)
            db.session.flush()
            self.assertEqual(estoque.preco_sugerido(p), Decimal("16.50"))


class TestTelas(Base):
    def test_paginas_abrem_e_pdv_vende(self):
        with usar_empresa(self.e1):
            p = Produto(nome="Café", codigo="CAF", preco=Decimal("20"), estoque=5)
            db.session.add(p)
            db.session.commit()
            pid = p.id
        c = self.cliente_http()
        for url in ["/painel", "/produtos", f"/produtos/{pid}", "/categorias", "/clientes", "/clientes/novo",
                    "/fornecedores", "/estoque/", "/estoque/movimentos", "/estoque/inventario", f"/estoque/ajuste/{pid}",
                    "/compras/", "/compras/sugestao", "/vendas", "/pdv", "/caixa", "/financeiro/",
                    "/financeiro/?tipo=pagar", "/financeiro/fluxo", "/financeiro/dre", "/relatorios/",
                    "/config/", "/config/usuarios", "/config/minha-senha"]:
            self.assertEqual(c.get(url).status_code, 200, url)
        c.post("/pdv/abrir", data={"abertura": "100", "_csrf": c.token})
        self.assertIn("PDV · caixa", c.get("/pdv").get_data(as_text=True))
        r = c.get("/pdv/produtos?q=CAF").get_json()
        self.assertEqual(r[0]["id"], pid)
        r = c.post("/pdv/finalizar", json={"itens": [{"id": pid, "qtd": 2}], "forma": "dinheiro", "recebido": 50},
                   headers={"X-CSRF": c.token})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(r.get_json()["troco"], "10.00")
        self.assertEqual(c.get(r.get_json()["cupom"]).status_code, 200)
        r = c.post("/pdv/finalizar", json={"itens": [{"id": pid, "qtd": 1}], "forma": "prazo"},
                   headers={"X-CSRF": c.token})
        self.assertEqual(r.status_code, 400)
        html = c.get("/caixa").get_data(as_text=True)
        self.assertIn("R$ 140,00", html)  # 100 de troco + 40 em dinheiro
        self.assertEqual(c.get("/relatorios/?planilha=1").status_code, 200)

    def test_post_sem_csrf_recusado(self):
        c = self.cliente_http()
        self.assertEqual(c.post("/vendas/nova").status_code, 400)

    def test_vendedor_nao_entra_no_financeiro(self):
        with usar_empresa(self.e1):
            u = Usuario(nome="V", email="v@x.com", papel="vendedor")
            u.definir_senha("senha12345")
            db.session.add(u)
            db.session.commit()
        c = self.cliente_http("v@x.com")
        self.assertEqual(c.get("/financeiro/").status_code, 302)
        self.assertEqual(c.get("/pdv").status_code, 200)

    def test_demo(self):
        from erp.demo import carregar
        self.assertIn("criada", carregar())
        c = self.cliente_http("demo@erp.local", "demo12345")
        for url in ["/painel", "/os", "/compras/sugestao", "/estoque/", "/financeiro/alertas", "/config/agenda"]:
            self.assertEqual(c.get(url).status_code, 200, url)
        for url in ["/relatorios/", "/financeiro/dre", "/vendas"]:  # módulos desligados na demo
            self.assertEqual(c.get(url).status_code, 302, url)
        with usar_empresa(self.e1):
            self.assertEqual(Venda.query.count(), 0)
            self.assertEqual(Compra.query.count(), 0)


if __name__ == "__main__":
    unittest.main()
