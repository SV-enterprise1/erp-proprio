"""Painel de margem por OS: números iguais aos de cada OS, filtros, ordem, totais, por cliente, planilha e acesso."""
import io
from datetime import timedelta
from decimal import Decimal

from openpyxl import load_workbook
from werkzeug.datastructures import MultiDict

from erp.models import Cliente, OrdemServico, db
from erp.services import almox, faturamento as fat, margem, orcamento as orc
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestMargem(BaseAlmox):
    def montar(self):
        """OS 1: dentro do orçado. OS 2: estourou a mão de obra. OS 3: sem orçamento. OS 4: interna."""
        a, b = Cliente(nome="Alfa"), Cliente(nome="Beta")
        db.session.add_all([a, b])
        db.session.flush()
        os1 = almox.nova_os("Escada", "Ana", cliente_id=a.id)
        orc.salvar_orcamento(os1, MultiDict({"novos": "1", "novo_0_grupo": "mao_de_obra", "novo_0_descricao": "Solda",
                                             "novo_0_qtd": "10", "novo_0_valor": "100", "valor_venda": "2.000"}))
        orc.lancar_custo(os1, MultiDict({"grupo": "mao_de_obra", "descricao": "Solda", "qtd": "8", "valor": "100"}))
        os2 = almox.nova_os("Portão", "Ana", cliente_id=b.id)
        orc.salvar_orcamento(os2, MultiDict({"novos": "1", "novo_0_grupo": "mao_de_obra", "novo_0_descricao": "Solda",
                                             "novo_0_qtd": "10", "novo_0_valor": "100", "valor_venda": "1.500"}))
        orc.lancar_custo(os2, MultiDict({"grupo": "mao_de_obra", "descricao": "Solda", "qtd": "16", "valor": "100"}))
        os3 = almox.nova_os("Reparo", "Ana", cliente_id=a.id)
        os4 = almox.nova_os("Manutenção", "Ana", interna=True)
        db.session.commit()
        return os1, os2, os3, os4

    def test_painel_bate_com_a_os_e_ordena_pela_pior_margem(self):
        with usar_empresa(self.e1):
            os1, os2, os3, os4 = self.montar()
            de, ate = margem.padrao_periodo(hoje())
            r = margem.painel(de, ate)
            self.assertEqual([x["os"].id for x in r["linhas"]], [os2.id, os1.id, os3.id])  # internas fora
            x2 = r["linhas"][0]
            calc = orc.calcular(os2)
            self.assertEqual((x2["custo_real"], x2["resultado_real"], x2["margem_real"]),
                             (calc["realizado"]["custo"], calc["realizado"]["resultado"], calc["realizado"]["margem"]))
            self.assertEqual(x2["estouro"], Decimal(600))
            self.assertEqual(x2["margem_orcada"], Decimal("33.33"))  # (1.500 − 1.000) / 1.500
            self.assertEqual(x2["margem_real"], Decimal("-6.67"))  # (1.500 − 1.600) / 1.500
            self.assertEqual(x2["desvio"], Decimal("-40.00"))
            t = r["total"]
            self.assertEqual((t["quantas"], t["estouradas"], t["sem_orcamento"]), (3, 1, 1))
            self.assertEqual((t["receita"], t["custo_real"], t["resultado_real"]),
                             (Decimal(3500), Decimal(2400), Decimal(1100)))
            self.assertEqual(t["margem_real"], Decimal("31.43"))
            self.assertEqual([(c["nome"], c["quantas"]) for c in r["clientes"]], [("Alfa", 2), ("Beta", 1)])

    def test_filtros(self):
        with usar_empresa(self.e1):
            os1, os2, os3, os4 = self.montar()
            de, ate = margem.padrao_periodo(hoje())
            self.assertEqual([x["os"].id for x in margem.painel(de, ate, so_estouro=True)["linhas"]], [os2.id])
            self.assertIn(os4.id, [x["os"].id for x in margem.painel(de, ate, internas=True)["linhas"]])
            self.assertEqual({x["os"].id for x in margem.painel(de, ate, cliente_id=os1.cliente_id)["linhas"]},
                             {os1.id, os3.id})
            almox.encerrar(os1, "Ana")
            self.assertEqual([x["os"].id for x in margem.painel(de, ate, situacao="encerrada")["linhas"]], [os1.id])
            futuro = hoje() + timedelta(days=10)
            self.assertEqual(margem.painel(futuro, futuro)["linhas"], [])

    def test_faturado_vira_receita(self):
        with usar_empresa(self.e1):
            os1, *_ = self.montar()
            fat.faturar(os1, MultiDict({"valor": "1.800"}), "Ana")
            db.session.commit()
            de, ate = margem.padrao_periodo(hoje())
            x = next(x for x in margem.painel(de, ate)["linhas"] if x["os"].id == os1.id)
            self.assertEqual((x["venda"], x["receita"], x["faturado"]), (Decimal(2000), Decimal(1800), Decimal(1800)))

    def test_tela_planilha_e_acesso(self):
        with usar_empresa(self.e1):
            self.montar()
            self.usuario("almoxarife", "almox@x.com")
        c = self.cliente_http()
        html = c.get("/os/margem").get_data(as_text=True)
        self.assertIn("Margem por OS", html)
        self.assertIn("Portão", html)
        self.assertNotIn("Manutenção", html)
        r = c.get("/os/margem?planilha=1")
        wb = load_workbook(io.BytesIO(r.data))
        self.assertEqual(wb.sheetnames, ["OS", "Por cliente"])
        self.assertEqual(wb["OS"].cell(3, 3).value, "Beta")  # 1ª linha: a pior margem
        a = self.cliente_http("almox@x.com")
        self.assertNotIn("Margem por OS", a.get("/painel").get_data(as_text=True))
        self.assertEqual(a.get("/os/margem").status_code, 302)
        outro = self.cliente_http("dois@x.com")  # outra empresa não vê as OS desta
        self.assertNotIn("Portão", outro.get("/os/margem").get_data(as_text=True))
