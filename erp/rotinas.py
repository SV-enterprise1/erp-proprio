"""Rotinas de hora em hora: extrato dos bancos conectados (Pluggy) e avisos na Agenda do Google, de todas as
empresas. Rodam pelo comando `flask --app wsgi rotinas` ou, no servidor publicado, pelo endereço
POST /rotinas/executar com o cabeçalho X-Rotinas-Token (chamado pelo GitHub Actions)."""
import secrets

from flask import Blueprint, abort, current_app, jsonify, request

from erp.models import AgendaConfig, ContaBancaria, Empresa, PushInscricao, db
from erp.tenant import usar_empresa

bp = Blueprint("rotinas", __name__)


def _empresas(consulta):
    return [eid for (eid,) in db.session.execute(consulta.distinct(), execution_options={"todas_empresas": True})]


def banco():
    from erp.services import pluggy
    linhas = []
    for eid in _empresas(db.select(ContaBancaria.empresa_id).where(ContaBancaria.pluggy_conta_id != "")):
        with usar_empresa(eid):
            nome = db.session.get(Empresa, eid).nome
            try:
                r, erros = pluggy.sincronizar_tudo("rotina")
                db.session.commit()
                linhas.append(f"{nome}: banco: {r['contas']} conta(s), {r['novas']} lançamento(s) novo(s), "
                              f"{r['automaticas']} baixado(s) sozinho(s)")
                linhas += [f"{nome}: banco: ERRO {e}" for e in erros]
            except pluggy.ErroPluggy as e:
                db.session.rollback()
                linhas.append(f"{nome}: banco: ERRO {e}")
    return linhas or ["Nenhuma conta conectada pela Pluggy."]


def agenda():
    from erp.services import agenda as svc
    linhas = []
    for eid in _empresas(db.select(AgendaConfig.empresa_id).filter_by(ligada=True)):
        with usar_empresa(eid):
            nome = db.session.get(Empresa, eid).nome
            try:
                r = svc.sincronizar()
                db.session.commit()
                linhas.append(f"{nome}: agenda: {r['criados']} criado(s), {r['atualizados']} atualizado(s), "
                              f"{r['apagados']} apagado(s)")
            except svc.ErroAgenda as e:
                db.session.rollback()
                linhas.append(f"{nome}: agenda: ERRO {e}")
    return linhas or ["Nenhuma empresa com a agenda ligada."]


def notificacoes():
    """Avisos do dia no celular (OS atrasadas, contas), uma vez por dia, a partir das 7h."""
    from erp.services import avisos
    linhas = []
    for eid in _empresas(db.select(PushInscricao.empresa_id)):
        with usar_empresa(eid):
            nome = db.session.get(Empresa, eid).nome
            try:
                feitas = avisos.rotina()
                db.session.commit()
                linhas += [f"{nome}: avisos: {l}" for l in feitas]
            except Exception as e:  # um problema numa empresa não para as outras
                db.session.rollback()
                linhas.append(f"{nome}: avisos: ERRO {type(e).__name__}")
    return linhas or ["Nenhum aviso de rotina agora."]


@bp.post("/rotinas/executar")
def executar():
    esperado = current_app.config.get("ROTINAS_TOKEN") or ""
    enviado = request.headers.get("X-Rotinas-Token") or ""
    if len(esperado) < 24 or not secrets.compare_digest(enviado, esperado):
        abort(404)  # sem a senha, o endereço nem parece existir
    linhas = banco() + agenda() + notificacoes()
    return jsonify(ok=not any("ERRO" in l for l in linhas), resultado=linhas)
