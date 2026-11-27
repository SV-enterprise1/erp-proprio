"""Trabalho da IA fora da requisição (leitura de lista, de projeto, pesquisa de preços).

Esses trabalhos levam minutos, mais que o limite de uma página no servidor. O registro (cotação, projeto) guarda a
situação em `ia_situacao` ("lendo a lista", "erro: ...") e o início em `ia_inicio`; a página se atualiza sozinha
até terminar. Nos testes (IA_SINCRONO) o trabalho roda na hora, sem thread."""
import threading
from datetime import timedelta

from flask import current_app

from erp.models import agora_utc, db
from erp.tenant import usar_empresa

TEMPO_MAXIMO = timedelta(minutes=12)  # depois disso o trabalho é dado como perdido (o servidor reiniciou)


def ocupado(obj):
    if not obj.ia_situacao or obj.ia_situacao.startswith("erro"):
        return False
    return bool(obj.ia_inicio) and agora_utc() - obj.ia_inicio < TEMPO_MAXIMO


def situacao(obj):
    """Texto para a tela: trabalho em andamento, erro do último trabalho ou None."""
    if not obj.ia_situacao:
        return None
    if obj.ia_situacao.startswith("erro") or ocupado(obj):
        return obj.ia_situacao
    return "erro: a IA não terminou o trabalho (o servidor pode ter reiniciado). Tente de novo."


def iniciar(obj, texto, erro):
    """Marca o início; `erro` é a exceção a levantar se já houver trabalho em andamento."""
    if ocupado(obj):
        raise erro(f"A IA ainda está {obj.ia_situacao}; aguarde terminar.")
    obj.ia_situacao, obj.ia_inicio = texto, agora_utc()


def rodar(modelo, oid, funcao, args=(), conhecidos=()):
    """Roda `funcao(obj, *args)` numa thread, com a empresa do registro. Erro conhecido vira a mensagem dele na
    tela; outro erro vai para o log e aparece como falha inesperada."""
    app = current_app._get_current_object()
    eid = db.session.get(modelo, oid).empresa_id
    db.session.commit()

    def trabalho():
        obj = db.session.get(modelo, oid)
        try:
            funcao(obj, *args)
            obj.ia_situacao = ""
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            conhecido = isinstance(e, tuple(conhecidos))
            if not conhecido:
                app.logger.exception("trabalho da IA em segundo plano")
            obj = db.session.get(modelo, oid)
            obj.ia_situacao = ("erro: " + (str(e) if conhecido else "falha inesperada; tente de novo"))[:300]
            db.session.commit()

    def em_thread():
        with app.app_context(), usar_empresa(eid):
            try:
                trabalho()
            finally:
                db.session.remove()

    if app.config.get("IA_SINCRONO"):
        with usar_empresa(eid):
            trabalho()
    else:
        threading.Thread(target=em_thread, daemon=True, name=f"ia-{modelo.__tablename__}-{oid}").start()
