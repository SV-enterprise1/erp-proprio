"""Empresa de treino tudo-ou-nada, limpeza de sobras e coluna desconhecida obrigatória no banco (desarmada)."""
import unittest

from erp.migracao import desarmar_colunas_estranhas
from erp.models import Empresa, Usuario, db
from erp.services import treino
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestTreinoColunaEstranha(BaseAlmox):
    def _empresas(self):
        return db.session.execute(db.select(Empresa), execution_options={"todas_empresas": True}).scalars().all()

    def test_coluna_estranha_e_tudo_ou_nada(self):
        if db.engine.dialect.name != "postgresql":
            raise unittest.SkipTest("só no PostgreSQL")
        with db.engine.begin() as con:
            con.exec_driver_sql("ALTER TABLE fornecedor ADD COLUMN transporte varchar(20) NOT NULL")
        try:
            origem = db.session.get(Empresa, self.e1)
            antes = len(self._empresas())
            with self.assertRaises(Exception):
                treino.criar(origem)
            self.assertEqual(len(self._empresas()), antes)  # nada pela metade
            self.assertEqual(desarmar_colunas_estranhas(), ["fornecedor.transporte"])
            self.assertEqual(desarmar_colunas_estranhas(), [])  # só uma vez
            origem = db.session.get(Empresa, self.e1)
            t, senha, acessos = treino.criar(origem)
            self.assertEqual(t.treino_de, self.e1)
        finally:
            db.session.rollback()
            with db.engine.begin() as con:
                con.exec_driver_sql("ALTER TABLE fornecedor DROP COLUMN IF EXISTS transporte")

    def test_limpa_sobras(self):
        origem = db.session.get(Empresa, self.e1)
        sobra = Empresa(nome=f"TREINO · {origem.nome}")
        db.session.add(sobra)
        db.session.flush()
        with usar_empresa(sobra.id):
            u = Usuario(nome="Dono (treino)", email=f"dono.abc123@{treino.DOMINIO}", papel="dono", empresa_id=sobra.id)
            u.definir_senha("x" * 12)
            db.session.add(u)
            db.session.commit()
        sid = sobra.id
        t, _, _ = treino.criar(db.session.get(Empresa, self.e1))
        ids = {e.id for e in self._empresas()}
        self.assertNotIn(sid, ids)
        self.assertIn(t.id, ids)
