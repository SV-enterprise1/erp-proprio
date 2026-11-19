from flask import abort, g


def achar(modelo, id_):
    """Busca pelo id dentro da empresa logada (o filtro por empresa é automático) ou dá 404."""
    obj = modelo.query.filter_by(id=id_).first()
    if obj is None:
        abort(404)
    return obj


def autor():
    return g.usuario.nome if g.get("usuario") else ""
