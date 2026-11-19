"""Isolamento entre empresas (multiempresa).

Com uma empresa ativa (o usuário logado, ou `usar_empresa` em comandos e testes):
- toda consulta a uma tabela DaEmpresa ganha sozinha o filtro `empresa_id = empresa ativa`;
- toda linha nova recebe o empresa_id da empresa ativa, e gravar linha de outra empresa dá erro.
"""
from contextlib import contextmanager

from flask import g, has_app_context
from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

from erp.models import DaEmpresa

_fora_do_flask = {"id": None}


def empresa_atual_id():
    if has_app_context() and "empresa_id" in g:
        return g.empresa_id
    return _fora_do_flask["id"]


def definir_empresa(eid):
    if has_app_context():
        g.empresa_id = eid
    else:
        _fora_do_flask["id"] = eid


@contextmanager
def usar_empresa(eid):
    """Para comandos e testes: tudo dentro do bloco enxerga só a empresa `eid`."""
    antes = empresa_atual_id()
    definir_empresa(eid)
    try:
        yield
    finally:
        definir_empresa(antes)


class OutraEmpresa(Exception):
    pass


@event.listens_for(Session, "do_orm_execute")
def _filtrar_pela_empresa(estado):
    eid = empresa_atual_id()
    if eid is None or estado.execution_options.get("todas_empresas"):
        return
    if estado.is_select or estado.is_update or estado.is_delete:
        estado.statement = estado.statement.options(
            with_loader_criteria(DaEmpresa, lambda cls: cls.empresa_id == eid, include_aliases=True))


@event.listens_for(Session, "before_flush")
def _carimbar_empresa(sessao, contexto, instancias):
    eid = empresa_atual_id()
    if eid is None:
        return
    for obj in sessao.new:
        if isinstance(obj, DaEmpresa):
            if obj.empresa_id is None:
                obj.empresa_id = eid
            elif obj.empresa_id != eid:
                raise OutraEmpresa(f"{type(obj).__name__} de outra empresa")
    for obj in sessao.dirty:
        if isinstance(obj, DaEmpresa) and obj.empresa_id != eid:
            raise OutraEmpresa(f"{type(obj).__name__} de outra empresa")
