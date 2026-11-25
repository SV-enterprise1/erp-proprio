"""Migrações do banco (Alembic): banco vazio, banco antigo (de antes das migrações) e modelos sem migração.
Rodam no SQLite em memória ou, com TEST_DATABASE_URL, no PostgreSQL (como no GitHub Actions)."""
import os
import unittest
from unittest import mock

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from erp import create_app, migracao
from erp.models import db

URL = os.getenv("TEST_DATABASE_URL", "sqlite://")
NO_POSTGRES = URL.startswith("postgresql")


class TestMigracoes(unittest.TestCase):
    def setUp(self):
        self.app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": URL})
        self.ctx = self.app.app_context()
        self.ctx.push()
        self._limpar()

    def tearDown(self):
        self._limpar()
        db.session.remove()
        self.ctx.pop()

    def _limpar(self):
        db.drop_all()
        with db.engine.begin() as con:
            con.execute(text("DROP TABLE IF EXISTS alembic_version"))

    def _versao(self):
        with db.engine.connect() as con:
            return con.execute(text("SELECT version_num FROM alembic_version")).scalar()

    def _diferencas(self):
        with db.engine.connect() as con:
            return compare_metadata(MigrationContext.configure(con), db.metadata)

    def test_banco_vazio_e_modelos_batem_com_as_migracoes(self):
        """Falhou? Um modelo mudou sem migração: rode flask --app wsgi db migrate -m "..." e confira o arquivo."""
        self.assertIn("banco vazio", migracao.preparar_banco())
        self.assertEqual(self._diferencas(), [])
        self.assertIn("em dia", migracao.preparar_banco())  # 2ª vez (cada publicação): nada a fazer

    def test_banco_antigo_e_marcado_sem_perder_dados(self):
        db.create_all()  # como o init-db fazia antes das migrações
        with db.engine.begin() as con:
            con.execute(text("ALTER TABLE empresa DROP COLUMN ativa"))  # coluna de uma atualização que não rodou
            con.execute(text("INSERT INTO empresa (nome, markup_padrao, imposto_venda, modulos) "
                             "VALUES ('Antiga', 30, 0, '')"))
        msg = migracao.preparar_banco()
        self.assertIn("empresa.ativa", msg)
        self.assertEqual(self._versao(), migracao.MIGRACAO_INICIAL)
        with db.engine.connect() as con:
            self.assertEqual(con.execute(text("SELECT nome FROM empresa")).scalar(), "Antiga")
        self.assertIn("em dia", migracao.preparar_banco())

    def test_banco_antigo_depois_de_migracoes_novas_e_recusado(self):
        db.create_all()
        with mock.patch.object(migracao, "MIGRACAO_INICIAL", "outra"):
            with self.assertRaises(RuntimeError):
                migracao.preparar_banco()
        self.assertNotIn("alembic_version", inspect(db.engine).get_table_names())

    @unittest.skipUnless(NO_POSTGRES, "restrição removida à mão só no PostgreSQL")
    def test_banco_antigo_sem_restricao_e_recusado(self):
        db.create_all()
        with db.engine.begin() as con:
            con.execute(text("ALTER TABLE usuario DROP CONSTRAINT usuario_email_key"))
        with self.assertRaises(RuntimeError):
            migracao.preparar_banco()


if __name__ == "__main__":
    unittest.main()
