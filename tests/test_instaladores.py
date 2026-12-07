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
