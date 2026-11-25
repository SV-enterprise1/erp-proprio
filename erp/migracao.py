"""Atualização do banco sem perder dados, pelas migrações do Alembic (pasta migrations/).

preparar_banco() roda a cada publicação (flask --app wsgi init-db) e cobre os três casos:
- banco vazio: as migrações criam tudo;
- banco já com migrações: aplica as que faltam;
- banco criado antes das migrações (create_all + colunas acrescentadas): completa tabelas e colunas como era feito
  antes (atualizar_colunas), confere que bate com a migração inicial e marca o banco nela; dali em diante, só
  migrações. Esse caminho só existe enquanto a migração inicial é a última; depois, o banco antigo precisa passar
  primeiro por esta versão do sistema (a mensagem de erro diz isso)."""
from flask import current_app
from sqlalchemy import UniqueConstraint, inspect, text

from erp.models import db


def _padrao(coluna):
    d = coluna.default
    if d is None or not d.is_scalar:
        return None
    v = d.arg
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return "'" + v.replace("'", "''") + "'"
    return None


def atualizar_colunas():
    """Acrescenta as colunas que faltam. Devolve ['tabela.coluna', ...]."""
    insp = inspect(db.engine)
    existentes = set(insp.get_table_names())
    feitas = []
    for tabela in db.metadata.sorted_tables:
        if tabela.name not in existentes:
            continue
        no_banco = {c["name"] for c in insp.get_columns(tabela.name)}
        for coluna in tabela.columns:
            if coluna.name in no_banco:
                continue
            tipo = coluna.type.compile(dialect=db.engine.dialect)
            padrao = _padrao(coluna)
            sql = f'ALTER TABLE "{tabela.name}" ADD COLUMN "{coluna.name}" {tipo}'
            if padrao is not None:
                sql += f" DEFAULT {padrao}"
                if not coluna.nullable:
                    sql += " NOT NULL"
            with db.engine.begin() as con:
                con.execute(text(sql))
            feitas.append(f"{tabela.name}.{coluna.name}")
    return feitas


MIGRACAO_INICIAL = "0001_inicial"


def _alembic():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    migrate = current_app.extensions["migrate"]
    cfg = Config()
    cfg.set_main_option("script_location", migrate.directory)
    return ScriptDirectory.from_config(cfg)


def _versao_atual():
    with db.engine.connect() as con:
        return con.execute(text("SELECT version_num FROM alembic_version")).scalar()


def _faltando(diferencas):
    """O que a migração inicial tem e o banco antigo não. Restrição e índice são conferidos pelas colunas, não pelo
    nome: no SQLite as restrições de valor único do create_all não têm nome."""
    insp = inspect(db.engine)

    def colunas(tabela, tipo):
        if tipo == "fk":
            return [tuple(f["constrained_columns"]) for f in insp.get_foreign_keys(tabela)]
        unicos = [tuple(u["column_names"]) for u in insp.get_unique_constraints(tabela)]
        indices = [(tuple(i["column_names"]), bool(i["unique"])) for i in insp.get_indexes(tabela)]
        if tipo == "uq":
            return unicos + [c for c, unico in indices if unico]
        return [c for c, _ in indices] + unicos

    faltam = []
    for d in diferencas:
        if not isinstance(d, tuple) or not d[0].startswith("add_"):
            continue
        if d[0] == "add_constraint" and isinstance(d[1], UniqueConstraint):
            if tuple(c.name for c in d[1].columns) in colunas(d[1].table.name, "uq"):
                continue
        elif d[0] == "add_index":
            if tuple(c.name for c in d[1].columns) in colunas(d[1].table.name, "ix"):
                continue
        elif d[0] == "add_fk":
            if tuple(c.name for c in d[1].columns) in colunas(d[1].parent.name, "fk"):
                continue
        faltam.append(d)
    return faltam


def preparar_banco():
    """Deixa o banco na última migração. Devolve uma frase para o terminal."""
    from flask_migrate import stamp, upgrade
    tabelas = set(inspect(db.engine).get_table_names())
    ultima = _alembic().get_current_head()
    if "alembic_version" in tabelas or not tabelas:
        antes = _versao_atual() if tabelas else None
        upgrade()
        depois = _versao_atual()
        if antes == depois:
            return f"Banco em dia (migração {depois})."
        return f"Migrações aplicadas: {antes or 'banco vazio'} → {depois}."
    # banco antigo, de antes das migrações
    if ultima != MIGRACAO_INICIAL:
        raise RuntimeError(
            "Este banco foi criado antes das migrações e o sistema já tem migrações novas. Publique antes a versão "
            f"com a migração {MIGRACAO_INICIAL} (ela marca o banco), depois esta.")
    db.create_all()
    novas = atualizar_colunas()
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    with db.engine.connect() as con:
        diferencas = compare_metadata(MigrationContext.configure(con), db.metadata)
    faltam = _faltando(diferencas)
    if faltam:  # sobra no banco (coluna antiga, índice a mais) não atrapalha; faltar algo, sim
        raise RuntimeError(f"O banco antigo não bate com a migração inicial; confira à mão antes: {faltam}")
    stamp(revision=MIGRACAO_INICIAL)
    return ("Banco antigo marcado na migração inicial; daqui em diante, só migrações."
            + (f" Colunas acrescentadas: {', '.join(novas)}." if novas else ""))
