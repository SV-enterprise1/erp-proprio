"""Modo campo: tela que o app guarda no celular e funciona sem internet (apontar horas, saída e devolução)."""
from flask import Blueprint, g, jsonify, render_template, request

from erp.seguranca import token_csrf
from erp.services import campo as svc

bp = Blueprint("campo", __name__)


@bp.get("/campo")
def tela():
    # sem dados da empresa: a página é guardada no aparelho e os dados vêm de /api/campo/dados
    resp = render_template("campo.html")
    return resp, 200, {"Cache-Control": "no-cache"}


def _sem_login():
    return jsonify({"erro": "login", "mensagem": "Entre no sistema para baixar os dados e enviar os lançamentos."}), 401


@bp.get("/api/campo/dados")
def dados():
    if not g.usuario:
        return _sem_login()
    resp = jsonify(svc.dados(g.usuario, token_csrf()))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/api/campo/enviar")
def enviar():
    if not g.usuario:
        return _sem_login()
    corpo = request.get_json(silent=True) or {}
    try:
        resultados = svc.receber(g.usuario, corpo.get("itens"))
    except svc.ErroCampo as e:
        return jsonify({"erro": "envio", "mensagem": str(e)}), 400
    return jsonify({"resultados": resultados})
