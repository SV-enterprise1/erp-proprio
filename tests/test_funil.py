"""Funil de propostas: etapas de cada OS, taxa de aprovação, valor em aberto, tempo de resposta, motivos, por cliente
e a resposta registrada por telefone/e-mail."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from erp.models import Cliente, OrdemServico, agora_utc, db
from erp.services import almox, funil as svc, proposta, webpush
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestFunil(BaseAlmox):
    def os_(self, cli, nome, valor):
        o = almox.nova_os(nome, "Ana", cliente_id=cli.id)
        o.valor_venda = Decimal(valor)
        return o

    def montar(self):
        with usar_empresa(self.e1), mock.patch.object(webpush.requests, "post"):
            a, b = Cliente(nome="Construtora Alfa"), Cliente(nome="Indústria Beta")
            db.session.add_all([a, b])
            db.session.flush()
            rascunho = self.os_(a, "Mezanino", 20000)
            enviada = self.os_(a, "Escada", 5000)
            proposta.gerar_link(enviada)
            aberta = self.os_(b, "Portão", 3000)
            proposta.gerar_link(aberta)
            aberta.proposta_aberta_em = agora_utc()
            aprovada = self.os_(a, "Cobertura", 40000)
            proposta.gerar_link(aprovada)
            aprovada.proposta_enviada_em = agora_utc() - timedelta(days=4)
            proposta.responder(aprovada, True, "Carlos")
            recusada = self.os_(b, "Guarda-corpo", 8000)
            proposta.gerar_link(recusada)
            recusada.proposta_enviada_em = agora_utc() - timedelta(days=2)
            proposta.responder(recusada, False, "Bia", obs="Preço acima do concorrente")
            vencida = self.os_(b, "Rampa", 6000)
            vencida.proposta_validade = 5
            proposta.gerar_link(vencida)
            vencida.proposta_enviada_em = agora_utc() - timedelta(days=10)
            interna = almox.nova_os("Manutenção da serra", "Ana", interna=True)
            db.session.commit()
            return {k: v.id for k, v in locals().items() if isinstance(v, OrdemServico)}

    def test_etapas_e_indicadores(self):
        ids = self.montar()
        with usar_empresa(self.e1):
            r = svc.painel(hoje() - timedelta(days=30), hoje())
            etapa = {x["o"].id: k for k, lista in r["colunas"].items() for x in lista}
            self.assertEqual(etapa, {ids["rascunho"]: "orcamento", ids["enviada"]: "enviada", ids["aberta"]: "aberta",
                                     ids["aprovada"]: "aprovada", ids["recusada"]: "recusada",
                                     ids["vencida"]: "vencida"})  # a interna fica de fora
            self.assertEqual(r["conversao"], 33)  # 1 aprovada de 3 decididas (aprovada, recusada, vencida)
            self.assertEqual(r["conversao_valor"], 74)  # 40.000 de 54.000
            self.assertEqual(r["em_aberto"], Decimal(8000))  # enviada + aberta
            self.assertEqual(r["tot"]["aprovada"]["valor"], Decimal(40000))
            self.assertEqual(r["tempo_resposta"], 3.0)  # 4 dias e 2 dias
            self.assertEqual([m["motivo"] for m in r["motivos"]], ["Preço acima do concorrente"])
            alfa = next(c for c in r["clientes"] if c["nome"] == "Construtora Alfa")
            self.assertEqual((alfa["enviadas"], alfa["aprovadas"], alfa["taxa"]), (2, 1, 50))
            so_beta = svc.painel(hoje() - timedelta(days=30), hoje(), Cliente.query.filter_by(nome="Indústria Beta").one().id)
            self.assertEqual(so_beta["total"], 3)

    def test_resposta_por_telefone(self):
        ids = self.montar()
        h = self.cliente_http("um@x.com")
        with mock.patch.object(webpush.requests, "post"):
            r = h.post(f"/os/{ids['vencida']}/orcamento", data={"_csrf": h.token, "acao": "resposta_aprovada",
                                                                 "resposta_obs": "aprovou por telefone"},
                       follow_redirects=True)
        self.assertIn("Resposta do cliente registrada", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, ids["vencida"])
            self.assertEqual(o.proposta_resposta, "aceita")  # vencida pelo link, mas o dono registrou o aceite
            self.assertIn("registrado por Dono Um", o.proposta_resposta_nome)
            self.assertEqual(svc.etapa(o), "aprovada")
            with self.assertRaises(svc.ErroFunil):
                svc.registrar_resposta(o, False, o.cliente)  # já respondida
            # proposta só em PDF (sem link) também pode ter a resposta registrada
            pdf = db.session.get(OrdemServico, ids["rascunho"])
            pdf.proposta_emitida_em = agora_utc()
            self.assertEqual(svc.etapa(pdf), "enviada")
            from erp.models import Usuario
            with mock.patch.object(webpush.requests, "post"):
                svc.registrar_resposta(pdf, False, Usuario.query.filter_by(email="um@x.com").one(), "desistiu da obra")
            self.assertEqual((svc.etapa(pdf), pdf.proposta_valor), ("recusada", Decimal(20000)))

    def test_tela_e_permissao(self):
        self.montar()
        h = self.cliente_http("um@x.com")
        html = h.get("/os/propostas").get_data(as_text=True)
        for texto in ("Funil de propostas", "TAXA DE APROVAÇÃO", "33%", "R$ 40.000,00", "Preço acima do concorrente",
                      "Aberta pelo cliente", "Construtora Alfa", 'class="funil"'):
            self.assertIn(texto, html)
        self.assertNotIn("style=", html)
        self.usuario("vendedor", "vend@x.com")
        self.assertEqual(self.cliente_http("vend@x.com").get("/os/propostas").status_code, 200)
        self.usuario("almoxarife", "alm@x.com")
        self.assertEqual(self.cliente_http("alm@x.com").get("/os/propostas").status_code, 302)
