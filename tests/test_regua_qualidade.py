"""Régua de cobrança (lembretes por e-mail sem repetir, WhatsApp, pausa por cliente) e inspeção de qualidade com o
data book em PDF (também pelo portal do cliente)."""
import io
from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock

from PIL import Image

from erp.models import Cliente, CobrancaLembrete, Empresa, InspecaoItem, Lancamento, OrdemServico, db
from erp.services import almox, portal, qualidade, regua
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def foto():
    b = io.BytesIO()
    Image.new("RGB", (80, 60), (200, 80, 40)).save(b, "JPEG")
    return b.getvalue()


class TestRegua(BaseAlmox):
    def preparar(self):
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            e.regua_ligada = True
            e.pix_chave, e.pix_nome, e.pix_cidade = "12345678000195", "Metalurgica", "Piracicaba"
            com = Cliente(nome="Construtora Alfa", email="contas@alfa.com.br")
            sem = Cliente(nome="João Silva", telefone="19999991234")
            db.session.add_all([com, sem])
            db.session.flush()
            o = almox.nova_os("Escada", "Ana", cliente_id=com.id)
            ls = [Lancamento(tipo="receber", descricao="OS", valor=Decimal("1000"), cliente_id=com.id, os_id=o.id,
                             vencimento=hoje() + timedelta(days=3)),
                  Lancamento(tipo="receber", descricao="Portão", valor=Decimal("500"), cliente_id=sem.id,
                             vencimento=hoje() - timedelta(days=10)),
                  Lancamento(tipo="receber", descricao="fora da régua", valor=Decimal("70"), cliente_id=com.id,
                             vencimento=hoje() + timedelta(days=1)),
                  Lancamento(tipo="receber", descricao="pago", valor=Decimal("80"), cliente_id=com.id,
                             vencimento=hoje(), pago_em=hoje(), valor_pago=Decimal("80"))]
            db.session.add_all(ls)
            db.session.commit()
            return [l.id for l in ls], sem.id

    def test_rotina_email_sem_repetir(self):
        ids, _ = self.preparar()
        self.app.config["SMTP_HOST"] = "smtp.exemplo"
        manha = datetime.combine(hoje(), datetime.min.time()) + timedelta(hours=9)
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            pend = regua.pendentes(e)
            self.assertEqual({(p["l"].id, p["dias"]) for p in pend}, {(ids[0], -3), (ids[1], 10)})
            with mock.patch("erp.services.correio.smtplib.SMTP") as smtp:
                self.assertEqual(regua.rotina(manha - timedelta(hours=3)), [])  # antes das 8h
                self.assertEqual(regua.rotina(manha, "https://erp"), ["régua de cobrança: 1 e-mail(s)"])
                db.session.commit()
                self.assertEqual(regua.rotina(manha + timedelta(hours=1)), [])  # não repete
            msg = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
            self.assertEqual(msg["To"], "contas@alfa.com.br")
            corpo = msg.get_content()
            self.assertIn("vence em", corpo)
            self.assertIn("R$ 1.000,00", corpo)
            self.assertIn("br.gov.bcb.pix", corpo)
            # o cliente sem e-mail continua na lista, para o WhatsApp
            self.assertEqual([p["l"].id for p in regua.pendentes(e)], [ids[1]])
            _, texto = regua.mensagem(e, db.session.get(Lancamento, ids[1]), 10)
            self.assertIn("não identificamos o pagamento", texto)

    def test_tela_whatsapp_e_pausa(self):
        ids, sem_id = self.preparar()
        h = self.cliente_http("um@x.com")
        html = h.get("/financeiro/regua").get_data(as_text=True)
        self.assertIn("João Silva", html)
        self.assertIn("10 dia(s) depois do vencimento", html)
        self.assertNotIn("style=", html)
        r = h.post("/financeiro/regua", data={"_csrf": h.token, "acao": "whatsapp", "lancamento": ids[1], "dias": 10})
        self.assertTrue(r.headers["Location"].startswith("https://wa.me/5519999991234?text="))
        with usar_empresa(self.e1):
            x = CobrancaLembrete.query.filter_by(lancamento_id=ids[1]).one()
            self.assertEqual((x.canal, x.dias), ("whatsapp", 10))
        self.assertIn("whatsapp", h.get(f"/financeiro/cobranca/{ids[1]}").get_data(as_text=True))
        h.post("/financeiro/regua", data={"_csrf": h.token, "acao": "pausar", "cliente": sem_id})
        with usar_empresa(self.e1):
            self.assertTrue(db.session.get(Cliente, sem_id).regua_pausada)
        r = h.post("/financeiro/regua", data={"_csrf": h.token, "acao": "config", "dias": "-5, x"}, follow_redirects=True)
        self.assertIn("Dias da régua", r.get_data(as_text=True))
        h.post("/financeiro/regua", data={"_csrf": h.token, "acao": "config", "dias": "7 -1 0", "ligada": "1"})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(Empresa, self.e1).regua_dias, "-1,0,7")
        self.usuario("almoxarife", "alm@x.com")
        self.assertNotEqual(self.cliente_http("alm@x.com").get("/financeiro/regua").status_code, 200)


