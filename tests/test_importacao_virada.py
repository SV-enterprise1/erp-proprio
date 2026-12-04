"""Importação da virada: OS em andamento (abertas, com o já gasto) e contas a pagar e receber em aberto."""
from datetime import timedelta
from decimal import Decimal

from erp.models import Cliente, Fornecedor, Lancamento, OrdemServico, OSCusto, db
from erp.services import importacao as imp
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_erp import Base
from tests.test_importacao import xlsx


class TestImportacaoVirada(Base):
    def rodar(self, tipo, linhas, gravar=True):
        lidas, _ = imp.ler(xlsx(linhas), "p.xlsx", tipo)
        return imp.importar(tipo, lidas, "Teste", gravar=gravar)

    def test_os_em_andamento(self):
        d = hoje()
        cab = ["Nº da OS", "Serviço", "Cliente", "Abertura", "Entrega prevista", "Valor fechado", "Material já gasto",
               "Mão de obra já gasta", "Horas já trabalhadas", "Responsável"]
        with usar_empresa(self.e1):
            r = self.rodar("os_abertas", [cab,
                                          [1045, "Mezanino 6x8", "Construtora X", (d - timedelta(days=20)).strftime("%d/%m/%Y"),
                                           (d + timedelta(days=15)).strftime("%d/%m/%Y"), "48.000,00", "12.300,00",
                                           "4.200,00", "130", "Glauso"],
                                          [None, "Portão de correr", None, None, None, None, None, None, None, None]])
            self.assertFalse(r.erros, r.erros)
            self.assertEqual(r.novos, 2)
            o = OrdemServico.query.filter_by(numero=1045).one()
            self.assertEqual((o.status, o.valor_venda, o.responsavel), ("aberta", Decimal("48000.00"), "Glauso"))
            self.assertEqual(o.previsao, d + timedelta(days=15))
            self.assertEqual(o.cliente.nome, "Construtora X")
            custos = {c.grupo: c.quantidade * c.valor_unitario for c in OSCusto.query.filter_by(os_id=o.id)}
            self.assertEqual(round(custos["material"], 2), Decimal("12300.00"))
            self.assertEqual(round(custos["mao_de_obra"], 2), Decimal("4200.00"))
            self.assertTrue(any("cronograma" in a for _, a in r.avisos))
            # de novo: atualiza, não duplica custo; a numeração segue depois da maior
            r = self.rodar("os_abertas", [cab, [1045, "Mezanino 6x8 m", None, None, None, None, "13.000,00",
                                                 None, None, None]])
            self.assertEqual(r.atualizados, 1)
            self.assertEqual(OSCusto.query.filter_by(os_id=o.id).count(), 1)
            from erp.models import proximo_numero
            self.assertGreater(proximo_numero("os"), 1045)
            o.status = "encerrada"
            db.session.commit()
            r = self.rodar("os_abertas", [cab, [1045, "x", None, None, None, None, None, None, None, None]])
            self.assertTrue(r.erros)

    def test_contas(self):
        d = hoje()
        cab = ["Pagar ou receber", "Descrição", "Fornecedor / cliente", "Valor", "Vencimento", "Categoria",
               "Nº da nota / boleto", "Parcela", "Nº da OS"]
        with usar_empresa(self.e1):
            o = OrdemServico(numero=77, descricao="Escada", status="aberta")
            db.session.add(o)
            db.session.commit()
            linhas = [cab,
                      ["Pagar", "Chapa NF 8812 2/3", "Aços X", "3.250,00", (d + timedelta(days=10)).strftime("%d/%m/%Y"),
                       "Matéria-prima", "8812", "2/3", None],
                      ["Receber", "Medição 2 escada", "Construtora Y", "9.000,00",
                       (d - timedelta(days=3)).strftime("%d/%m/%Y"), None, None, None, 77],
                      ["pagar", "Aluguel dezembro", None, "5.000,00", (d + timedelta(days=5)).strftime("%d/%m/%Y"),
                       "Aluguel", None, None, None]]
            r = self.rodar("contas", linhas)
            self.assertFalse(r.erros, r.erros)
            self.assertEqual(r.novos, 3)
            p = Lancamento.query.filter_by(tipo="pagar", documento="8812").one()
            self.assertEqual((p.fornecedor.nome, p.parcela, p.categoria), ("Aços X", "2/3", "Matéria-prima"))
            rec = Lancamento.query.filter_by(tipo="receber").one()
            self.assertEqual((rec.cliente.nome, rec.os_id), ("Construtora Y", o.id))
            self.assertTrue(any("atrasada" in a for _, a in r.avisos))
            self.assertEqual(Fornecedor.query.count(), 1)
            self.assertEqual(Cliente.query.count(), 1)
            # importar de novo não duplica
            r = self.rodar("contas", linhas)
            self.assertEqual((r.novos, r.atualizados), (0, 3))
            self.assertEqual(Lancamento.query.count(), 3)
            # erros: tipo, valor, vencimento, OS inexistente
            r = self.rodar("contas", [cab, ["Talvez", "x", None, "1", d.strftime("%d/%m/%Y"), None, None, None, None],
                                      ["Pagar", "y", None, "", d.strftime("%d/%m/%Y"), None, None, None, None],
                                      ["Pagar", "z", None, "10", None, None, None, None, None],
                                      ["Pagar", "w", None, "10", d.strftime("%d/%m/%Y"), None, None, None, 999]],
                           gravar=False)
            self.assertEqual(len(r.erros), 4)

    def test_modelos_e_tela(self):
        for t in ("os_abertas", "contas"):
            self.assertTrue(imp.modelo(t).startswith(b"PK"))
        h = self.cliente_http("um@x.com")
        for t in ("os_abertas", "contas"):
            r = h.get(f"/importar?tipo={t}")
            self.assertEqual(r.status_code, 200)
            self.assertIn(imp.TITULOS[t], r.get_data(as_text=True))
            self.assertEqual(h.get(f"/importar/modelo/{t}").status_code, 200)
