"""Faturamento da OS: parcelas no contas a receber, faturamento em partes, limites, cancelamento, alertas e tela."""
from datetime import date
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp.models import Cliente, Lancamento, OrdemServico, db
from erp.services import almox, faturamento as fat, orcamento as orc, saneamento
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestFaturamento(BaseAlmox):
    def os_vendida(self, valor="10.000,00", limite=None):
        c = Cliente(nome="Construtora X", limite_credito=limite)
        db.session.add(c)
        db.session.flush()
        o = almox.nova_os("Mezanino", "Ana", cliente_id=c.id)
        orc.salvar_orcamento(o, MultiDict({"valor_venda": valor}))
        db.session.commit()
        return o

    def test_fatura_em_parcelas(self):
        with usar_empresa(self.e1):
            o = self.os_vendida()
            criadas = fat.faturar(o, MultiDict({"prazos": "30/60/90", "data": "2026-12-01", "forma": "boleto",
                                                "documento": "NF 123"}), "Ana")
            db.session.commit()
            self.assertEqual([(l.parcela, l.vencimento, l.valor) for l in criadas],
                             [("1/3", date(2026, 12, 31), Decimal("3333.33")),
                              ("2/3", date(2027, 1, 30), Decimal("3333.33")),
                              ("3/3", date(2027, 3, 1), Decimal("3333.34"))])
            l = criadas[0]
            self.assertEqual((l.tipo, l.categoria, l.cliente.nome, l.os_id, l.documento, l.data_emissao),
                             ("receber", "Serviço", "Construtora X", o.id, "NF 123", date(2026, 12, 1)))
            r = fat.resumo(o)
            self.assertEqual((r["faturado"], r["a_faturar"], r["em_aberto"]),
                             (Decimal(10000), Decimal(0), Decimal(10000)))
            self.assertIn("Faturado R$ 10.000,00 em 3 parcela(s)", " ".join(e.texto for e in o.eventos))

    def test_em_partes_e_sem_passar_do_valor(self):
        with usar_empresa(self.e1):
            o = self.os_vendida()
            fat.faturar(o, MultiDict({"valor": "3.000,00"}), "Ana")  # sinal, à vista
            self.assertEqual(fat.resumo(o)["a_faturar"], Decimal(7000))
            with self.assertRaises(fat.ErroFaturamento) as e:
                fat.faturar(o, MultiDict({"valor": "7.000,01"}), "Ana")
            self.assertIn("Passa do valor de venda", str(e.exception))
            fat.faturar(o, MultiDict({}), "Ana")  # sem valor = o que falta
            self.assertEqual(fat.resumo(o)["faturado"], Decimal(10000))
            with self.assertRaises(fat.ErroFaturamento):
                fat.faturar(o, MultiDict({}), "Ana")

    def test_limite_de_credito_e_os_sem_cliente(self):
        with usar_empresa(self.e1):
            o = self.os_vendida(limite=Decimal(5000))
            with self.assertRaises(fat.ErroFaturamento) as e:
                fat.faturar(o, MultiDict({}), "Ana")
            self.assertIn("limite de crédito", str(e.exception))
            fat.faturar(o, MultiDict({"valor": "5.000"}), "Ana")
            interna = almox.nova_os("Manutenção", "Ana", interna=True)
            with self.assertRaises(fat.ErroFaturamento):
                fat.faturar(interna, MultiDict({"valor": "10"}), "Ana")
            sem_valor = almox.nova_os("Sem orçamento", "Ana", cliente_id=o.cliente_id)
            with self.assertRaises(fat.ErroFaturamento) as e:
                fat.faturar(sem_valor, MultiDict({}), "Ana")
            self.assertIn("valor de venda", str(e.exception))

    def test_cancelar_so_parcela_em_aberto(self):
        with usar_empresa(self.e1):
            o = self.os_vendida()
            a, b = fat.faturar(o, MultiDict({"prazos": "30/60"}), "Ana")
            a.pago_em, a.valor_pago = date(2026, 12, 1), a.valor
            with self.assertRaises(fat.ErroFaturamento):
                fat.cancelar(o, a, "Ana")
            fat.cancelar(o, b, "Ana")
            db.session.commit()
            self.assertEqual(Lancamento.query.filter_by(os_id=o.id).count(), 1)
            self.assertEqual(fat.resumo(o)["a_faturar"], Decimal(5000))

    def test_realizado_usa_o_faturado_e_alerta_de_os_sem_faturar(self):
        with usar_empresa(self.e1):
            o = self.os_vendida()
            almox.encerrar(o, "Ana")
            db.session.commit()
            alerta = saneamento.alertas()["os_a_faturar"]
            self.assertEqual([(x["os"].id, x["a_faturar"]) for x in alerta], [(o.id, Decimal(10000))])
            fat.faturar(o, MultiDict({"valor": "9.500"}), "Ana")  # desconto no fechamento
            db.session.commit()
            r = orc.calcular(db.session.get(OrdemServico, o.id))
            self.assertEqual((r["orcado"]["receita"], r["realizado"]["receita"]), (Decimal(10000), Decimal(9500)))
            self.assertEqual(saneamento.alertas()["os_a_faturar"][0]["a_faturar"], Decimal(500))

    def test_tela_e_permissoes(self):
        with usar_empresa(self.e1):
            o = self.os_vendida()
            oid = o.id
            self.usuario("financeiro", "fin@x.com")
            self.usuario("supervisor", "sup@x.com")
        f = self.cliente_http("fin@x.com")  # o financeiro agora vê a OS para faturar
        html = f.get(f"/os/{oid}").get_data(as_text=True)
        self.assertIn('id="faturamento"', html)
        r = f.post(f"/os/{oid}/faturamento", data={"valor": "4.000", "prazos": "30", "forma": "pix",
                                                   "_csrf": f.token}, follow_redirects=True)
        self.assertIn("OS faturada: 1 parcela(s)", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            self.assertEqual(Lancamento.query.filter_by(os_id=oid).one().forma, "pix")
        s = self.cliente_http("sup@x.com")  # supervisor executa a OS, mas não fatura
        self.assertNotIn('id="faturamento"', s.get(f"/os/{oid}").get_data(as_text=True))
        s.post(f"/os/{oid}/faturamento", data={"valor": "1", "_csrf": s.token})
        with usar_empresa(self.e1):
            self.assertEqual(Lancamento.query.filter_by(os_id=oid).count(), 1)
