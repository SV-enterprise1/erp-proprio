"""Atualização do banco sem perder dados: o create_all cria tabelas novas, mas não mexe nas que já existem.
Aqui, cada coluna que existe no código e falta no banco é acrescentada (ALTER TABLE ... ADD COLUMN), com o valor
padrão quando há um. Não apaga nem renomeia nada: mudanças desse tipo precisam ser feitas à mão, com backup."""
from sqlalchemy import inspect, text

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
