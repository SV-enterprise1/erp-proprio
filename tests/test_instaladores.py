"""Instaladores: o .exe do Windows é servido e a tela de instalar aponta para ele."""
from tests.test_erp import Base


class TestInstaladores(Base):
    def test_windows(self):
        h = self.cliente_http("um@x.com")
        tela = h.get("/app").get_data(as_text=True)
        self.assertIn("ERP-instalador.exe", tela)
        self.assertNotIn("style=", tela)
        r = h.get("/static/app/ERP-instalador.exe")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data[:2], b"MZ")  # executável do Windows
        self.assertLess(len(r.data), 1_000_000)

    def test_android(self):
        h = self.cliente_http("um@x.com")
        self.assertIn("ERP.apk", h.get("/app").get_data(as_text=True))
        r = h.get("/static/app/ERP.apk")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data[:2], b"PK")  # o APK é um zip
        # o site confia no app (sem login: o Android consulta sozinho)
        links = self.app.test_client().get("/.well-known/assetlinks.json").get_json()
        self.assertEqual(links[0]["target"]["package_name"], "br.com.erpproprio.app")
        self.assertEqual(len(links[0]["target"]["sha256_cert_fingerprints"][0]), 95)
