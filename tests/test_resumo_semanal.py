"""Resumo da semana: partes por permissão, página, e a rotina de segunda (notificação e e-mail, uma vez só)."""
from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock

from erp.models import AvisoEnviado, Lancamento, Usuario, db
from erp.services import almox, resumo_semanal
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestResumoSemanal(BaseAlmox):
    def test_montar_e_pagina(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Portão", "Ana", previsao=hoje() - timedelta(days=2))
            de, ate = resumo_semanal.semana_passada()
            db.session.add(Lancamento(tipo="receber", descricao="OS", valor=Decimal("900"), vencimento=de,
                                      pago_em=de, valor_pago=Decimal("900")))
            db.session.commit()
            dono = Usuario.query.filter_by(email="um@x.com").one()
            r = resumo_semanal.montar(dono)
            self.assertEqual([p["titulo"] for p in r["partes"]], ["Produção", "Propostas", "Caixa", "Compras e estoque"])
            self.assertEqual((de.weekday(), (ate - de).days), (0, 6))
            self.assertIn("1 OS atrasada(s)", resumo_semanal.texto_curto(r))
            self.assertIn("recebido R$ 900,00", resumo_semanal.texto_email(r, "https://erp"))
            self.assertIn("https://erp/relatorios/resumo-semanal", resumo_semanal.texto_email(r, "https://erp"))
            self.assertIn(f"OS {o.numero}", r["partes"][0]["itens"][0]["detalhe"])
        h = self.cliente_http("um@x.com")
        html = h.get("/relatorios/resumo-semanal").get_data(as_text=True)
        self.assertIn("1 OS atrasada(s)", html)
        self.assertNotIn("style=", html)
        self.usuario("almoxarife", "alm@x.com")
        self.assertEqual(self.cliente_http("alm@x.com").get("/relatorios/resumo-semanal").status_code, 302)

    def test_rotina_segunda_uma_vez(self):
        self.app.config["SMTP_HOST"] = "smtp.exemplo"
        with usar_empresa(self.e1):
            almox.nova_os("Portão", "Ana", previsao=hoje() - timedelta(days=2))
            db.session.commit()
        d = hoje() - timedelta(days=hoje().weekday())  # segunda desta semana
        segunda = datetime.combine(d, datetime.min.time())
        with mock.patch("erp.services.correio.smtplib.SMTP") as smtp, usar_empresa(self.e1):
            self.assertEqual(resumo_semanal.rotina(segunda + timedelta(hours=6)), [])  # cedo
            self.assertEqual(resumo_semanal.rotina(segunda + timedelta(days=1, hours=8)), [])  # terça
            linhas = resumo_semanal.rotina(segunda + timedelta(hours=8), "https://erp")
            db.session.commit()
            self.assertIn("e-mail", linhas[0])
            msg = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
            self.assertEqual(msg["To"], "um@x.com")
            self.assertIn("OS atrasada", msg.get_content())
            self.assertEqual(resumo_semanal.rotina(segunda + timedelta(hours=9)), [])  # não repete
            self.assertEqual(AvisoEnviado.query.filter(AvisoEnviado.chave.like("resumo_semanal:%")).count(), 1)
