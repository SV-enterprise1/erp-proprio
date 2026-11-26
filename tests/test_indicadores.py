"""Painel inicial: indicadores de produção, resultado das OS, caixa e compras, e quem vê cada bloco."""
from datetime import timedelta
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp.models import Cliente, Lancamento, db
from erp.services import almox, faturamento as fat, indicadores, orcamento as orc
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestIndicadores(BaseAlmox):
    def montar(self):
        d = hoje()
        c = Cliente(nome="Alfa")
        db.session.add(c)
        db.session.flush()
        atrasada = almox.nova_os("Atrasada", "Ana", cliente_id=c.id, previsao=d - timedelta(days=3))
        proxima = almox.nova_os("Para semana", "Ana", cliente_id=c.id, previsao=d + timedelta(days=2))
        almox.nova_os("Sem previsão", "Ana", cliente_id=c.id)
        estourada = almox.nova_os("Estourada", "Ana", cliente_id=c.id)
        orc.salvar_orcamento(estourada, MultiDict({"novos": "1", "novo_0_grupo": "mao_de_obra", "novo_0_descricao": "Solda",
                                                   "novo_0_qtd": "10", "novo_0_valor": "100", "valor_venda": "3.000"}))
        orc.lancar_custo(estourada, MultiDict({"grupo": "mao_de_obra", "descricao": "Solda", "qtd": "15", "valor": "100"}))
        pronta = almox.nova_os("Pronta", "Ana", cliente_id=c.id)
        orc.salvar_orcamento(pronta, MultiDict({"novos": "1", "novo_0_grupo": "material", "novo_0_descricao": "Aço",
                                                "novo_0_qtd": "1", "novo_0_valor": "600", "valor_venda": "1.000"}))
        orc.lancar_custo(pronta, MultiDict({"grupo": "material", "descricao": "Aço", "valor": "600"}))
        almox.encerrar(pronta, "Ana")
        fat.faturar(pronta, MultiDict({"valor": "400"}), "Ana")  # faltam 600 a faturar
        db.session.add(Lancamento(tipo="pagar", descricao="Aluguel", valor=Decimal(200), vencimento=d,
                                  pago_em=d, valor_pago=Decimal(200)))
        db.session.commit()
        return atrasada, proxima, estourada, pronta

    def test_producao(self):
        with usar_empresa(self.e1):
            atrasada, proxima, *_ = self.montar()
            p = indicadores.producao()
            self.assertEqual(p["abertas"], 4)
            self.assertEqual([o.id for o in p["atrasadas"]], [atrasada.id])
            self.assertEqual([o.id for o in p["proximas"]], [proxima.id])
            self.assertEqual(p["encerradas_mes"], 1)

    def test_resultado_das_os(self):
        with usar_empresa(self.e1):
            _, _, estourada, pronta = self.montar()
            r = indicadores.resultado_os()
            self.assertEqual(r["faturado_mes"], Decimal(400))
            self.assertEqual((r["encerradas"], r["receita_encerradas"], r["resultado_encerradas"]),
                             (1, Decimal(400), Decimal(-200)))  # faturou 400 de uma OS que custou 600
            self.assertEqual(r["margem_encerradas"], Decimal("-50.00"))
            self.assertEqual((r["a_faturar"], r["os_a_faturar"]), (Decimal(600), 1))
            self.assertEqual([x["os"].id for x in r["estouradas"]], [estourada.id])

    def test_caixa_e_compras(self):
        with usar_empresa(self.e1):
            self.montar()
            cx = indicadores.caixa()
            self.assertIsNone(cx["saldo"])  # sem extrato: sem saldo e sem previsão
            self.assertIsNone(cx["previsto"])
            self.assertEqual((cx["pago_mes"], cx["recebido_mes"]), (Decimal(200), Decimal(0)))
            self.assertEqual(cx["a_receber"], Decimal(400))
            self.assertEqual(indicadores.compras(), {"pedidos": 0, "notas": 0, "cotacoes": 0})

    def test_quem_ve_cada_bloco(self):
        with usar_empresa(self.e1):
            self.montar()
            for papel in ("almoxarife", "financeiro", "estoquista"):
                self.usuario(papel, f"{papel}@x.com")
        dono = self.cliente_http().get("/painel").get_data(as_text=True)
        for bloco in ("Produção", "Resultado das OS", "Caixa", "Compras", "em 2 dia(s)", "3 dia(s) de atraso"):
            self.assertIn(bloco, dono, bloco)
        almox_ = self.cliente_http("almoxarife@x.com").get("/painel").get_data(as_text=True)
        self.assertIn("Produção", almox_)
        for bloco in ("Resultado das OS", "Caixa", "Faturado no mês"):
            self.assertNotIn(bloco, almox_, bloco)
        fin = self.cliente_http("financeiro@x.com").get("/painel").get_data(as_text=True)
        for bloco in ("Resultado das OS", "Caixa", "Produção"):
            self.assertIn(bloco, fin, bloco)
        compras = self.cliente_http("estoquista@x.com").get("/painel").get_data(as_text=True)
        self.assertIn("Pedidos em aberto", compras)
        self.assertNotIn("Caixa", compras)
