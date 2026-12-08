"""Medição de obra (pelo andamento das peças ou digitada, retenção, teto do contrato, faturar e cancelar) e
produtividade por pessoa (kg por etapa e kg por hora)."""
import io
from datetime import timedelta
from decimal import Decimal

from pypdf import PdfReader

from erp.models import Cliente, Colaborador, Lancamento, Medicao, OSCusto, PecaOS, db
from erp.services import almox, medicao, producao, produtividade
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestMedicao(BaseAlmox):
    def _os(self):
        c = Cliente(nome="Construtora X")
        db.session.add(c)
        db.session.flush()
        o = almox.nova_os("Galpão", "Ana", cliente_id=c.id)
        o.aberta_em = o.aberta_em - timedelta(days=40)
        db.session.flush()
        return o

    def test_fluxo(self):
        with usar_empresa(self.e1):
            o = self._os()
            with self.assertRaises(medicao.ErroMedicao):  # sem valor fechado
                medicao.criar(o, {"base": "manual", "pct_acumulado": "10"})
            o.valor_venda = Decimal("100000")
            producao.adicionar_pecas(o, "V1; Viga; 4; 500", ["corte", "solda"])
            v1 = PecaOS.query.one()
            producao.avancar(v1, "corte", 4)
            p = medicao.proxima(o)
            self.assertEqual(p["pct_pecas"], 50)
            m1 = medicao.criar(o, {"base": "pecas", "retencao": "5"}, "Ana")
            self.assertEqual((m1.pct_acumulado, m1.valor_bruto, m1.valor), (50, Decimal("50000.00"), Decimal("47500.00")))
            with self.assertRaises(medicao.ErroMedicao):  # um rascunho por vez
                medicao.criar(o, {"base": "manual", "pct_acumulado": "60"})
            contas = medicao.faturar(m1, {"prazos": "30/60"}, "Ana")
            self.assertEqual(len(contas), 2)
            self.assertEqual(sum(l.valor for l in contas), Decimal("47500.00"))
            self.assertEqual(m1.status, "faturada")
            with self.assertRaises(medicao.ErroMedicao):  # acumulado tem de crescer
                medicao.criar(o, {"base": "manual", "pct_acumulado": "40"})
            with self.assertRaises(medicao.ErroMedicao):
                medicao.criar(o, {"base": "manual", "pct_acumulado": "101"})
            m2 = medicao.criar(o, {"base": "manual", "pct_acumulado": "80"}, "Ana")
            self.assertEqual((m2.pct_anterior, m2.valor), (50, Decimal("30000.00")))
            with self.assertRaises(medicao.ErroMedicao):  # cancelar fora de ordem
                medicao.cancelar(m1)
            medicao.cancelar(m2)
            # faturado por fora entra no teto
            db.session.flush()
            texto = PdfReader(io.BytesIO(medicao.pdf(m1))).pages[0].extract_text()
            self.assertIn("BOLETIM DE MEDI", texto)
            self.assertIn("47.500,00", texto)
            # recebida uma parcela, não cancela
            contas[0].pago_em, contas[0].valor_pago = hoje(), contas[0].valor
            with self.assertRaises(medicao.ErroMedicao):
                medicao.cancelar(m1)
            contas[0].pago_em = None
            medicao.cancelar(m1)
            self.assertEqual(Lancamento.query.filter_by(os_id=o.id).count(), 0)
            db.session.commit()

    def test_telas(self):
        with usar_empresa(self.e1):
            o = self._os()
            o.valor_venda = Decimal("20000")
            db.session.commit()
            oid = o.id
            self.usuario("vendedor", "vend@x.com")
        h = self.cliente_http("um@x.com")
        r = h.post(f"/os/{oid}/medicoes", data={"_csrf": h.token, "base": "manual", "pct_acumulado": "25",
                                                "retencao": "0"})
        self.assertEqual(r.status_code, 302)
        with usar_empresa(self.e1):
            mid = Medicao.query.one().id
        for u in (f"/os/{oid}/medicoes", f"/medicao/{mid}", f"/os/{oid}", "/producao/produtividade"):
            x = h.get(u)
            self.assertEqual(x.status_code, 200, u)
            self.assertNotIn("style=", x.get_data(as_text=True))
        self.assertEqual(h.get(f"/medicao/{mid}.pdf").mimetype, "application/pdf")
        h.post(f"/medicao/{mid}", data={"_csrf": h.token, "acao": "faturar", "prazos": "30"})
        with usar_empresa(self.e1):
            self.assertEqual(Medicao.query.one().status, "faturada")
            self.assertEqual(Lancamento.query.filter_by(os_id=oid).one().valor, Decimal("5000.00"))
        x = self.cliente_http("dois@x.com")
        for u in (f"/os/{oid}/medicoes", f"/medicao/{mid}", f"/medicao/{mid}.pdf"):
            self.assertEqual(x.get(u).status_code, 404, u)
        self.assertEqual(self.cliente_http("vend@x.com", "senha12345").get("/producao/produtividade").status_code, 403)


class TestProdutividade(BaseAlmox):
    def test_kg_e_kg_por_hora(self):
        with usar_empresa(self.e1):
            ze, jo = Colaborador(nome="Zé Solda"), Colaborador(nome="João Corte")
            db.session.add_all([ze, jo])
            o = almox.nova_os("Mezanino", "Ana")
            db.session.flush()
            producao.adicionar_pecas(o, "V1; Viga; 10; 100\nC1; Chapa; 5; ", ["corte", "solda"])
            v1, c1 = (PecaOS.query.filter_by(marca=m).one() for m in ("V1", "C1"))
            producao.avancar(v1, "corte", 10, jo.id)
            producao.avancar(v1, "solda", 4, ze.id)
            producao.avancar(c1, "corte", 5)  # sem nome e sem peso
            db.session.add(OSCusto(os_id=o.id, grupo="mao_de_obra", data=hoje(), descricao="Apontamento",
                                   colaborador="Zé Solda", quantidade=8, valor_unitario=30))
            db.session.commit()
            r = produtividade.relatorio(hoje() - timedelta(days=1), hoje())
            por = {(l["c"].nome if l["c"] else None): l for l in r["linhas"]}
            self.assertEqual(por["João Corte"]["kg"]["corte"], 1000)
            self.assertEqual(por["Zé Solda"]["total"], 400)
            self.assertEqual(por["Zé Solda"]["kg_h"], Decimal("50.0"))
            self.assertIsNone(por["João Corte"]["kg_h"])  # sem horas apontadas
            self.assertIsNotNone(r["sem_nome"])
            self.assertEqual(r["sem_peso"], 1)
            self.assertEqual(r["total"], 1400)
