"""Atualização do banco sem perder dados, pelas migrações do Alembic (pasta migrations/).

preparar_banco() roda a cada publicação (flask --app wsgi init-db) e cobre os três casos:
- banco vazio: as migrações criam tudo;
- banco já com migrações: aplica as que faltam;
- banco criado antes das migrações (create_all + colunas acrescentadas): completa tabelas e colunas como era feito
  antes (atualizar_colunas) e os índices e restrições que faltam (completar_restricoes), confere que bate com os
  modelos e marca o banco na última migração; dali em diante, só migrações. Vale enquanto todas as migrações só
  criam estrutura (SO_ESTRUTURA); com uma que mexe em dados, o banco antigo precisa passar antes por uma versão
  anterior a ela (a mensagem de erro diz isso)."""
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
# Migrações que só criam estrutura (tabelas, colunas, índices), sem mexer em dados. Um banco antigo, de antes das
# migrações, é completado pelos modelos e marcado na última; isso só vale se todas as migrações estiverem aqui.
# Migração que transforma dados (preenche, converte, move) NÃO entra nesta lista.
SO_ESTRUTURA = {"0001_inicial", "0002_orcamento_os", "0003_faturamento_os", "0004_proposta_os", "0005_valor_hora", "0006_anexos_os", "0007_orcamento_produto", "0008_reserva_material", "0009_cotacao_ia", "0010_projeto_ia", "0011_pedido_preco", "0012_lancamento_campo", "0013_notificacoes", "0014_proposta_link_custo_hora", "0015_acompanhamento_cliente", "0016_cobranca", "0017_regua_qualidade", "0018_sst", "0019_nfse", "0020_rastreio_manutencao", "0021_caixa_fornecedor", "0022_visita", "0023_boleto_painel", "0024_saude_historico", "0025_codigo_auditoria", "0026_avaliacao_agenda", "0027_garantia_tv", "0028_soldagem_capacidade", "0029_consumiveis_solda", "0030_pessoas_adm", "0031_despesas", "0032_empresa_treino", "0033_ensaios_nc", "0034_pecas_desenhos", "0035_romaneio", "0036_auditoria_seguranca", "0037_medicao"}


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


def _descrever(d):
    """Uma diferença do Alembic em português, para a mensagem de erro."""
    tipo, obj = d[0], d[1] if len(d) > 1 else None
    if tipo == "add_table":
        return f"tabela {obj.name}"
    if tipo == "add_column":
        return f"coluna {d[2]}.{d[3].name}"
    tabela = getattr(getattr(obj, "table", None), "name", None) or getattr(getattr(obj, "parent", None), "name", "?")
    colunas = ", ".join(c.name for c in getattr(obj, "columns", []))
    nome = {"add_index": "índice", "add_constraint": "valor único", "add_fk": "chave estrangeira"}.get(tipo, tipo)
    return f"{nome} em {tabela} ({colunas})"


