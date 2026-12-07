"""Etiquetas com QR, romaneio de expedição (com a etapa expedição, assinatura, cancelamento, data book) e TV."""
import base64
import io

from pypdf import PdfReader

from erp.models import PecaOS, Romaneio, db
from erp.services import almox, producao
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox

def _png():
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGBA", (40, 20), (0, 0, 0, 255)).save(b, format="PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


PNG = _png()


class TestRomaneio(BaseAlmox):
    def _os(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Mezanino", "Ana")
            db.session.flush()
            producao.adicionar_pecas(o, "V1; Viga; 3; 100\nP1; Pilar; 2; 50", ["corte", "solda", "expedicao"])
            producao.adicionar_pecas(o, "C1; Chapa base; 4; 5", ["corte"])
            db.session.commit()
            return o.id

    def test_fluxo(self):
        oid = self._os()
        with usar_empresa(self.e1):
            from erp.models import OrdemServico
            o = db.session.get(OrdemServico, oid)
            v1, p1, c1 = (PecaOS.query.filter_by(marca=m).one() for m in ("V1", "P1", "C1"))
            producao.avancar(v1, "corte", 3)
            producao.avancar(v1, "solda", 2)
            producao.avancar(c1, "corte", 4)
            self.assertEqual((producao.disponivel(v1), producao.disponivel(p1), producao.disponivel(c1)), (2, 0, 4))
            with self.assertRaises(producao.ErroProducao):
                producao.criar_romaneio(o, {str(v1.id): "3"}, {})
            with self.assertRaises(producao.ErroProducao):
                producao.criar_romaneio(o, {str(v1.id): "0"}, {})
            r = producao.criar_romaneio(o, {str(v1.id): "2", str(c1.id): "1"}, {"motorista": "Zé"}, "Ana")
            self.assertEqual(producao.feito(v1)["expedicao"], 2)
            self.assertEqual((producao.disponivel(v1), producao.disponivel(c1)), (0, 3))
            self.assertEqual(producao.peso_romaneio(r), 205)
            texto = PdfReader(io.BytesIO(producao.romaneio_pdf(r))).pages[0].extract_text()
            self.assertIn("ROMANEIO", texto)
            self.assertIn("V1", texto)
            # cancelar devolve à expedição
            producao.cancelar_romaneio(r, "Ana")
            self.assertEqual(producao.feito(v1)["expedicao"], 0)
            self.assertEqual(producao.disponivel(c1), 4)
            r2 = producao.criar_romaneio(o, {str(v1.id): "2"}, {}, "Ana")
            with self.assertRaises(producao.ErroProducao):
                producao.receber_romaneio(r2, "Jo", PNG)
            with self.assertRaises(producao.ErroProducao):
                producao.receber_romaneio(r2, "João da Obra", "")
            producao.receber_romaneio(r2, "João da Obra", PNG)
            self.assertEqual(r2.status, "entregue")
            with self.assertRaises(producao.ErroProducao):
                producao.cancelar_romaneio(r2)
            db.session.commit()
            # etiquetas: uma por peça física (3 + 2 + 4 = 9) e uma por marca
            pdf = producao.etiquetas_pdf(o, PecaOS.query.all(), lambda p: f"https://x/peca/{p.id}")
            t = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
            self.assertIn("1/3", t)
            self.assertIn("4/4", t)
            self.assertIn("OS ", t)

    def test_telas(self):
        oid = self._os()
        with usar_empresa(self.e1):
            v1 = PecaOS.query.filter_by(marca="V1").one()
            producao.avancar(v1, "corte", 3)
            producao.avancar(v1, "solda", 3)
            db.session.commit()
            pid = v1.id
        h = self.cliente_http("um@x.com")
        r = h.get(f"/peca/{pid}")
        self.assertEqual(r.status_code, 302)
        foco = h.get(r.headers["Location"]).get_data(as_text=True)
        self.assertIn("card destaque", foco)
        e = h.get(f"/os/{oid}/pecas/etiquetas.pdf")
        self.assertEqual(e.mimetype, "application/pdf")
        self.assertEqual(len(PdfReader(io.BytesIO(e.data)).pages), 1)
        r = h.post(f"/os/{oid}/romaneios", data={"_csrf": h.token, f"q_{pid}": "3", "motorista": "Zé"})
        self.assertEqual(r.status_code, 302)
        with usar_empresa(self.e1):
            rom = Romaneio.query.one()
            rid = rom.id
        for url in (f"/os/{oid}/romaneios", f"/romaneio/{rid}", f"/os/{oid}/pecas", "/oficina"):
            x = h.get(url)
            self.assertEqual(x.status_code, 200, url)
            self.assertNotIn("style=", x.get_data(as_text=True))
        self.assertEqual(h.get(f"/romaneio/{rid}.pdf").mimetype, "application/pdf")
        h.post(f"/romaneio/{rid}", data={"_csrf": h.token, "acao": "receber", "nome": "João da Obra", "assinatura": PNG})
        self.assertEqual(h.get(f"/romaneio/{rid}/assinatura.png").status_code, 200)
        texto = "".join(pg.extract_text() for pg in PdfReader(io.BytesIO(h.get(f"/os/{oid}/databook.pdf").data)).pages)
        self.assertIn("Expedição", texto)
        self.assertIn("João da Obra", texto)
        # TV mostra as peças
        with usar_empresa(self.e1):
            from erp.services import painel_tv
            d = painel_tv.dados()
            self.assertEqual(len(d["oficina"]), 1)
        # outra empresa
        x = self.cliente_http("dois@x.com")
        for url in (f"/romaneio/{rid}", f"/romaneio/{rid}.pdf", f"/peca/{pid}", f"/os/{oid}/pecas/etiquetas.pdf"):
            self.assertEqual(x.get(url).status_code, 404, url)
