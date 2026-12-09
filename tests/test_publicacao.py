"""Preparação para a internet: configuração de produção, primeiro acesso, rotinas por endereço protegido, colunas
novas sem perder dados e textos longos (o PostgreSQL recusaria)."""
import time
import os
from decimal import Decimal
from unittest import mock

from erp import create_app
from erp.models import Empresa, Fornecedor, Lancamento, db
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_erp import Base

CHAVE = "x" * 40
TOKEN = "t" * 32


class TestProducao(Base):
    def test_exige_chave_forte(self):
        with mock.patch.dict(os.environ, {"PRODUCAO": "1", "SECRET_KEY": ""}):
            with self.assertRaises(RuntimeError):
                create_app({"SQLALCHEMY_DATABASE_URI": "sqlite://"})
            app = create_app({"SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": CHAVE, "PERMITIR_SQLITE": True})
        self.assertTrue(app.config["SESSION_COOKIE_SECURE"])
        self.assertFalse(app.config["CADASTRO_ABERTO"])

    def test_https_atras_do_render_e_hsts(self):
        with mock.patch.dict(os.environ, {"PRODUCAO": "1", "SECRET_KEY": CHAVE}):
            app = create_app({"SQLALCHEMY_DATABASE_URI": "sqlite://", "PERMITIR_SQLITE": True})
        with app.app_context():
            db.create_all()
            c = app.test_client()
            r = c.get("/entrar", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "200.1.2.3"})
            self.assertIn("max-age", r.headers["Strict-Transport-Security"])
            self.assertIn("Criar conta", r.get_data(as_text=True))  # banco vazio: primeiro acesso liberado
            self.assertEqual(c.get("/saude").get_json(), {"ok": True})
            db.session.add(Empresa(nome="Já existe"))
            db.session.commit()
            self.assertNotIn("Criar conta", c.get("/entrar").get_data(as_text=True))
            self.assertEqual(c.get("/criar-conta").status_code, 302)  # depois, fechado
            db.session.remove()
            db.drop_all()


class TestRotinas(Base):
    def test_endereco_protegido(self):
        c = self.app.test_client()
        self.assertEqual(c.post("/rotinas/executar").status_code, 404)  # sem senha configurada
        self.app.config["ROTINAS_TOKEN"] = TOKEN
        self.assertEqual(c.post("/rotinas/executar", headers={"X-Rotinas-Token": "errado"}).status_code, 404)
        r = c.post("/rotinas/executar", headers={"X-Rotinas-Token": TOKEN})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["resultado"], ["Nenhuma conta conectada pela Pluggy.",
                                                     "Nenhuma empresa com a agenda ligada.",
                                                     "Nenhuma cobrança paga agora.",
                                                     "Nenhum lembrete de cobrança agora.",
                                                     "Nenhum aviso de rotina agora."])

    def test_ping_dispara_rotinas_atrasadas(self):
        from erp import rotinas
        from erp.services import saude
        self.app.config["TESTING"] = False
        try:
            rotinas._ULTIMA["em"] = time.time()
            self.assertFalse(rotinas.talvez_rodar(self.app, "http://x/"))  # rodou há pouco: não repete
            rotinas._ULTIMA["em"] = time.time() - rotinas.INTERVALO - 1
            ctx = self.app.app_context()
            ctx.push()  # o trabalho em segundo plano usa a mesma sessão de teste; aqui roda e espera
            orig = rotinas.threading.Thread
            rotinas.threading.Thread = lambda target, daemon: type("T", (), {"start": lambda s: target()})()
            try:
                self.assertTrue(rotinas.talvez_rodar(self.app, "http://x/"))
            finally:
                rotinas.threading.Thread = orig
                ctx.pop()
            self.assertTrue(saude.estado("rotinas")["ok"])
            self.assertFalse(rotinas.talvez_rodar(self.app, "http://x/"))
        finally:
            self.app.config["TESTING"] = True

    def test_comando(self):
        r = self.app.test_cli_runner().invoke(args=["rotinas"])
        self.assertIn("Nenhuma conta conectada", r.output)


class TestBanco(Base):
    def test_textos_longos_sao_cortados(self):
        with usar_empresa(self.e1):
            f = Fornecedor(nome="F" * 400, uf="SPX")
            l = Lancamento(tipo="pagar", descricao="D" * 500, valor=Decimal(1), vencimento=hoje(), parcela="001-2026-ABC")
            db.session.add_all([f, l])
            db.session.commit()
            self.assertEqual((len(f.nome), f.uf, len(l.descricao), l.parcela), (160, "SP", 160, "001-2026-A"))

    def test_init_db_acrescenta_coluna_nova(self):
        with db.engine.begin() as con:  # simula um banco de antes da atualização
            con.execute(db.text('ALTER TABLE "empresa" DROP COLUMN "modulos"'))
        r = self.app.test_cli_runner().invoke(args=["init-db"])
        self.assertIn("empresa.modulos", r.output)
        db.session.expire_all()
        e = db.session.get(Empresa, self.e1)
        self.assertEqual(e.modulos, "")