def completar_restricoes():
    """Banco antigo: cria os índices, valores únicos e chaves estrangeiras dos modelos que faltam no banco.

    Acontece com tabela que já existia antes do ERP (create_all não mexe nela e atualizar_colunas só acrescenta a
    coluna). Tudo numa transação: se uma não puder ser criada (dados que a violam), nada muda e o erro diz qual.
    Devolve os nomes criados."""
    insp = inspect(db.engine)
    existentes = set(insp.get_table_names())
    criar = []
    for tabela in db.metadata.sorted_tables:
        if tabela.name not in existentes:
            continue
        unicos = {tuple(u["column_names"]) for u in insp.get_unique_constraints(tabela.name)}
        indices = {tuple(i["column_names"]): bool(i["unique"]) for i in insp.get_indexes(tabela.name)}
        fks = {tuple(f["constrained_columns"]) for f in insp.get_foreign_keys(tabela.name)}
        for ix in tabela.indexes:
            cols = tuple(c.name for c in ix.columns)
            if cols not in indices and cols not in unicos:
                criar.append((ix.name, f'CREATE {"UNIQUE " if ix.unique else ""}INDEX "{ix.name}" ON "{tabela.name}" '
                                       f'({", ".join(chr(34) + c + chr(34) for c in cols)})'))
        for uq in tabela.constraints:
            if not isinstance(uq, UniqueConstraint):
                continue
            cols = tuple(c.name for c in uq.columns)
            if cols in unicos or indices.get(cols):
                continue
            nome = f'{tabela.name}_{"_".join(cols)}_key'
            criar.append((nome, f'ALTER TABLE "{tabela.name}" ADD CONSTRAINT "{nome}" UNIQUE '
                                f'({", ".join(chr(34) + c + chr(34) for c in cols)})'))
        for fk in tabela.foreign_key_constraints:
            cols = tuple(fk.column_keys)
            if cols in fks:
                continue
            alvo = fk.elements[0].target_fullname.split(".")[0]
            refs = [e.target_fullname.split(".")[1] for e in fk.elements]
            nome = f'{tabela.name}_{"_".join(cols)}_fkey'
            criar.append((nome, f'ALTER TABLE "{tabela.name}" ADD CONSTRAINT "{nome}" FOREIGN KEY '
                                f'({", ".join(chr(34) + c + chr(34) for c in cols)}) REFERENCES "{alvo}" '
                                f'({", ".join(chr(34) + c + chr(34) for c in refs)})'))
    if not criar:
        return []
    if db.engine.dialect.name == "sqlite":  # SQLite não acrescenta restrição a tabela pronta; só índice
        criar = [c for c in criar if c[1].startswith("CREATE")]
    with db.engine.connect() as con:
        trans = con.begin()
        for nome, sql in criar:
            try:
                con.execute(text(sql))
            except Exception as e:
                trans.rollback()
                motivo = str(getattr(e, "orig", e)).splitlines()[0]
                raise RuntimeError(f"Não consegui criar {nome} no banco antigo ({motivo}). Nada foi alterado: "
                                   "confira os dados dessa tabela.") from e
        trans.commit()
    return [nome for nome, _ in criar]


def desarmar_colunas_estranhas():
    """Coluna obrigatória (NOT NULL, sem valor padrão) que o sistema não conhece trava toda gravação na tabela (ex.:
    uma coluna antiga, ou criada por fora no banco). Ela vira opcional: nenhum dado é apagado. Roda a cada publicação.
    Devolve ["tabela.coluna", ...] desarmadas."""
    if db.engine.dialect.name != "postgresql":
        return []
    insp = inspect(db.engine)
    existentes = set(insp.get_table_names())
    feitas = []
    for t in db.metadata.sorted_tables:
        if t.name not in existentes:
            continue
        conhecidas = set(t.c.keys())
        for col in insp.get_columns(t.name):
            if col["name"] in conhecidas or col.get("nullable", True) or col.get("default") is not None:
                continue
            with db.engine.begin() as con:
                con.exec_driver_sql(f'ALTER TABLE "{t.name}" ALTER COLUMN "{col["name"]}" DROP NOT NULL')
            feitas.append(f"{t.name}.{col['name']}")
    return feitas


def preparar_banco():
    """Deixa o banco na última migração. Devolve uma frase para o terminal."""
    frase = _preparar_banco()
    desarmadas = desarmar_colunas_estranhas()
    return frase + (f" Colunas desconhecidas tornadas opcionais: {', '.join(desarmadas)}." if desarmadas else "")


def _preparar_banco():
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
    todas = {r.revision for r in _alembic().walk_revisions()}
    if not todas <= SO_ESTRUTURA:
        raise RuntimeError(
            "Este banco foi criado antes das migrações e o sistema já tem migrações que mexem em dados "
            f"({', '.join(sorted(todas - SO_ESTRUTURA))}). Publique antes uma versão anterior a elas, que marca o "
            "banco, depois esta.")
    db.create_all()
    novas = atualizar_colunas()
    restricoes = completar_restricoes()
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    with db.engine.connect() as con:
        diferencas = compare_metadata(MigrationContext.configure(con), db.metadata)
    faltam = _faltando(diferencas)
    if faltam:  # sobra no banco (coluna antiga, índice a mais) não atrapalha; faltar algo, sim
        raise RuntimeError("O banco antigo não bate com os modelos; falta: "
                           + "; ".join(_descrever(d) for d in faltam))
    stamp(revision=ultima)
    return (f"Banco antigo marcado na migração {ultima}; daqui em diante, só migrações."
            + (f" Colunas acrescentadas: {', '.join(novas)}." if novas else "")
            + (f" Índices e restrições criados: {len(restricoes)}." if restricoes else ""))
