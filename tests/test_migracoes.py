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

    def _ultima(self):
        return migracao._alembic().get_current_head()

    def _diferencas(self):
        with db.engine.connect() as con:
            return compare_metadata(MigrationContext.configure(con), db.metadata)

    def test_banco_vazio_e_modelos_batem_com_as_migracoes(self):
        """Falhou? Um modelo mudou sem migração: rode flask --app wsgi db migrate -m "..." e confira o arquivo."""
        self.assertIn("banco vazio", migracao.preparar_banco())
        self.assertEqual(self._diferencas(), [])
        self.assertIn("em dia", migracao.preparar_banco())  # 2ª vez (cada publicação): nada a fazer

    def test_banco_em_producao_recebe_a_migracao_nova_sem_perder_dados(self):
        """Como o Neon: banco marcado na 0001, com uma OS, recebe a 0002 (orçamento da OS)."""
        from flask_migrate import upgrade
        upgrade(revision=migracao.MIGRACAO_INICIAL)
        with db.engine.begin() as con:
            con.execute(text("INSERT INTO empresa (nome, markup_padrao, imposto_venda, ativa, modulos) "
                             "VALUES ('E', 60, 6, TRUE, '')"))
            con.execute(text("INSERT INTO ordem_servico (empresa_id, numero, descricao, status, interna, aberta_em) "
                             "VALUES (1, 1, 'Escada', 'aberta', FALSE, CURRENT_TIMESTAMP)"))
        self.assertIn("0001_inicial →", migracao.preparar_banco())
        self.assertEqual(self._versao(), self._ultima())
        with db.engine.connect() as con:
            self.assertEqual(con.execute(text("SELECT descricao, valor_venda FROM ordem_servico")).one(),
                             ("Escada", None))
        self.assertIn("os_taxa", inspect(db.engine).get_table_names())
        self.assertEqual(self._diferencas(), [])

    def test_banco_antigo_e_marcado_sem_perder_dados(self):
        db.create_all()  # como o init-db fazia antes das migrações
        with db.engine.begin() as con:
            con.execute(text("ALTER TABLE empresa DROP COLUMN ativa"))  # coluna de uma atualização que não rodou
            con.execute(text("INSERT INTO empresa (nome, markup_padrao, imposto_venda, modulos) "
                             "VALUES ('Antiga', 30, 0, '')"))
        msg = migracao.preparar_banco()
        self.assertIn("empresa.ativa", msg)
        self.assertEqual(self._versao(), self._ultima())
        with db.engine.connect() as con:
            self.assertEqual(con.execute(text("SELECT nome FROM empresa")).scalar(), "Antiga")
        self.assertIn("em dia", migracao.preparar_banco())

    def test_banco_antigo_com_migracao_de_dados_e_recusado(self):
        db.create_all()
        with mock.patch.object(migracao, "SO_ESTRUTURA", {migracao.MIGRACAO_INICIAL}):
            with self.assertRaises(RuntimeError):
                migracao.preparar_banco()
        self.assertNotIn("alembic_version", inspect(db.engine).get_table_names())

    @unittest.skipUnless(NO_POSTGRES, "restrição removida à mão só no PostgreSQL")
    def test_banco_antigo_sem_restricao_ganha_a_restricao(self):
        db.create_all()
        with db.engine.begin() as con:
            con.execute(text("ALTER TABLE usuario DROP CONSTRAINT usuario_email_key"))
        migracao.preparar_banco()
        self.assertIn(["email"], [u["column_names"] for u in inspect(db.engine).get_unique_constraints("usuario")])
        self.assertEqual(self._versao(), self._ultima())

    @unittest.skipUnless(NO_POSTGRES, "no SQLite não dá para acrescentar restrição a tabela pronta")
    def test_tabela_de_antes_do_erp_ganha_indices_e_restricoes(self):
        """Como no Neon: tabela que já existia (de outro sistema) só ganhou colunas, sem índices nem restrições."""
        with db.engine.begin() as con:
            con.execute(text("CREATE TABLE fornecedor (id SERIAL PRIMARY KEY, nome VARCHAR(160) NOT NULL)"))
            con.execute(text("INSERT INTO fornecedor (nome) VALUES ('De antes')"))
            con.execute(text("CREATE TABLE compra (id SERIAL PRIMARY KEY, numero INTEGER NOT NULL)"))
        db.create_all()
        migracao.atualizar_colunas()  # o init-db de antes das migrações
        msg = migracao.preparar_banco()
        self.assertIn("Índices e restrições criados", msg)
        self.assertEqual(self._versao(), self._ultima())
        faltam = [d for d in self._diferencas() if isinstance(d, tuple) and d[0].startswith("add_")]
        self.assertEqual(faltam, [])
        with db.engine.connect() as con:
            self.assertEqual(con.execute(text("SELECT nome FROM fornecedor")).scalar(), "De antes")

    @unittest.skipUnless(NO_POSTGRES, "restrição criada só no PostgreSQL")
    def test_restricao_que_os_dados_violam_nao_muda_nada(self):
        with db.engine.begin() as con:
            con.execute(text("CREATE TABLE compra (id SERIAL PRIMARY KEY, numero INTEGER NOT NULL)"))
        db.create_all()
        migracao.atualizar_colunas()
        with db.engine.begin() as con:  # duas compras com o mesmo número na mesma empresa
            con.execute(text("INSERT INTO empresa (nome, markup_padrao, imposto_venda, ativa, modulos) "
                             "VALUES ('E', 60, 6, TRUE, '')"))
            con.execute(text("INSERT INTO compra (numero, empresa_id) VALUES (7, 1), (7, 1)"))
        with self.assertRaises(RuntimeError) as erro:
            migracao.preparar_banco()
        self.assertIn("compra_empresa_id_numero_key", str(erro.exception))
        self.assertNotIn("alembic_version", inspect(db.engine).get_table_names())
        self.assertNotIn("ix_compra_empresa_id", [i["name"] for i in inspect(db.engine).get_indexes("compra")])


if __name__ == "__main__":
    unittest.main()
