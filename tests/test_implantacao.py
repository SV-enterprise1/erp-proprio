"""Painel da implantação: quem entrou e lançou por dia, e os buracos do dia."""
from datetime import timedelta
from decimal import Decimal

from erp.models import Compra, Fornecedor, Lancamento, OrdemServico, OSCusto, Produto, db
from erp.services import estoque, implantacao
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestImplantacao(BaseAlmox):
    def test_dias_uteis(self):
        sexta = hoje() - timedelta(days=(hoje().weekday() - 4) % 7)
        dias = implantacao.dias_uteis(sexta + timedelta(days=3), 5)  # segunda seguinte
        self.assertEqual(len(dias), 5)
        self.assertTrue(all(d.weekday() < 5 for d in dias))

    def test_painel_e_tela(self):
        d = hoje()
        h = self.cliente_http("um@x.com")  # a entrada fica na auditoria
        with usar_empresa(self.e1):
            self.usuario("almoxarife", "almox@x.com")
            a = OrdemServico(numero=1, descricao="Mezanino", status="aberta")
            b = OrdemServico(numero=2, descricao="Escada", status="aberta")
            f = Fornecedor(nome="Aços")
            p = Produto(nome="Chapa 3mm", estoque=Decimal(10))
            db.session.add_all([a, b, f, p])
            db.session.flush()
            db.session.add(OSCusto(os_id=a.id, grupo="mao_de_obra", data=d, descricao="Apontamento", quantidade=2,
                                   valor_unitario=50, autor="Dono Um"))
            db.session.add(Compra(numero=1, fornecedor_id=f.id, status="rascunho"))
            estoque.movimentar(p, Decimal(-2), "ajuste", "Dono Um", "Correção de contagem")
            db.session.add(Lancamento(tipo="pagar", descricao="Aluguel", valor=1000, vencimento=d - timedelta(days=2)))
            db.session.commit()
            r = implantacao.painel(d)
            dono = next(l for l in r["linhas"] if l["u"].email == "um@x.com")
            self.assertTrue(dono["dias"][-1]["entrou"])
            self.assertGreaterEqual(dono["dias"][-1]["lancou"], 1)  # o ajuste (fora de tela a auditoria não sabe quem)
            almox = next(l for l in r["linhas"] if l["u"].email == "almox@x.com")
            self.assertFalse(almox["dias"][-1]["entrou"])
            self.assertIn(almox, r["nao_entraram"])
            if d.weekday() < 5:
                self.assertEqual([o.numero for o in r["b"]["sem_hora"]], [2])
            self.assertEqual(len(r["b"]["compras_sem_os"]), 1)
            self.assertEqual(len(r["b"]["ajustes"]), 1)
            self.assertEqual(len(r["b"]["pagar_vencidas"]), 1)
        tela = h.get("/implantacao")
        self.assertEqual(tela.status_code, 200)
        html = tela.get_data(as_text=True)
        self.assertIn("não entrou", html)
        self.assertIn("Chapa 3mm", html)
        self.assertNotIn("style=", html)
        self.assertEqual(h.get("/implantacao?dia=xx").status_code, 200)
        self.assertEqual(self.cliente_http("almox@x.com", "senha12345").get("/implantacao").status_code, 403)
        # outra empresa não aparece
        self.assertNotIn("Dono Um", self.cliente_http("dois@x.com").get("/implantacao").get_data(as_text=True)
                         .split("Quem lançou")[1])
