"""Rotinas de hora em hora: extrato dos bancos conectados (Pluggy) e avisos na Agenda do Google, de todas as
empresas. Rodam pelo comando `flask --app wsgi rotinas` ou, no servidor publicado, pelo endereço
POST /rotinas/executar com o cabeçalho X-Rotinas-Token (chamado pelo GitHub Actions)."""
import secrets
import threading
import time

from flask import Blueprint, abort, current_app, jsonify, request

from erp.models import AgendaConfig, ContaBancaria, Empresa, db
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
    for eid in _empresas(db.select(Empresa.id).where(Empresa.ativa.is_(True))):
        with usar_empresa(eid):
            nome = db.session.get(Empresa, eid).nome
            try:
                from flask import has_request_context
                from erp.services import resumo_semanal
                base = request.host_url.rstrip("/") if has_request_context() else ""
                from erp.services import contador
                feitas = avisos.rotina()
                if db.session.get(Empresa, eid).treino_de is None:  # treino: só os avisos no celular, nada de e-mail
                    feitas += resumo_semanal.rotina(url_base=base) + contador.rotina()
                db.session.commit()
                linhas += [f"{nome}: avisos: {l}" for l in feitas]
            except Exception as e:  # um problema numa empresa não para as outras
                db.session.rollback()
                linhas.append(f"{nome}: avisos: ERRO {type(e).__name__}")
    return linhas or ["Nenhum aviso de rotina agora."]


def cobrancas():
    """Confere as cobranças do Asaas em aberto e dá baixa no que foi pago."""
    from erp.services import asaas
    linhas = []
    for eid in _empresas(db.select(Empresa.id).where(Empresa.asaas_chave != "", Empresa.asaas_chave.isnot(None))):
        with usar_empresa(eid):
            e = db.session.get(Empresa, eid)
            try:
                n = asaas.sincronizar(e)
                db.session.commit()
                if n:
                    linhas.append(f"{e.nome}: cobranças: {n} baixada(s)")
            except asaas.ErroAsaas as ex:
                db.session.rollback()
                linhas.append(f"{e.nome}: cobranças: ERRO {ex}")
    return linhas or ["Nenhuma cobrança paga agora."]


def regua():
    """Lembretes de cobrança por e-mail (régua), uma vez por parcela e dia da régua."""
    from flask import has_request_context

    from erp.services import regua as svc
    base = request.host_url.rstrip("/") if has_request_context() else ""
    linhas = []
    for eid in _empresas(db.select(Empresa.id).where(Empresa.regua_ligada.is_(True), Empresa.treino_de.is_(None))):
        with usar_empresa(eid):
            nome = db.session.get(Empresa, eid).nome
            try:
                feitas = svc.rotina(url_base=base)
                db.session.commit()
                linhas += [f"{nome}: {l}" for l in feitas]
            except Exception as e:
                db.session.rollback()
                linhas.append(f"{nome}: régua: ERRO {type(e).__name__}")
    return linhas or ["Nenhum lembrete de cobrança agora."]


def _token_ok():
    esperado = current_app.config.get("ROTINAS_TOKEN") or ""
    enviado = request.headers.get("X-Rotinas-Token") or ""
    return len(esperado) >= 24 and secrets.compare_digest(enviado, esperado)


@bp.post("/rotinas/backup/empresas")
def backup_empresas():
    if not _token_ok():
        abort(404)
    # a empresa de treino não entra na cópia de segurança
    return jsonify(empresas=[i for i in _empresas(db.select(Empresa.id).where(Empresa.ativa.is_(True),
                                                                             Empresa.treino_de.is_(None)))])


@bp.post("/rotinas/backup/<int:eid>")
def backup(eid):
    """A cópia de uma empresa, para a cópia automática diária (GitHub Actions)."""
    from flask import send_file

    from erp.services import backup as svc
    if not _token_ok():
        abort(404)
    if db.session.execute(db.select(Empresa.id).where(Empresa.id == eid)).scalar() is None:
        abort(404)
    arquivo, nome, _ = svc.gerar(eid, arquivos=request.args.get("arquivos") == "1")
    svc.registrar_automatica(eid)
    return send_file(arquivo, mimetype="application/zip", as_attachment=True, download_name=nome)


@bp.post("/rotinas/teste-copia/<int:eid>")
def teste_copia(eid):
    """Resultado do teste mensal de restauração da cópia (GitHub Actions): fica na Saúde do sistema da empresa."""
    if not _token_ok():
        abort(404)
    if db.session.execute(db.select(Empresa.id).where(Empresa.id == eid)).scalar() is None:
        abort(404)
    d = request.get_json(silent=True) or {}
    from erp.services import saude
    r = saude.registrar_teste_copia(eid, d, "automático (GitHub)")
    return jsonify(ok=r["ok"])


@bp.post("/rotinas/executar")
def executar():
    esperado = current_app.config.get("ROTINAS_TOKEN") or ""
    enviado = request.headers.get("X-Rotinas-Token") or ""
    if len(esperado) < 24 or not secrets.compare_digest(enviado, esperado):
        abort(404)  # sem a senha, o endereço nem parece existir
    ok, linhas = rodar_todas()
    return jsonify(ok=ok, resultado=linhas)


def rodar_todas():
    """Roda as rotinas de todas as empresas e guarda o resultado na Saúde do sistema."""
    linhas = banco() + agenda() + cobrancas() + regua() + notificacoes()
    ok = not any("ERRO" in l for l in linhas)
    from erp.services import saude
    nomes = {n: i for i, n in db.session.execute(db.select(Empresa.id, Empresa.nome),
                                                     execution_options={"todas_empresas": True})}
    for l in linhas:
        if "ERRO" in l:  # o erro fica com a empresa da linha ("Nome: ..."); sem empresa, ninguém vê na tela
            eid = next((i for n, i in nomes.items() if n and l.startswith(f"{n}:")), None)
            saude.registrar_erro(RuntimeError(l), "rotinas de hora em hora", "POST", empresa_id=eid)
    saude.guardar_estado("rotinas", {"ok": ok, "resultado": linhas})
    db.session.commit()
    _ULTIMA["em"] = time.time()
    return ok, linhas


# O agendador do GitHub atrasa ou pula o "de hora em hora". Como o UptimeRobot chama /ping a cada 5 minutos,
# o próprio servidor dispara as rotinas se a última passou de 1 hora (em segundo plano, sem atrasar o /ping).
_ULTIMA = {"em": time.time()}  # a primeira só 1 hora depois de o servidor subir
_TRAVA = threading.Lock()
INTERVALO = 3600


def talvez_rodar(app, host_url):
    if app.config.get("TESTING") or time.time() - _ULTIMA["em"] < INTERVALO or not _TRAVA.acquire(blocking=False):
        return False
    _ULTIMA["em"] = time.time()  # marca já: outro /ping não dispara de novo enquanto esta roda

    def trabalho():
        try:
            with app.test_request_context("/", base_url=host_url):
                rodar_todas()
        except Exception:
            app.logger.exception("rotinas disparadas pelo /ping")
            db.session.rollback()
        finally:
            db.session.remove()
            _TRAVA.release()

    threading.Thread(target=trabalho, daemon=True).start()
    return True


@bp.post("/rotinas/versao")
def versao():
    """Qual commit está publicado (a checagem espera a publicação nova antes de abrir as telas)."""
    if not _token_ok():
        abort(404)
    from erp.services import saude
    return jsonify(commit=saude.commit_publicado())


@bp.post("/rotinas/checagem")
def checagem():
    if not _token_ok():
        abort(404)
    from erp.services import saude
    return jsonify(saude.checar())
