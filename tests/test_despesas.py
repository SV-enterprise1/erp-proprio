"""Despesas de campo: o técnico manda o recibo pelo Meu espaço (a IA lê), o financeiro aprova (conta a pagar + custo
da OS, sem contar duas vezes no DRE nem virar faturamento), recusa com motivo ou desfaz."""
import io
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from PIL import Image

from erp.models import Colaborador, Despesa, Empresa, Lancamento, OrdemServico, OSCusto, Usuario, db
from erp.services import almox, despesas, dre_mensal, faturamento, orcamento
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def recibo():
    b = io.BytesIO()
    Image.new("RGB", (80, 120), (240, 240, 240)).save(b, "JPEG")
    return b.getvalue()


class TestDespesas(BaseAlmox):
    def _base(self):
        u = Usuario(nome="Téo", email="teo@x.com", papel="vendedor", empresa_id=self.e1)
        u.definir_senha("senha12345")
        db.session.add(u)
        db.session.commit()
        with usar_empresa(self.e1):
            c = Colaborador(nome="Téo Silva", usuario_id=u.id)
            db.session.add(c)
            o = almox.nova_os("Montagem em Campinas", "Ana")
            o.valor_venda = Decimal("10000")
            db.session.commit()
            return c.id, o.id

    def test_fluxo_completo(self):
        cid, oid = self._base()
        lido = {"valor": 187.4, "data": hoje().isoformat(), "estabelecimento": "Posto Estrela",
                "categoria": "combustivel", "descricao": "Diesel S10"}
        t = self.cliente_http("teo@x.com")
        self.assertIn("Minhas despesas de campo", t.get("/eu").get_data(as_text=True))
        with mock.patch("erp.services.correspondencia.ia_ligada", return_value=True), \
                mock.patch.object(despesas, "ler_recibo", return_value=lido), \
                mock.patch("erp.services.avisos.avisar") as avisar:
            t.post("/despesas/minha", data={"_csrf": t.token, "os": oid,
                                            "recibo": (io.BytesIO(recibo()), "recibo.jpg")},
                   content_type="multipart/form-data")
            self.assertEqual(avisar.call_args.args[0], "despesa")
            # o mesmo recibo de novo: repetida
            r = t.post("/despesas/minha", data={"_csrf": t.token, "recibo": (io.BytesIO(recibo()), "recibo.jpg")},
                       content_type="multipart/form-data", follow_redirects=True)
            self.assertIn("parece repetida", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            x = Despesa.query.one()
            self.assertEqual((x.valor, x.categoria, x.estabelecimento, x.lido_ia),
                             (Decimal("187.40"), "combustivel", "Posto Estrela", True))
            did = x.id
        # o técnico vê o próprio recibo; o financeiro (dono) aprova corrigindo o valor
        self.assertEqual(t.get(f"/despesas/{did}/recibo").status_code, 200)
        self.assertIn(t.get("/despesas").status_code, (302, 403))
        h = self.cliente_http("um@x.com")
        self.assertNotIn("style=", h.get("/despesas").get_data(as_text=True))
        with mock.patch("erp.services.avisos.para_usuarios", return_value=1) as push:
            h.post("/despesas", data={"_csrf": h.token, "acao": "aprovar", "despesa": did, "valor": "190,00",
                                      "categoria": "combustivel", "data": hoje().isoformat()})
            self.assertEqual(push.call_count, 1)
        with usar_empresa(self.e1):
            x = db.session.get(Despesa, did)
            self.assertEqual(x.status, "aprovada")
            l = db.session.get(Lancamento, x.lancamento_id)
            self.assertEqual((l.tipo, l.valor, l.categoria, l.os_id), ("pagar", Decimal("190.00"), despesas.CAT_OBRA, None))
            custo = db.session.get(OSCusto, x.custo_id)
            self.assertEqual((custo.os_id, custo.grupo, custo.valor_unitario), (oid, "outros", Decimal("190.00")))
            o = db.session.get(OrdemServico, oid)
            self.assertEqual(faturamento.resumo(o)["faturado"], 0)  # reembolso não vira faturamento
            self.assertEqual(orcamento.calcular(o)["realizado"]["custo"], Decimal("190.00"))
            # DRE do mês: está no custo da OS (terceiros/outros) e não nas despesas da empresa
            col = dre_mensal.mes(hoje().replace(day=1), db.session.get(Empresa, self.e1))
            self.assertNotIn(despesas.CAT_OBRA, col["despesas"])
            # desfazer apaga a conta e o custo
            despesas.desfazer(x)
            db.session.commit()
            self.assertEqual(Lancamento.query.count(), 0)
            self.assertEqual(OSCusto.query.count(), 0)
            with self.assertRaises(despesas.ErroDespesa):
                despesas.recusar(x, "", "Ana")
            despesas.recusar(x, "Recibo sem CNPJ", "Ana")
            self.assertEqual(x.status, "recusada")
            # despesa sem OS: vai para as despesas da empresa no DRE
            c = db.session.get(Colaborador, cid)
            y = despesas.lancar(c, {"valor": "45,50", "categoria": "alimentacao"}, ("almoco.jpg", recibo()))
            despesas.aprovar(y, "Ana")
            db.session.commit()
            col = dre_mensal.mes(hoje().replace(day=1), db.session.get(Empresa, self.e1))
            self.assertEqual(col["despesas"].get(despesas.CAT_GERAL), Decimal("45.50"))

    def test_validacoes_e_isolamento(self):
        cid, oid = self._base()
        with usar_empresa(self.e1):
            c = db.session.get(Colaborador, cid)
            with mock.patch("erp.services.correspondencia.ia_ligada", return_value=False):
                with self.assertRaises(despesas.ErroDespesa):  # sem IA e sem valor
                    despesas.lancar(c, {}, ("r.jpg", recibo()))
                with self.assertRaises(despesas.ErroDespesa):  # sem recibo
                    despesas.lancar(c, {"valor": "10"}, None)
                with self.assertRaises(despesas.ErroDespesa):  # data no futuro
                    despesas.lancar(c, {"valor": "10", "data": (hoje() + timedelta(days=2)).isoformat()},
                                    ("r.jpg", recibo()))
                with self.assertRaises(despesas.ErroDespesa):  # tipo de arquivo
                    despesas.lancar(c, {"valor": "10"}, ("r.exe", b"MZ"))
                x = despesas.lancar(c, {"valor": "10"}, ("r.jpg", recibo()))
            db.session.commit()
            did = x.id
        # outro colaborador (sem ser o financeiro) não vê; outra empresa também não
        u2 = Usuario(nome="Outro", email="outro@x.com", papel="vendedor", empresa_id=self.e1)
        u2.definir_senha("senha12345")
        db.session.add(u2)
        db.session.commit()
        self.assertEqual(self.cliente_http("outro@x.com").get(f"/despesas/{did}/recibo").status_code, 404)
        self.assertEqual(self.cliente_http("dois@x.com").get(f"/despesas/{did}/recibo").status_code, 404)
        # usuário sem cadastro de colaborador não lança pelo Meu espaço
        o = self.cliente_http("outro@x.com")
        self.assertEqual(o.post("/despesas/minha", data={"_csrf": o.token}).status_code, 403)


class TestEmailDeTeste(BaseAlmox):
    def test_botao_testar_email(self):
        h = self.cliente_http("um@x.com")
        r = h.post("/config/saude", data={"_csrf": h.token, "acao": "testar_email"}, follow_redirects=True)
        self.assertIn("não saiu", r.get_data(as_text=True))  # sem SMTP
        self.app.config["SMTP_HOST"] = "smtp.teste"
        with mock.patch("erp.services.correio.enviar") as enviar:
            r = h.post("/config/saude", data={"_csrf": h.token, "acao": "testar_email"}, follow_redirects=True)
            self.assertEqual(enviar.call_args.args[0], "um@x.com")
        self.assertIn("E-mail de teste enviado", r.get_data(as_text=True))
