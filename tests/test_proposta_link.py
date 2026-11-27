"""Aceite da proposta pelo link: o cliente vê, baixa o PDF e aprova (ou recusa) sem login; ao aprovar, o valor é
fixado, o material é reservado, a cotação do que falta é aberta e quem cuida das OS é avisado."""
import re
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from werkzeug.datastructures import MultiDict

from erp.models import Cliente, Cotacao, OrdemServico, ReservaMaterial, db
from erp.services import almox, orcamento as orc, proposta as svc, webpush
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestPropostaLink(BaseAlmox):
    def montar(self, validade=15):
        with usar_empresa(self.e1):
            cant = self.material(nome="Cantoneira", codigo="CANT", custo_medio=Decimal(12))
            almox.estoque.movimentar(cant, 10, "cadastro", custo=Decimal(12))
            cli = Cliente(nome="Construtora Alfa", telefone="(19) 99999-1234", email="obra@alfa.com.br")
            db.session.add(cli)
            db.session.flush()
            o = almox.nova_os("Escada metálica", "Ana", cliente_id=cli.id)
            orc.salvar_orcamento(o, MultiDict({"novos": "1", "novo_0_grupo": "material", "novo_0_produto": "CANT",
                                               "novo_0_qtd": "30", "valor_venda": "4.800"}))
            o.proposta_escopo, o.proposta_prazo, o.proposta_validade = "Escada com guarda-corpo.", "20 dias", validade
            db.session.commit()
            return o.id

    def link(self, h, oid):
        r = h.post(f"/os/{oid}/orcamento", data={"_csrf": h.token, "acao": "link_proposta"}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("Link da proposta pronto", html)
        return re.search(r'id="link-proposta" class="mt" value="([^"]+)"', html).group(1), html

    def test_cliente_aprova_pelo_link(self):
        oid = self.montar()
        h = self.cliente_http("um@x.com")
        url, html = self.link(h, oid)
        self.assertIn("wa.me/5519999991234", html)
        self.assertIn("Aguardando o cliente", html)
        caminho = url.split("localhost", 1)[1]
        c = self.app.test_client()  # o cliente, sem login
        r = c.get(caminho)
        pagina = r.get_data(as_text=True)
        self.assertEqual(r.headers["X-Robots-Tag"], "noindex, nofollow")
        for texto in ("Escada metálica", "R$ 4.800,00", "Escada com guarda-corpo.", "Aprovar a proposta"):
            self.assertIn(texto, pagina)
        self.assertNotIn("Cantoneira", pagina)  # custo/material do orçamento não aparecem
        self.assertNotIn("style=", pagina)
        pdf = c.get(caminho + "/pdf")
        self.assertEqual((pdf.status_code, pdf.mimetype), (200, "application/pdf"))
        csrf = re.search(r'name="_csrf" value="([^"]+)"', pagina).group(1)
        # sem marcar "li e aprovo", não aprova
        r = c.post(caminho, data={"_csrf": csrf, "acao": "aceitar", "nome": "Carlos Souza"}, follow_redirects=True)
        self.assertIn("Marque", r.get_data(as_text=True))
        with mock.patch.object(webpush.requests, "post"):
            r = c.post(caminho, data={"_csrf": csrf, "acao": "aceitar", "nome": "Carlos Souza", "doc": "engenheiro",
                                      "concordo": "1", "obs": "Entregar na portaria 2"}, follow_redirects=True)
        self.assertIn("Proposta aprovada", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            self.assertEqual((o.proposta_resposta, o.proposta_resposta_nome, o.proposta_resposta_doc),
                             ("aceita", "Carlos Souza", "engenheiro"))
            self.assertEqual(o.valor_venda, Decimal(4800))
            self.assertTrue(o.proposta_resposta_ip)
            self.assertEqual(ReservaMaterial.query.filter_by(os_id=oid).one().quantidade, Decimal(10))  # o que tinha
            c1 = Cotacao.query.filter_by(os_id=oid).one()
            self.assertEqual(c1.itens[0].quantidade, Decimal(20))  # 30 orçados − 10 no estoque
            eventos = " ".join(e.texto for e in o.eventos)
            self.assertIn("Proposta APROVADA pelo cliente: Carlos Souza (engenheiro)", eventos)
        # não dá para responder de novo
        r = c.post(caminho, data={"_csrf": csrf, "acao": "recusar", "nome": "Outro"}, follow_redirects=True)
        self.assertIn("já foi respondida", r.get_data(as_text=True))
        html = h.get(f"/os/{oid}/orcamento").get_data(as_text=True)
        self.assertIn("Aprovada", html)
        self.assertIn("Entregar na portaria 2", html)

    def test_recusa_vencida_e_valor_mudou(self):
        oid = self.montar(validade=5)
        h = self.cliente_http("um@x.com")
        url, _ = self.link(h, oid)
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            token = o.proposta_token
            o.valor_venda = Decimal(5200)
            db.session.commit()
            self.assertTrue(svc.valor_mudou(o))
        html = h.get(f"/os/{oid}/orcamento").get_data(as_text=True)
        self.assertIn("valor mudou", html)
        c = self.app.test_client()
        self.assertIn("R$ 4.800,00", c.get(f"/proposta/{token}").get_data(as_text=True))  # o que foi enviado
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            o.proposta_enviada_em -= timedelta(days=10)
            db.session.commit()
        pagina = c.get(f"/proposta/{token}").get_data(as_text=True)
        self.assertIn("prazo de validade desta proposta passou", pagina)
        self.assertNotIn("Aprovar a proposta", pagina)
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            with self.assertRaises(svc.ErroProposta):
                svc.responder(o, True, "Carlos")
            svc.responder(o, False, "Carlos Souza", obs="Preço acima do orçado")
            db.session.commit()
            self.assertEqual(o.proposta_resposta, "recusada")
            self.assertFalse(Cotacao.query.filter_by(os_id=oid).first())
        # ajustou e mandou de novo: link novo, o antigo deixa de valer
        url2, _ = self.link(h, oid)
        self.assertNotEqual(url, url2)
        self.assertEqual(c.get(f"/proposta/{token}").status_code, 404)
        self.assertIn("R$ 5.200,00", c.get(url2.split("localhost", 1)[1]).get_data(as_text=True))

    def test_sem_cliente_nao_gera_link(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Manutenção", "Ana", interna=True)
            db.session.commit()
            with self.assertRaises(svc.ErroProposta):
                svc.gerar_link(o)
        self.assertEqual(self.app.test_client().get("/proposta/nao-existe-1234567890123").status_code, 404)
