"""Plano de corte: leitura das peças, uso de retalhos, encaixe com pouca sobra, totais e a tela."""
from decimal import Decimal

from erp.models import Retalho, db
from erp.services import corte
from erp.services.orcamento import rotulo_produto
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestCorte(BaseAlmox):
    def test_leitura_das_pecas(self):
        self.assertEqual(corte.ler_pecas("1,20 x 4\n850mm x 6\n4 x 2,35 m\n4 peças de 1200\n\n3000"),
                         [(1200, 4), (850, 6), (2350, 4), (1200, 4), (3000, 1)])
        for ruim in ("", "abc", "1 x 2 x 3"):
            with self.assertRaises(corte.ErroCorte):
                corte.ler_pecas(ruim)

    def test_encaixe_usa_retalho_e_sobra_pouco(self):
        with usar_empresa(self.e1):
            p = self.material(estoque=Decimal("20.5"))  # 3 barras de 6 m + o retalho de 2,5 m
            db.session.add(Retalho(produto=p, comprimento=Decimal("2.5"), quantidade=Decimal("2.5"),
                                   localizacao="rack 1"))
            db.session.commit()
            # 4 × 2,9 m + 2 × 2,4 m: cada barra leva 2 × 2,9; as de 2,4 cabem... uma no retalho de 2,5
            plano = corte.planejar(p, [(2900, 4), (2400, 2)], serra_mm=3, sobra_minima_mm=300)
            self.assertEqual(plano["retalhos_usados"], 1)
            self.assertEqual(plano["novas"], 3)  # 2 barras com 2×2,9 e 1 com a outra peça de 2,4
            retalho = next(b for b in plano["barras"] if b["tipo"] == "retalho")
            self.assertEqual((retalho["cortes"], retalho["sobra"]), ([2400], 97))
            self.assertFalse(retalho["aproveita"])  # 97 mm é perda
            self.assertEqual(plano["pecas"], 6)
            self.assertEqual(plano["falta_comprar"], 0)  # há 3 inteiras
            sem = corte.planejar(p, [(2900, 4), (2400, 2)], usar_retalhos=False)
            self.assertEqual((sem["retalhos_usados"], sem["novas"]), (0, 3))

    def test_validacoes(self):
        with usar_empresa(self.e1):
            p = self.material()
            with self.assertRaises(corte.ErroCorte):
                corte.planejar(p, [(6500, 1)])  # maior que a barra
            chapa = self.material(nome="Chapa", formato="plano", unidade="M2")
            with self.assertRaises(corte.ErroCorte):
                corte.planejar(chapa, [(1000, 1)])
            sem_barra = self.material(nome="Sem medida", comprimento_padrao=None)
            with self.assertRaises(corte.ErroCorte):
                corte.planejar(sem_barra, [(1000, 1)])

    def test_tela(self):
        with usar_empresa(self.e1):
            p = self.material(estoque=Decimal(6))
            db.session.commit()
            rotulo = rotulo_produto(p)
            self.usuario("almoxarife", "almox@x.com")
        c = self.cliente_http("almox@x.com")
        html = c.get("/almoxarifado/corte", query_string={"produto": rotulo, "pecas": "1,5 x 6", "serra": "3",
                                                         "sobra": "300", "retalhos": "1"}).get_data(as_text=True)
        self.assertIn("Barras novas", html)
        self.assertIn("comprar 1", html)  # 6 × 1,5 m = 2 barras; só há 1 inteira
        self.assertNotIn('style="', html)  # a política de segurança bloqueia estilo embutido
        erro = c.get("/almoxarifado/corte", query_string={"produto": rotulo, "pecas": "xx"}).get_data(as_text=True)
        self.assertIn("Não entendi", erro)
