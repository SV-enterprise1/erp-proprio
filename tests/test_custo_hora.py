"""Custo-hora real da oficina: período, categorias sugeridas e escolhidas, horas apontadas, ocupação, aplicação e uso
no apontamento e no orçamento."""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from werkzeug.datastructures import MultiDict

from erp.models import Colaborador, Empresa, Lancamento, OSCusto, db
from erp.services import almox, apontamento, custo_hora as svc, orcamento as orc
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox

HOJE = date(2026, 11, 27)


class TestCustoHora(BaseAlmox):
    def montar(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Galpão", "Ana")
            a, b = Colaborador(nome="João", valor_hora=Decimal(30)), Colaborador(nome="Pedro", valor_hora=Decimal(25))
            db.session.add_all([a, b])
            for mes in (8, 9, 10):  # os 3 meses completos antes de 27/11: agosto a outubro
                d = date(2026, mes, 10)
                db.session.add_all([
                    Lancamento(tipo="pagar", descricao="Salários", categoria="Folha de pagamento", valor=Decimal(8000), vencimento=d),
                    Lancamento(tipo="pagar", descricao="INSS/FGTS", categoria="Encargos", valor=Decimal(2000), vencimento=d),
                    Lancamento(tipo="pagar", descricao="Aluguel", categoria="Aluguel", valor=Decimal(3000), vencimento=d),
                    Lancamento(tipo="pagar", descricao="Energia", categoria="Energia elétrica", valor=Decimal(1000), vencimento=d),
                    Lancamento(tipo="pagar", descricao="Brinde", categoria="Marketing", valor=Decimal(500), vencimento=d),
                ])
                for nome in ("João", "Pedro"):
                    o.custos.append(OSCusto(grupo="mao_de_obra", data=d, descricao="x", colaborador=nome,
                                            quantidade=Decimal(140), valor_unitario=Decimal(30)))
            db.session.add(Lancamento(tipo="pagar", descricao="Salário nov", categoria="Folha de pagamento",
                                      valor=Decimal(9999), vencimento=date(2026, 11, 10)))  # mês corrente: fora
            db.session.commit()
            return o

    def test_periodo(self):
        self.assertEqual(svc.periodo(3, HOJE), (date(2026, 8, 1), date(2026, 10, 31)))
        self.assertEqual(svc.periodo(1, date(2026, 1, 15)), (date(2025, 12, 1), date(2025, 12, 31)))
        self.assertEqual(svc.periodo(12, HOJE), (date(2025, 11, 1), date(2026, 10, 31)))

    def test_calculo_sugerido_e_aplicado(self):
        self.montar()
        with usar_empresa(self.e1), mock.patch.object(svc, "hoje", return_value=HOJE):
            e = db.session.get(Empresa, self.e1)
            r = svc.calcular(e)
            self.assertTrue(r["sugerido"])
            self.assertEqual(r["folha_sel"], {"Folha de pagamento", "Encargos"})
            self.assertEqual(r["fixas_sel"], {"Aluguel", "Energia elétrica"})  # marketing fica de fora
            self.assertEqual((r["folha"], r["fixas"]), (Decimal(30000), Decimal(12000)))
            self.assertEqual(r["horas"], Decimal(840))  # 2 pessoas × 140 h × 3 meses
            self.assertEqual(r["custo_hora"], Decimal("50.00"))  # 42.000 ÷ 840
            self.assertEqual((r["so_folha"], r["rateio"]), (Decimal("35.71"), Decimal("14.29")))
            self.assertEqual(r["capacidade"], Decimal(1056))  # 2 × 176 × 3
            self.assertEqual(r["ocupacao"], 79)
            self.assertEqual(r["custo_cheio"], Decimal("39.77"))
            # pró-labore por fora + marketing marcado como fixo
            svc.salvar_config(e, MultiDict([("meses", "3"), ("horas_pessoa", "176"), ("folha", "Folha de pagamento"),
                                            ("folha", "Encargos"), ("fixas", "Aluguel"), ("fixas", "Energia elétrica"),
                                            ("fixas", "Marketing"), ("n_extras", "2"), ("extra_nome_0", "Pró-labore"),
                                            ("extra_valor_0", "2.800"), ("extra_nome_1", ""), ("extra_valor_1", "")]))
            r = svc.calcular(e)
            self.assertFalse(r["sugerido"])
            self.assertEqual(r["extras"], Decimal(8400))
            self.assertEqual(r["total"], Decimal(30000 + 13500 + 8400))
            self.assertEqual(r["custo_hora"], Decimal("61.79"))
            n = svc.aplicar(e, r["custo_hora"], colaboradores=True)
            db.session.commit()
            self.assertEqual((e.custo_hora, n), (Decimal("61.79"), 2))
            self.assertEqual({c.valor_hora for c in Colaborador.query.all()}, {Decimal("61.79")})
            with self.assertRaises(svc.ErroCustoHora):
                svc.salvar_config(e, MultiDict({"meses": "5"}))

    def test_usado_no_apontamento_e_no_orcamento(self):
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            e.custo_hora = Decimal("58.50")
            o = almox.nova_os("Portão", "Ana")
            db.session.add(Colaborador(nome="Novato"))  # sem valor da hora próprio
            db.session.commit()
            from erp.models import Usuario
            u = Usuario.query.filter_by(email="um@x.com").one()
            c = apontamento.apontar(MultiDict({"os": str(o.id), "colaborador": "Novato", "horas": "2"}), u)
            self.assertEqual(c.valor_unitario, Decimal("58.50"))
            orc.salvar_orcamento(o, MultiDict({"novos": "1", "novo_0_grupo": "mao_de_obra", "novo_0_descricao": "Solda",
                                               "novo_0_qtd": "10"}))
            self.assertEqual(o.orcamento[0].valor_unitario, Decimal("58.50"))

    def test_tela_e_permissao(self):
        self.montar()
        h = self.cliente_http("um@x.com")
        with mock.patch.object(svc, "hoje", return_value=HOJE):
            html = h.get("/financeiro/custo-hora").get_data(as_text=True)
            for texto in ("Custo-hora da oficina", "R$ 50,00", "Folha de pagamento", "Marquei pelo nome", "79%"):
                self.assertIn(texto, html)
            self.assertNotIn("style=", html)
            r = h.post("/financeiro/custo-hora", data={"_csrf": h.token, "acao": "aplicar"}, follow_redirects=True)
        self.assertIn("Custo-hora da oficina: R$ 50,00", r.get_data(as_text=True))
        self.usuario("supervisor", "sup@x.com")
        self.assertEqual(self.cliente_http("sup@x.com").get("/financeiro/custo-hora").status_code, 302)
