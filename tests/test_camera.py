"""Câmera no app: foto direto nos anexos da OS e código de barras (saída de material, modo campo, cadastro)."""
from erp.models import db
from erp.services import almox
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestCamera(BaseAlmox):
    def test_codigo_lido_abre_o_material(self):
        with usar_empresa(self.e1):
            disco = self.material(nome="Disco 7", unidade="UN", formato="", comprimento_padrao=None,
                                  peso_unitario=None, ean="7891000031278", codigo="DSC7")
            outro = self.material(nome="Disco 9", unidade="UN", formato="", comprimento_padrao=None,
                                  peso_unitario=None, ean="7891000031279")
            o = almox.nova_os("Escada", "Ana")
            db.session.commit()
            did, oid = disco.id, o.id
        h = self.cliente_http("um@x.com")
        r = h.get(f"/almoxarifado/saida?q=7891000031278&lido=1&os={oid}")
        self.assertEqual(r.status_code, 302)
        self.assertIn(f"produto={did}", r.headers["Location"])
        self.assertIn(f"os={oid}", r.headers["Location"])
        self.assertEqual(h.get("/almoxarifado/saida?q=DSC7&lido=1").status_code, 302)  # código interno também
        r = h.get("/almoxarifado/saida?q=78910000312&lido=1")  # não exato: mostra a busca
        self.assertEqual(r.status_code, 200)
        html = h.get("/almoxarifado/saida").get_data(as_text=True)
        self.assertIn('data-ler-codigo="busca-q" data-enviar', html)
        self.assertIn('/static/leitor.js', html)
        self.assertIn('data-ler-codigo="campo-ean"', h.get(f"/produtos/{did}").get_data(as_text=True))
        d = h.get("/api/campo/dados").get_json()
        self.assertTrue({p["ean"] for p in d["produtos"]} >= {"7891000031278", "7891000031279"})

    def test_foto_direto_nos_anexos_e_arquivos_no_app(self):
        with usar_empresa(self.e1):
            oid = almox.nova_os("Escada", "Ana").id
            db.session.commit()
        h = self.cliente_http("um@x.com")
        html = h.get(f"/os/{oid}").get_data(as_text=True)
        self.assertIn('capture="environment" data-enviar-ao-escolher', html)
        self.assertNotIn("style=", html)
        sw = self.app.test_client().get("/sw.js").get_data(as_text=True)
        self.assertIn('"/static/leitor.js"', sw)
        self.assertIn('"/static/vendor/zxing.min.js"', sw)
        self.assertEqual(self.app.test_client().get("/static/vendor/zxing.min.js").status_code, 200)