class TestQualidade(BaseAlmox):
    def test_checklist_nc_e_databook(self):
        with usar_empresa(self.e1):
            c = Cliente(nome="Construtora Alfa")
            db.session.add(c)
            db.session.flush()
            o = almox.nova_os("Escada da portaria", "Ana", cliente_id=c.id)
            db.session.commit()
            oid = o.id
        h = self.cliente_http("um@x.com")
        self.assertIn("Começar o checklist", h.get(f"/os/{oid}/qualidade").get_data(as_text=True))
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "iniciar"})
        with usar_empresa(self.e1):
            its = InspecaoItem.query.filter_by(os_id=oid).order_by(InspecaoItem.ordem).all()
            self.assertEqual(len(its), len(qualidade.modelo(None)))
            solda = next(i for i in its if i.etapa == "Solda")
        # não conforme sem descrição: recusa
        r = h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "salvar", "item": solda.id,
                                                 "resultado": "nc"}, follow_redirects=True)
        self.assertIn("descreva a não conformidade", r.get_data(as_text=True))
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "salvar", "item": solda.id, "resultado": "nc",
                                             "obs": "porosidade no cordão 3", "foto": (io.BytesIO(foto()), "solda.jpg")},
               content_type="multipart/form-data")
        html = h.get(f"/os/{oid}/qualidade").get_data(as_text=True)
        self.assertIn("com não conformidade", html)
        self.assertNotIn("style=", html)
        self.assertIn("com não conformidade", h.get(f"/os/{oid}").get_data(as_text=True))
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "salvar", "item": solda.id, "resultado": "ok",
                                             "obs": "refeito e liberado"})
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "adicionar", "etapa": "Solda",
                                             "novo_item": "Ensaio de líquido penetrante"})
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            r = qualidade.resumo(o)
            self.assertEqual((r["ok"], r["nc"], r["situacao"]), (1, 0, "em andamento"))
            novo = InspecaoItem.query.filter_by(os_id=oid, item="Ensaio de líquido penetrante").one()
            ordem_solda = [i.item for i in qualidade.itens(o) if i.etapa == "Solda"]
            self.assertEqual(ordem_solda[-1], novo.item)  # entra no fim da etapa Solda
            diario = " ".join(ev.texto for ev in o.eventos)
            self.assertIn("não conformidade corrigida", diario)
            self.assertIsNotNone(db.session.get(InspecaoItem, solda.id).anexo_id)
        pdf = h.get(f"/os/{oid}/databook.pdf")
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF"))
        self.assertGreater(len(pdf.data), 3000)
        # portal do cliente: só depois de liberar
        with usar_empresa(self.e1):
            token = portal.gerar_link(db.session.get(OrdemServico, oid))
            db.session.commit()
        anon = self.app.test_client()
        self.assertEqual(anon.get(f"/acompanhar/{token}/databook.pdf").status_code, 404)
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "portal"})
        self.assertIn("data book", anon.get(f"/acompanhar/{token}").get_data(as_text=True))
        self.assertTrue(anon.get(f"/acompanhar/{token}/databook.pdf").data.startswith(b"%PDF"))
        # quem só vê a OS não altera
        self.usuario("almoxarife", "alm@x.com")
        a = self.cliente_http("alm@x.com")
        self.assertEqual(a.post(f"/os/{oid}/qualidade", data={"_csrf": a.token, "acao": "iniciar"}).status_code, 403)
        self.assertEqual(a.get(f"/os/{oid}/qualidade").status_code, 200)

    def test_modelo_da_empresa(self):
        h = self.cliente_http("um@x.com")
        with usar_empresa(self.e1):
            o = almox.nova_os("Portão", "Ana")
            db.session.commit()
            oid = o.id
        r = h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "modelo", "modelo": "sem dois pontos"},
                   follow_redirects=True)
        self.assertIn("Etapa: item", r.get_data(as_text=True))
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "modelo",
                                             "modelo": "Galvanização: Espessura da camada\nPintura: Cor conforme RAL"})
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "iniciar"})
        with usar_empresa(self.e1):
            self.assertEqual([i.etapa for i in InspecaoItem.query.filter_by(os_id=oid).order_by(InspecaoItem.ordem)],
                             ["Galvanização", "Pintura"])
