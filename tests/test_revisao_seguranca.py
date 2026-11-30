"""Revisão de segurança: a Saúde do sistema não mostra nada de outra empresa, o login só volta para endereços do
próprio sistema, os links abertos têm limite de envios e buscar registro de outra empresa pelo número dá 404."""
import re

from erp.models import Cliente, Empresa, ErroSistema, OrdemServico, db
from erp.seguranca import _envios, destino_seguro
from erp.services import almox, portal, saude
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestRevisaoSeguranca(BaseAlmox):
    def test_saude_isolada_por_empresa(self):
        with usar_empresa(self.e2):
            nome2 = db.session.get(Empresa, self.e2).nome
        with usar_empresa(self.e1):
            nome1 = db.session.get(Empresa, self.e1).nome
        saude.guardar_estado("rotinas", {"ok": False, "resultado": [f"{nome2}: régua: ERRO Timeout", f"{nome1}: avisos: ok",
                                                                    "Nenhuma conta conectada pela Pluggy."]})
        saude.guardar_estado("checagem", {"ok": False, "total": 2, "commit": "",
                                          "falhas": [{"empresa_id": self.e2, "url": "/os/99", "status": 500}]})
        db.session.add(ErroSistema(empresa_id=None, chave="x", tipo="RuntimeError", mensagem=f"{nome2}: ERRO"))
        db.session.add(ErroSistema(empresa_id=self.e2, chave="y", tipo="KeyError", mensagem="da empresa 2"))
        db.session.commit()
        html = self.cliente_http("um@x.com").get("/config/saude").get_data(as_text=True)
        self.assertNotIn(nome2, html)
        self.assertNotIn("/os/99", html)
        self.assertNotIn("da empresa 2", html)
        self.assertIn(f"{nome1}: avisos: ok", html)
        self.assertIn("Nenhuma conta conectada pela Pluggy.", html)
        # o botão "Checar as telas agora" só abre as telas da própria empresa
        with self.app.test_request_context():
            r = saude.checar(empresa_id=self.e1)
        self.assertTrue(all(f["empresa_id"] == self.e1 for f in r["falhas"]))

    def test_redirecionamento_e_limite_de_envios(self):
        for ruim in ("//evil.com", "/\\evil.com", "https://evil.com", "/a\r\nLocation: x"):
            self.assertEqual(destino_seguro(ruim, "/painel"), "/painel")
        self.assertEqual(destino_seguro("/os/3", "/painel"), "/os/3")
        c = self.app.test_client()
        tok = re.search(r'name="_csrf" value="([^"]+)"', c.get("/entrar").get_data(as_text=True)).group(1)
        r = c.post("/entrar?proximo=//evil.com", data={"email": "um@x.com", "senha": "senha12345", "_csrf": tok})
        self.assertTrue(r.headers["Location"].endswith("/painel"))
        with usar_empresa(self.e1):
            cl = Cliente(nome="Alfa")
            db.session.add(cl)
            db.session.flush()
            o = almox.nova_os("Escada", "Ana", cliente_id=cl.id)
            token = portal.gerar_link(o)
            db.session.commit()
        _envios.clear()
        anon = self.app.test_client()
        html = anon.get(f"/acompanhar/{token}").get_data(as_text=True)
        csrf = html.split('name="_csrf" value="')[1].split('"')[0]
        for _ in range(20):
            anon.post(f"/acompanhar/{token}", data={"_csrf": csrf, "acao": "avaliar", "nota": "9"})
        r = anon.post(f"/acompanhar/{token}", data={"_csrf": csrf, "acao": "avaliar", "nota": "9"}, follow_redirects=True)
        self.assertIn("Muitos envios em pouco tempo", r.get_data(as_text=True))
        _envios.clear()

    def test_registro_de_outra_empresa_da_404(self):
        with usar_empresa(self.e2):
            o = almox.nova_os("Segredo da empresa 2", "Bia")
            db.session.commit()
            oid = o.id
        h = self.cliente_http("um@x.com")
        for url in (f"/os/{oid}", f"/os/{oid}/orcamento", f"/os/{oid}/qualidade", f"/os/{oid}/databook.pdf"):
            self.assertEqual(h.get(url).status_code, 404, url)
