"""Aplicativo instalável (PWA): manifesto, service worker, tela sem conexão, instalação e barra do celular."""
import json

from tests.test_almox import BaseAlmox


class TestAppPWA(BaseAlmox):
    def test_manifesto_e_icones(self):
        c = self.app.test_client()  # sem login: o navegador busca antes de entrar
        r = c.get("/manifest.webmanifest")
        self.assertEqual((r.status_code, r.mimetype), (200, "application/manifest+json"))
        m = json.loads(r.get_data(as_text=True))
        self.assertEqual((m["display"], m["scope"], m["lang"]), ("standalone", "/", "pt-BR"))
        tamanhos = {(i["sizes"], i["purpose"]) for i in m["icons"]}
        self.assertTrue({("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= tamanhos)
        for i in m["icons"]:
            self.assertEqual(c.get(i["src"]).status_code, 200)
        self.assertIn("/apontar", [a["url"] for a in m["shortcuts"]])

    def test_service_worker(self):
        c = self.app.test_client()
        r = c.get("/sw.js")
        self.assertEqual((r.status_code, r.mimetype, r.headers["Cache-Control"]), (200, "text/javascript", "no-cache"))
        js = r.get_data(as_text=True)
        self.assertIn('"/offline"', js)
        self.assertIn('"/static/erp.css"', js)
        self.assertIn('req.mode === "navigate"', js)  # páginas sempre do servidor
        self.assertNotIn("&#34;", js)  # sem escapar como HTML
        self.app.config["VERSAO_APP"] = "abc123"
        self.assertIn('const CACHE = "erp-abc123"', c.get("/sw.js").get_data(as_text=True))
        off = c.get("/offline")
        self.assertEqual(off.status_code, 200)
        self.assertIn("Sem conexão", off.get_data(as_text=True))

    def test_paginas_tem_o_manifesto_e_a_barra_do_celular(self):
        c = self.app.test_client()
        self.assertIn('rel="manifest"', c.get("/entrar").get_data(as_text=True))
        self.assertIn("Instalar o aplicativo", c.get("/app").get_data(as_text=True))
        h = self.cliente_http("um@x.com")
        html = h.get("/painel").get_data(as_text=True)
        for texto in ('rel="manifest"', 'name="theme-color"', 'class="barra-app so-celular"', ">Horas</a>",
                      "/secao/app"):
            self.assertIn(texto, html)
        self.assertIn("Instalar o app", h.get("/secao/app").get_data(as_text=True))
        self.assertNotIn("style=", html)
        # financeiro: sem atalhos de produção, mas o botão Menu continua na barra
        self.usuario("financeiro", "fin@x.com")
        html = self.cliente_http("fin@x.com").get("/painel").get_data(as_text=True)
        self.assertIn('class="barra-app so-celular"', html)
        self.assertNotIn(">Horas</a>", html)
