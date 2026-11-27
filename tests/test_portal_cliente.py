"""Acompanhamento da obra pelo cliente: link sem login, etapa, só o que foi marcado para o cliente, arquivos protegidos,
assinatura na tela e termo de entrega."""
import base64
import io
import re
from unittest import mock

from PIL import Image, ImageDraw

from erp.models import Cliente, OrdemServico, OSAnexo, OSEvento, db
from erp.services import almox, anexos, portal, webpush
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox
from tests.test_anexos import foto


def assinatura(em_branco=False):
    img = Image.new("RGBA", (900, 300), (0, 0, 0, 0))
    if not em_branco:
        d = ImageDraw.Draw(img)
        d.line([(80, 200), (200, 80), (320, 220), (520, 90), (760, 180)], fill=(10, 42, 107, 255), width=6)
    saida = io.BytesIO()
    img.save(saida, "PNG")
    return "data:image/png;base64," + base64.b64encode(saida.getvalue()).decode()


class TestPortalCliente(BaseAlmox):
    def montar(self):
        with usar_empresa(self.e1):
            cli = Cliente(nome="Construtora Alfa", telefone="(19) 99999-1234")
            db.session.add(cli)
            db.session.flush()
            o = almox.nova_os("Mezanino do galpão", "Ana", cliente_id=cli.id)
            o.valor_venda = 48000
            visivel = anexos.anexar(o, "estrutura.jpg", foto(800, 600), "estrutura montada", "Ana")
            interno = anexos.anexar(o, "nota_aco.pdf", b"%PDF-1.4 nota", "nota do aço (interna)", "Ana")
            db.session.commit()
            return o.id, visivel.id, interno.id

    def test_link_etapa_e_o_que_o_cliente_ve(self):
        oid, vid, iid = self.montar()
        h = self.cliente_http("um@x.com")
        r = h.post(f"/os/{oid}", data={"_csrf": h.token, "acao": "acomp_link"}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("Link de acompanhamento pronto", html)
        self.assertIn("wa.me/5519999991234", html)
        url = re.search(r'id="link-acomp" class="mt" value="([^"]+)"', html).group(1).split("localhost", 1)[1]
        h.post(f"/os/{oid}/anexos", data={"_csrf": h.token, "acao": "cliente", "anexo": vid})
        h.post(f"/os/{oid}", data={"_csrf": h.token, "acao": "acomp_etapa", "etapa": "fabricacao"})
        h.post(f"/os/{oid}", data={"_csrf": h.token, "acao": "anotar", "texto": "Vigas soldadas, pintura na sexta",
                                   "cliente": "1"})
        h.post(f"/os/{oid}", data={"_csrf": h.token, "acao": "anotar", "texto": "Faltou 1 chapa 3/16 (interno)"})
        c = self.app.test_client()  # o cliente, sem login
        pagina = c.get(url).get_data(as_text=True)
        for t in ("Mezanino do galpão", "Etapa atual: <b>Fabricação</b>", "Vigas soldadas, pintura na sexta",
                  "estrutura montada", "Recebimento da obra"):
            self.assertIn(t, pagina)
        for t in ("Faltou 1 chapa", "nota do aço", "48.000", "nota_aco"):
            self.assertNotIn(t, pagina)
        self.assertNotIn("style=", pagina)
        self.assertEqual(c.get(f"{url}/arquivo/{vid}").status_code, 200)
        self.assertEqual(c.get(f"{url}/arquivo/{iid}").status_code, 404)  # o interno não sai pelo link
        self.assertEqual(c.get("/acompanhar/token-que-nao-existe-12345678901").status_code, 404)
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            self.assertIsNotNone(o.acomp_aberto_em)
            with self.assertRaises(portal.ErroPortal):
                portal.mudar_etapa(o, "entregue")  # entregue só com a assinatura

    def test_assinatura_e_termo(self):
        oid, vid, iid = self.montar()
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            token = portal.gerar_link(o)
            db.session.commit()
        c = self.app.test_client()
        pagina = c.get(f"/acompanhar/{token}").get_data(as_text=True)
        csrf = re.search(r'name="_csrf" value="([^"]+)"', pagina).group(1)
        r = c.post(f"/acompanhar/{token}", data={"_csrf": csrf, "nome": "Carlos Souza", "assinatura": assinatura(True)},
                   follow_redirects=True)
        self.assertIn("ficou em branco", r.get_data(as_text=True))
        r = c.post(f"/acompanhar/{token}", data={"_csrf": csrf, "nome": "Carlos Souza", "assinatura": "data:image/png;base64,AAAA"},
                   follow_redirects=True)
        self.assertIn("inválida", r.get_data(as_text=True))
        with mock.patch.object(webpush.requests, "post"):
            r = c.post(f"/acompanhar/{token}", data={"_csrf": csrf, "nome": "Carlos Souza", "doc": "engenheiro",
                                                     "obs": "recebido sem pendências", "assinatura": assinatura()},
                       follow_redirects=True)
        pagina = r.get_data(as_text=True)
        self.assertIn("Entrega confirmada", pagina)
        self.assertIn("Termo de entrega assinado", pagina)
        self.assertNotIn("Recebimento da obra", pagina)
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            self.assertEqual((o.entrega_nome, o.entrega_doc, o.acomp_etapa), ("Carlos Souza", "engenheiro", "entregue"))
            self.assertTrue(o.entrega_assinatura.startswith(b"\x89PNG"))
            termo = OSAnexo.query.filter_by(os_id=oid, nome=f"termo_entrega_os_{o.numero}.pdf").one()
            self.assertTrue(termo.visivel_cliente)
            self.assertTrue(termo.conteudo.startswith(b"%PDF"))
            self.assertIn("Entrega assinada pelo cliente: Carlos Souza (engenheiro)",
                          " ".join(e.texto for e in OSEvento.query.filter_by(os_id=oid)))
            with self.assertRaises(portal.ErroPortal):
                portal.assinar(o, "Outro", "", "", assinatura())
            tid = termo.id
        self.assertEqual(c.get(f"/acompanhar/{token}/arquivo/{tid}").mimetype, "application/pdf")
        h = self.cliente_http("um@x.com")
        self.assertIn("assinado por <b>Carlos Souza</b>", h.get(f"/os/{oid}").get_data(as_text=True))

    def test_so_os_de_cliente(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Manutenção", "Ana", interna=True)
            db.session.commit()
            with self.assertRaises(portal.ErroPortal):
                portal.gerar_link(o)
        self.usuario("almoxarife", "alm@x.com")
        oid, vid, iid = self.montar()
        a = self.cliente_http("alm@x.com")
        self.assertEqual(a.post(f"/os/{oid}", data={"_csrf": a.token, "acao": "acomp_link"}).status_code, 403)
