"""Histórico de preço por material: referência (média ponderada de 6 meses ou última compra), alerta na cotação,
tela do produto e lista de variações."""
from datetime import timedelta
from decimal import Decimal

from erp.models import Compra, CotacaoPreco, Fornecedor, MovimentoEstoque, agora_utc, db, proximo_numero
from erp.services import almox, cotacao, estoque, historico_preco as svc
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestHistoricoPreco(BaseAlmox):
    def comprar(self, p, f, qtd, custo, dias_atras):
        c = Compra(numero=proximo_numero("compra"), fornecedor=f, status="recebida")
        db.session.add(c)
        db.session.flush()
        estoque.entrada_compra(p, Decimal(qtd), Decimal(custo), c.id, "Ana")
        m = MovimentoEstoque.query.filter_by(compra_id=c.id).one()
        m.quando = agora_utc() - timedelta(days=dias_atras)

    def montar(self):
        cant = self.material()
        f1, f2 = Fornecedor(nome="Aço Forte"), Fornecedor(nome="Metais Sul")
        db.session.add_all([f1, f2])
        db.session.flush()
        self.comprar(cant, f1, 60, "14.00", 400)  # fora dos 6 meses
        self.comprar(cant, f1, 60, "15.00", 120)
        self.comprar(cant, f2, 120, "16.50", 30)
        db.session.commit()
        return cant, f1, f2

    def test_referencia_e_alerta(self):
        with usar_empresa(self.e1):
            cant, f1, f2 = self.montar()
            ref = svc.referencias([cant.id])[cant.id]
            self.assertEqual(ref["valor"], Decimal("16.0000"))  # (60×15 + 120×16,50) ÷ 180
            self.assertEqual(ref["compras"], 2)
            self.assertIsNone(svc.comparar(Decimal("18.00"), ref))  # 12,5%: ainda normal
            self.assertEqual(svc.comparar(Decimal("18.40"), ref)["tipo"], "acima")  # 15%
            self.assertEqual(svc.comparar(Decimal("9.00"), ref)["tipo"], "abaixo")  # −43,75%: confira a unidade
            # só compra antiga: vale a última compra
            disco = self.material(nome="Disco", unidade="UN", formato="", comprimento_padrao=None, peso_unitario=None)
            self.comprar(disco, f1, 10, "8.00", 300)
            db.session.commit()
            r = svc.referencias([disco.id])[disco.id]
            self.assertEqual((r["valor"], r["compras"]), (Decimal("8.0000"), 1))
            self.assertIn("última compra", r["base"])

    def test_alerta_na_cotacao_e_aviso(self):
        with usar_empresa(self.e1):
            cant, f1, f2 = self.montar()
            o = almox.nova_os("Escada", "Ana")
            c = cotacao.nova(o, "Ana")
            item = cotacao.incluir(c, cant, Decimal(30))
            cotacao.adicionar_fornecedor(c, f1)
            cotacao.adicionar_fornecedor(c, f2)
            db.session.flush()
            item.precos.clear()
            item.precos.append(CotacaoPreco(fornecedor_id=f1.id, preco=Decimal("17.00"), ipi_pct=Decimal(10)))  # 18,70
            item.precos.append(CotacaoPreco(fornecedor_id=f2.id, preco=Decimal("16.20"), ipi_pct=Decimal(0)))
            db.session.commit()
            alertas, refs = svc.alertas_cotacao(c, cotacao.matriz(c))
            self.assertEqual(set(alertas), {(item.id, f1.id)})  # o IPI conta
            self.assertEqual(alertas[(item.id, f1.id)]["pct"], Decimal("16.9"))
            cid = c.id
        h = self.cliente_http("um@x.com")
        html = h.get(f"/compras/cotacoes/{cid}").get_data(as_text=True)
        self.assertIn("↑ 17% acima do histórico", html)
        self.assertIn("pago: R$ 16,00/M", html)
        self.assertNotIn("style=", html)

    def test_tela_do_produto_e_variacoes(self):
        with usar_empresa(self.e1):
            cant, f1, f2 = self.montar()
            pid = cant.id
        h = self.cliente_http("um@x.com")
        html = h.get(f"/produtos/{pid}").get_data(as_text=True)
        for texto in ("Histórico de preço pago", "R$ 16,50", "Metais Sul", "<polyline", "R$ 14,00 / R$ 16,50"):
            self.assertIn(texto, html)
        self.assertNotIn("style=", html)
        lista = h.get("/compras/precos").get_data(as_text=True)
        self.assertIn('CANTONEIRA L 1" X 1/8" ASTM A36 6M', lista.replace("&#34;", '"'))
        self.assertIn("+10,0%", lista)  # 16,50 contra 15,00 (a compra de 4 meses antes)
        with usar_empresa(self.e1):
            v = svc.variacoes(24)[0]
            self.assertEqual((v["ultima"], v["media"], v["pct"]), (Decimal("16.5"), Decimal("15.00"), Decimal("10.0")))
