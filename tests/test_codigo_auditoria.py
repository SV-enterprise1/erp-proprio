"""Código rápido num aparelho lembrado (bloqueio, esquecer, usuário desativado), auditoria (quem mudou o quê, segredos
escondidos, entradas) e primeiros passos."""
import json
import re
from datetime import timedelta
from decimal import Decimal

from erp.models import AparelhoConfiavel, Auditoria, Empresa, Lancamento, Usuario, db
from erp.services import codigo
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def token(c, url="/entrar"):
    return re.search(r'name="_csrf" value="([^"]+)"', c.get(url).get_data(as_text=True)).group(1)


class TestCodigo(BaseAlmox):
    def test_aparelho_lembrado_e_bloqueio(self):
        h = self.cliente_http("um@x.com")
        r = h.post("/config/minha-senha", data={"_csrf": h.token, "acao": "codigo", "atual": "senha12345",
                                                "codigo": "1234", "confirmar": "1234"}, follow_redirects=True)
        self.assertIn("fácil demais", r.get_data(as_text=True))
        h.post("/config/minha-senha", data={"_csrf": h.token, "acao": "codigo", "atual": "senha12345",
                                            "codigo": "4826", "confirmar": "4826"})
        r = h.post("/config/minha-senha", data={"_csrf": h.token, "acao": "lembrar", "nome": "Celular da oficina"})
        self.assertIn(codigo.COOKIE, r.headers["Set-Cookie"])
        self.assertIn("HttpOnly", r.headers["Set-Cookie"])
        self.assertIn("este aparelho está lembrado", h.get("/config/minha-senha").get_data(as_text=True))
        h.post("/sair", data={"_csrf": h.token})
        tela = h.get("/entrar").get_data(as_text=True)
        self.assertIn("Digite o seu código", tela)
        self.assertNotIn("style=", tela)
        # 5 erros bloqueiam; nem o código certo entra
        for _ in range(5):
            h.post("/entrar/codigo", data={"_csrf": token(h), "codigo": "0000"})
        r = h.post("/entrar/codigo", data={"_csrf": token(h), "codigo": "4826"}, follow_redirects=True)
        self.assertIn("Espere 15 minutos", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            u = Usuario.query.filter_by(email="um@x.com").one()
            u.pin_bloqueado_ate = None
            db.session.commit()
        r = h.post("/entrar/codigo", data={"_csrf": token(h), "codigo": "4826"})
        self.assertTrue(r.headers["Location"].endswith("/painel"))
        self.assertEqual(h.get("/painel").status_code, 200)
        with usar_empresa(self.e1):
            a = AparelhoConfiavel.query.one()
            self.assertIsNotNone(a.ultimo_uso)
            acoes = [x.acao for x in Auditoria.query.filter_by(entidade="login").order_by(Auditoria.id).all()]
            self.assertEqual(acoes.count("falhou"), 6)
            self.assertIn("entrou", acoes)
        # usuário desativado: o aparelho não serve mais
        with usar_empresa(self.e1):
            u = Usuario.query.filter_by(email="um@x.com").one()
            u.ativo = False
            db.session.commit()
            self.assertIsNone(codigo.aparelho_do_cookie(h.get_cookie(codigo.COOKIE).value))
            u.ativo = True
            db.session.commit()
        # esquecer o aparelho
        h2 = self.cliente_http("um@x.com")
        h2.post("/config/minha-senha", data={"_csrf": h2.token, "acao": "esquecer", "aparelho": a.id})
        h.post("/sair", data={"_csrf": token(h, "/painel")})
        self.assertNotIn("Digite o seu código", h.get("/entrar").get_data(as_text=True))


class TestAuditoria(BaseAlmox):
    def test_registra_quem_mudou_o_que(self):
        h = self.cliente_http("um@x.com")
        with usar_empresa(self.e1):
            l = Lancamento(tipo="pagar", descricao="Aluguel", valor=Decimal(2000), vencimento=hoje())
            db.session.add(l)
            db.session.commit()
            l.valor = Decimal(2500)
            db.session.commit()
            lid = l.id
        h.post("/dono", data={"_csrf": h.token, "meta": "40.000,00"})
        h.post("/config/minha-senha", data={"_csrf": h.token, "acao": "senha", "atual": "senha12345", "nova": "outra-senha-123"})
        with usar_empresa(self.e1):
            regs = Auditoria.query.order_by(Auditoria.id).all()
            conta = [r for r in regs if r.entidade == "lancamento" and r.entidade_id == lid]
            self.assertEqual([r.acao for r in conta], ["criou", "alterou"])
            self.assertEqual(json.loads(conta[1].mudancas), {"valor": ["2000.00", "2500"]})
            self.assertEqual(conta[1].usuario, "sistema (rotina)")
            meta = next(r for r in regs if r.entidade == "empresa" and "meta de faturamento" in (r.mudancas or ""))
            self.assertEqual((meta.usuario, json.loads(meta.mudancas)["meta de faturamento"][1]), ("Dono Um", "40000.00"))
            senha = next(r for r in regs if r.entidade == "usuario" and r.acao == "alterou")
            self.assertEqual(json.loads(senha.mudancas), {"senha": ["", "(alterado)"]})
            self.assertNotIn("pbkdf2", senha.mudancas + "".join(r.mudancas or "" for r in regs))
        with usar_empresa(self.e2):
            self.assertFalse(Auditoria.query.filter_by(entidade="lancamento").count())  # cada empresa vê só a sua
        html = h.get("/config/auditoria?entidade=lancamento").get_data(as_text=True)
        self.assertIn("2000.00", html)
        self.assertIn("Aluguel", html)
        self.assertNotIn("style=", html)
        self.usuario("financeiro", "fin@x.com")
        self.assertNotEqual(self.cliente_http("fin@x.com").get("/config/auditoria").status_code, 200)


class TestPrimeirosPassos(BaseAlmox):
    def test_lista_e_painel(self):
        h = self.cliente_http("um@x.com")
        self.assertIn("Primeiros passos:", h.get("/painel").get_data(as_text=True))
        html = h.get("/primeiros-passos").get_data(as_text=True)
        self.assertIn("UptimeRobot", html)
        self.assertNotIn("style=", html)
        from erp.services import passos
        passos.ULTIMO_PING["em"] = None
        self.app.test_client().get("/ping")
        with usar_empresa(self.e1):
            u = Usuario.query.filter_by(email="um@x.com").one()
            r = passos.lista(u)
            feito = {p["chave"]: p["feito"] for p in r["passos"]}
            self.assertTrue(feito["uptime"])
            self.assertFalse(feito["metas"])
        h.post("/dono", data={"_csrf": h.token, "meta": "10.000,00"})
        with usar_empresa(self.e1):
            self.assertTrue({p["chave"]: p["feito"] for p in passos.lista(u)["passos"]}["metas"])
        # quem não é da configuração não vê os passos da empresa
        self.usuario("almoxarife", "alm@x.com")
        with usar_empresa(self.e1):
            alm = Usuario.query.filter_by(email="alm@x.com").one()
            chaves = {p["chave"] for p in passos.lista(alm)["passos"]}
        self.assertNotIn("pix", chaves)
        self.assertIn("celular", chaves)
        self.assertIn("Como usar esta tela", h.get("/financeiro/previsao").get_data(as_text=True))
