"""Pedido de preço automático: link do fornecedor (sem login), resposta digitada, orçamento lido pela IA
(simulada), e-mail por SMTP (simulado), WhatsApp e isolamento entre empresas."""
import io
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from erp.models import Cotacao, CotacaoFornecedor, Fornecedor, OSAnexo, db
from erp.services import almox, correspondencia, cotacao, pedido_preco as svc
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


def resposta(dados):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(dados))], stop_reason="end_turn")


class TestPedidoPreco(BaseAlmox):
    def setUp(self):
        super().setUp()
        self.app.config.update(IA_LIGADA=True, IA_SINCRONO=True, SERVER_NAME="erp.teste")

    def montar(self):
        cant = self.material()  # metros, barra de 6 m, 1,2 kg/m
        disco = self.material(nome="Disco 7", descricao_tecnica="DISCO DE CORTE 7 X 1/16 X 7/8", unidade="UN",
                              tipo="consumivel", formato="", comprimento_padrao=None, peso_unitario=None)
        o = almox.nova_os("Escada", "Ana")
        c = cotacao.nova(o, "Ana")
        a = cotacao.incluir(c, cant, Decimal(60))
        b = cotacao.incluir(c, disco, Decimal(20))
        f1 = Fornecedor(nome="Aço Forte", telefone="(19) 99876-5432", email="vendas@acoforte.com.br", contato="Carlos Silva")
        f2 = Fornecedor(nome="Ferragens Sul")
        db.session.add_all([f1, f2])
        db.session.flush()
        x1, x2 = cotacao.adicionar_fornecedor(c, f1), cotacao.adicionar_fornecedor(c, f2)
        db.session.commit()
        return c, a, b, x1, x2

    def test_link_whatsapp_e_mensagem(self):
        with self.app.app_context(), usar_empresa(self.e1):
            c, a, b, x1, x2 = self.montar()
            url = svc.link(x1)
            self.assertTrue(url.startswith("http://erp.teste/cotar/"))
            self.assertGreaterEqual(len(x1.token), 40)
            self.assertNotEqual(x1.token, svc.garantir_token(x2))
            texto = svc.mensagem(c, x1, url)
            self.assertIn("Olá, Carlos", texto)
            self.assertIn(url, texto)
            self.assertTrue(svc.whatsapp_url(x1, texto).startswith("https://wa.me/5519998765432?text="))
            self.assertTrue(svc.whatsapp_url(x2, texto).startswith("https://wa.me/?text="))  # sem telefone
            self.assertEqual(svc.numero_whatsapp("019 3333-4444"), "551933334444")

    def test_fornecedor_responde_pelo_link_sem_login(self):
        with usar_empresa(self.e1):
            c, a, b, x1, x2 = self.montar()
            token = svc.garantir_token(x1)
            db.session.commit()
            cid, aid, bid, fid = c.id, a.id, b.id, x1.fornecedor_id
        h = self.app.test_client()  # sem login
        r = h.get(f"/cotar/{token}")
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertIn('CANTONEIRA L 1" X 1/8"', html.replace("&#34;", '"'))
        self.assertNotIn("Escada", html)  # nada da OS/cliente
        self.assertNotIn("Ferragens Sul", html)  # nem os outros fornecedores
        self.assertNotIn("style=", html)
        import re
        csrf = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
        r = h.post(f"/cotar/{token}", data={"_csrf": csrf, "acao": "precos", f"preco_{aid}": "15,50", f"ipi_{aid}": "5",
                                            f"obs_{aid}": "barra de 6 m a 93,00", f"preco_{bid}": "",
                                            "frete": "80", "condicao": "28", "prazo": "3", "validade": "10",
                                            "observacoes": "Entrega em Campinas"}, follow_redirects=True)
        self.assertIn("Preços enviados", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            c = db.session.get(Cotacao, cid)
            x = next(y for y in c.fornecedores if y.fornecedor_id == fid)
            pr = next(p for p in next(i for i in c.itens if i.id == aid).precos if p.fornecedor_id == fid)
            self.assertEqual((pr.preco, pr.ipi_pct, pr.origem), (Decimal("15.5"), Decimal(5), "fornecedor"))
            self.assertEqual((x.frete, x.condicao, x.prazo_entrega, x.validade), (Decimal(80), "28", 3, 10))
            self.assertIsNotNone(x.respondido_em)
            self.assertIsNotNone(x.aberto_em)
            self.assertIn("Aço Forte respondeu pelo link", " ".join(e.texto for e in c.os.eventos))
            m = cotacao.matriz(c)
            self.assertEqual(m["linhas"][0]["precos"][fid]["origem"], "fornecedor")
            # o comprador mexe no preço: deixa de ser "do fornecedor"
            from werkzeug.datastructures import MultiDict
            cotacao.salvar(c, MultiDict({f"preco_{aid}_{fid}": "15", f"ipi_{aid}_{fid}": "5"}))
            self.assertEqual(pr.origem, "")
            c.status = "fechada"
            db.session.commit()
        html = h.get(f"/cotar/{token}").get_data(as_text=True)
        self.assertIn("já foi encerrada", html)
        self.assertNotIn("Enviar preços", html)
        self.assertEqual(h.get("/cotar/token-que-nao-existe-1234567890").status_code, 404)

    def test_token_nao_vaza_entre_empresas(self):
        with usar_empresa(self.e1):
            c, a, b, x1, x2 = self.montar()
            token = svc.garantir_token(x1)
            db.session.commit()
        h = self.cliente_http("dois@x.com")  # logado na outra empresa
        r = h.get(f"/cotar/{token}")
        self.assertEqual(r.status_code, 200)  # o link funciona (é do fornecedor)…
        with usar_empresa(self.e2):  # …mas a empresa 2 continua sem ver a cotação
            self.assertEqual(Cotacao.query.count(), 0)

    def test_orcamento_do_fornecedor_lido_pela_ia(self):
        with self.app.app_context(), usar_empresa(self.e1):
            c, a, b, x1, x2 = self.montar()
            lido = {"precos": [{"item_id": a.id, "preco_unidade_estoque": 14.95, "ipi_pct": 0,
                                "como_cotado": "R$ 89,70 a barra de 6 m", "observacao": ""},
                               {"item_id": b.id, "preco_unidade_estoque": None, "ipi_pct": 0, "como_cotado": "",
                                "observacao": "não trabalha com disco"},
                               {"item_id": 999999, "preco_unidade_estoque": 1, "ipi_pct": 0, "como_cotado": "",
                                "observacao": ""}],
                    "frete": 0, "condicao": "30/60", "prazo_entrega_dias": 5, "validade_dias": 7,
                    "observacoes": "Preço à vista 3% menor."}
            with mock.patch.object(correspondencia, "chamar", return_value=resposta(lido)) as chamada:
                comecou = svc.receber_orcamento(c, x2, "orcamento.pdf", b"%PDF-1.4 orc", "", "Ana")
                db.session.commit()
            self.assertTrue(comecou)
            blocos = chamada.call_args.args[1][0]["content"]
            self.assertEqual(blocos[0]["type"], "document")
            self.assertIn(f"item_id {a.id}", blocos[-1]["text"])
            self.assertIn("nossa unidade: M", blocos[-1]["text"])
            self.assertEqual(c.ia_situacao, "")
            pr = next(p for p in a.precos if p.fornecedor_id == x2.fornecedor_id)
            self.assertEqual((pr.preco, pr.origem), (Decimal("14.95"), "ia"))
            self.assertIn("barra de 6 m", pr.obs)
            self.assertFalse(any(p.fornecedor_id == x2.fornecedor_id for p in b.precos))
            self.assertEqual((x2.frete, x2.condicao, x2.prazo_entrega, x2.validade), (Decimal(0), "30/60", 5, 7))
            self.assertIn("IA: Preço à vista", x2.resposta_obs)
            self.assertEqual(db.session.get(OSAnexo, x2.resposta_anexo_id).nome, "orcamento.pdf")
            with self.assertRaises(svc.ErroPedido):
                svc.receber_orcamento(c, x2, "virus.exe", b"MZ", "", "Ana")

    def test_portal_com_arquivo_e_ia_ocupada(self):
        with usar_empresa(self.e1):
            c, a, b, x1, x2 = self.montar()
            token = svc.garantir_token(x1)
            c.ia_situacao, c.ia_inicio = "pesquisando preços", __import__("erp.models", fromlist=["x"]).agora_utc()
            db.session.commit()
            cid = c.id
        h = self.app.test_client()
        html = h.get(f"/cotar/{token}").get_data(as_text=True)
        import re
        csrf = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
        r = h.post(f"/cotar/{token}", data={"_csrf": csrf, "acao": "arquivo",
                                            "arquivo": (io.BytesIO(b"%PDF-1.4 x"), "proposta.pdf")},
                   content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("Recebemos o seu orçamento", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            x = CotacaoFornecedor.query.filter_by(token=token).one()
            self.assertIsNotNone(x.resposta_anexo_id)  # guardado para ler depois
            self.assertIsNotNone(x.respondido_em)
            self.assertIn("falta ler", " ".join(e.texto for e in db.session.get(Cotacao, cid).os.eventos))

    def test_email_smtp_e_tela_do_comprador(self):
        self.app.config.update(SMTP_HOST="smtp.teste", SMTP_USUARIO="compras@empresa.com", SMTP_SENHA="x")
        with usar_empresa(self.e1):
            c, a, b, x1, x2 = self.montar()
            cid = c.id
        h = self.cliente_http("um@x.com")
        html = h.get(f"/compras/cotacoes/{cid}").get_data(as_text=True)
        for texto in ("Pedir preço aos fornecedores", "Enviar por e-mail a todos", "/cotar/", "Copiar link"):
            self.assertIn(texto, html)
        with mock.patch("smtplib.SMTP") as smtp:
            r = h.post(f"/compras/cotacoes/{cid}", data={"_csrf": h.token, "acao": "email-todos"},
                       follow_redirects=True)
        enviada = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(enviada["To"], "vendas@acoforte.com.br")  # só quem tem e-mail
        self.assertIn("/cotar/", enviada.get_content())
        self.assertIn("Aço Forte", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            x = CotacaoFornecedor.query.filter_by(fornecedor_id=Fornecedor.query.filter_by(nome="Aço Forte").one().id).one()
            self.assertIsNotNone(x.pedido_em)
            fid2 = Fornecedor.query.filter_by(nome="Ferragens Sul").one().id
        r = h.get(f"/compras/cotacoes/{cid}/pedir/{fid2}/whatsapp")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].startswith("https://wa.me/?text="))
        with usar_empresa(self.e1):
            self.assertIsNotNone(CotacaoFornecedor.query.filter_by(fornecedor_id=fid2).one().pedido_em)
        # resposta colada do WhatsApp, lida pela IA
        lido = {"precos": [], "frete": None, "condicao": "", "prazo_entrega_dias": None, "validade_dias": None,
                "observacoes": ""}
        with usar_empresa(self.e1):
            aid = Cotacao.query.one().itens[0].id
        lido["precos"] = [{"item_id": aid, "preco_unidade_estoque": 16, "ipi_pct": 0, "como_cotado": "", "observacao": ""}]
        with mock.patch.object(correspondencia, "chamar", return_value=resposta(lido)):
            h.post(f"/compras/cotacoes/{cid}", data={"_csrf": h.token, "acao": f"resposta-{fid2}",
                                                     f"texto_{fid2}": "cantoneira 96 a barra"})
        html = h.get(f"/compras/cotacoes/{cid}").get_data(as_text=True)
        self.assertIn(">IA</span>", html)
        self.assertIn("respondeu", html)
