"""Saúde do sistema: guarda os erros do servidor (agrupados) e avisa no celular de quem cuida das configurações;
guarda o resultado das rotinas; e faz a checagem depois de cada publicação, abrindo as telas principais como o dono
de cada empresa e anotando as que quebrarem."""
import hashlib
import json
import os
import traceback
from datetime import timedelta

from flask import current_app

from erp.models import Empresa, ErroSistema, EstadoSistema, OrdemServico, Usuario, agora_utc, db

PAGINAS = ["/painel", "/dono", "/os", "/os/cronograma", "/os/propostas", "/secao/producao", "/secao/financeiro",
           "/financeiro/?tipo=pagar", "/financeiro/?tipo=receber", "/financeiro/previsao", "/financeiro/regua",
           "/financeiro/ler-conta", "/relatorios/dre-mensal", "/relatorios/resumo-semanal", "/compras/",
           "/compras/cotacoes/", "/estoque/", "/estoque/certificados/", "/maquinas/", "/seguranca/", "/visitas",
           "/fiscal/nfse/", "/config/backup", "/config/cobranca", "/assistente", "/avisos", "/primeiros-passos",
           "/config/auditoria", "/config/saude", "/config/minha-senha", "/os/avaliacoes", "/agenda/", "/agenda/minha",
           "/os/chamados", "/oficina/tv", "/os/capacidade", "/soldagem", "/pessoas", "/eu",
           "/documentos-empresa", "/ferramentas", "/contador", "/despesas", "/qualidade/nc", "/implantacao", "/oficina", "/producao/produtividade"]


def commit_publicado():
    return (os.environ.get("RENDER_GIT_COMMIT") or "")[:40]


def guardar_estado(chave, valor):
    e = db.session.get(EstadoSistema, chave)
    if e is None:
        e = EstadoSistema(chave=chave)
        db.session.add(e)
    e.valor = json.dumps(valor, ensure_ascii=False, default=str)
    e.em = agora_utc()


def estado(chave):
    e = db.session.get(EstadoSistema, chave)
    if e is None:
        return None
    try:
        return {"em": e.em, **json.loads(e.valor or "{}")}
    except ValueError:
        return {"em": e.em}


# ---------- erros ----------
def registrar_erro(exc, rota="", metodo="", usuario="", empresa_id=None):
    """Guarda o erro (somando as vezes, se já existe aberto) e avisa. Nunca levanta: erro ao registrar erro some."""
    try:
        db.session.rollback()
        tb = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ else []
        onde = next((f"{f.filename.rsplit('/erp/', 1)[-1]}:{f.lineno}" for f in reversed(tb) if "/erp/" in f.filename), "")
        chave = hashlib.sha1(f"{type(exc).__name__}|{rota}|{onde}".encode()).hexdigest()[:16]
        detalhe = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-8000:]
        e = (ErroSistema.query.filter_by(chave=chave, empresa_id=empresa_id, resolvido=False).first())
        if e:
            e.vezes += 1
            e.ultimo_em = agora_utc()
            e.detalhe = detalhe
        else:
            e = ErroSistema(empresa_id=empresa_id, chave=chave, rota=rota[:200], metodo=metodo[:10],
                            tipo=type(exc).__name__[:120], mensagem=str(exc)[:500], detalhe=detalhe,
                            usuario=(usuario or "")[:120])
            db.session.add(e)
        db.session.commit()
        if empresa_id:
            _avisar(e, empresa_id)
        return e
    except Exception:  # o registro de erro nunca pode derrubar nada
        db.session.rollback()
        current_app.logger.exception("falha ao registrar erro")
        return None


def _avisar(e, empresa_id):
    from erp.services import avisos
    from erp.tenant import usar_empresa
    try:
        with usar_empresa(empresa_id):
            avisos.avisar("erro_sistema", f"Erro no sistema: {e.rota or e.tipo}",
                          f"{e.tipo}: {e.mensagem[:150]}" + (f" ({e.vezes}x)" if e.vezes > 1 else ""),
                          "/config/saude", "erro-sistema",
                          chave=f"erro:{e.chave}:{agora_utc():%Y%m%d%H}")
            db.session.commit()
    except Exception:
        db.session.rollback()


def ligar(app):
    """Liga o registro automático dos erros das telas."""
    from flask import g, got_request_exception, request

    def _ao_errar(sender, exception, **kw):
        # a transação da tela que errou pode ter ficado inválida: desfaz antes de ler o usuário e gravar o erro
        try:
            db.session.rollback()
            u = getattr(g, "usuario", None)
            regra = request.url_rule.rule if request.url_rule else request.path
            registrar_erro(exception, regra, request.method, u.nome if u else "", u.empresa_id if u else None)
        except Exception:  # registrar o erro nunca pode virar outro erro
            db.session.rollback()

    got_request_exception.connect(_ao_errar, app, weak=False)


def erros(empresa_id, abertos=True, limite=50):
    # só os da própria empresa: erro sem empresa (rotina geral) pode citar outras empresas
    q = ErroSistema.query.filter(ErroSistema.empresa_id == empresa_id)
    if abertos:
        q = q.filter(ErroSistema.resolvido.is_(False))
    return q.order_by(ErroSistema.ultimo_em.desc()).limit(limite).all()


# ---------- checagem depois de publicar ----------
def _paginas_da_empresa():
    from erp.models import Compra
    extras = []
    o = OrdemServico.query.order_by(OrdemServico.id.desc()).first()
    if o:
        extras += [f"/os/{o.id}", f"/os/{o.id}/orcamento", f"/os/{o.id}/qualidade", f"/os/{o.id}/databook.pdf",
                   f"/os/{o.id}/rdo"]
    c = Compra.query.order_by(Compra.id.desc()).first()
    if c:
        extras.append(f"/compras/{c.id}")
    return PAGINAS + extras


def checar(app=None, empresa_id=None):
    """Abre as telas principais como o dono de cada empresa (ou só de `empresa_id`, pelo botão da tela).
    Devolve {"ok", "total", "falhas", "commit"}."""
    from erp.tenant import usar_empresa
    app = app or current_app._get_current_object()
    falhas, total = [], 0
    consulta = (db.select(Usuario).join(Empresa, Empresa.id == Usuario.empresa_id)
                .where(Usuario.papel == "dono", Usuario.ativo.is_(True), Empresa.ativa.is_(True)).order_by(Usuario.id))
    if empresa_id:
        consulta = consulta.where(Usuario.empresa_id == empresa_id)
    donos = db.session.execute(consulta, execution_options={"todas_empresas": True}).scalars().all()
    vistos = set()
    for u in donos:
        if u.empresa_id in vistos:
            continue
        vistos.add(u.empresa_id)
        with usar_empresa(u.empresa_id):
            paginas = _paginas_da_empresa()
        cliente = app.test_client()
        with cliente.session_transaction() as s:
            s["uid"], s["sv"] = u.id, u.sessao_versao or 0
        for url in paginas:
            total += 1
            try:
                r = cliente.get(url)
                if r.status_code >= 500:
                    falhas.append({"empresa_id": u.empresa_id, "url": url, "status": r.status_code})
                elif r.status_code in (301, 302) and "/entrar" in (r.headers.get("Location") or ""):
                    # a checagem caiu para o login: não está conferindo nada (não pode passar como "ok")
                    falhas.append({"empresa_id": u.empresa_id, "url": url, "status": r.status_code,
                                   "erro": "checagem sem login"})
            except Exception as ex:  # em teste o erro sobe; no servidor vira 500
                falhas.append({"empresa_id": u.empresa_id, "url": url, "status": 500, "erro": type(ex).__name__})
    r = {"ok": not falhas, "total": total, "falhas": falhas, "commit": commit_publicado()}
    if not empresa_id:  # o resultado geral só é guardado pela checagem automática (todas as empresas)
        guardar_estado("checagem", r)
    db.session.commit()
    for f in falhas:
        from erp.services import avisos
        from erp.tenant import usar_empresa as usar
        with usar(f["empresa_id"]):
            avisos.avisar("erro_sistema", "Checagem depois da publicação: tela com erro", f"{f['url']} respondeu {f['status']}",
                          "/config/saude", "checagem", chave=f"checagem:{f['url']}:{agora_utc():%Y%m%d%H}")
            db.session.commit()
    return r


# ---------- teste de restauração da cópia ----------
DIAS_TESTE_COPIA = 40  # o teste roda todo mês; passou disso, a Saúde mostra atrasado


def registrar_teste_copia(empresa_id, r, origem):
    """Guarda o resultado (só os campos conhecidos, com tamanho limitado) e avisa se a cópia não restaurou."""
    problemas = [str(p)[:300] for p in (r.get("problemas") or [])][:30]
    limpo = {"ok": bool(r.get("ok")) and not problemas, "tabelas": int(r.get("tabelas") or 0),
             "registros": int(r.get("registros") or 0), "problemas": problemas, "origem": origem[:40]}
    guardar_estado(f"teste_copia:{empresa_id}", limpo)
    db.session.commit()
    if not limpo["ok"]:
        registrar_erro(RuntimeError("; ".join(problemas)[:500] or "a cópia não restaurou"),
                       "teste de restauração da cópia", "POST", empresa_id=empresa_id)
    return limpo


def _da_empresa(linhas, e):
    """Das linhas das rotinas (todas as empresas), só as gerais e as desta empresa."""
    nomes = [n for (n,) in db.session.execute(db.select(Empresa.nome), execution_options={"todas_empresas": True})
             if n and n != e.nome]
    return [l for l in linhas if l.startswith(f"{e.nome}:") or not any(l.startswith(f"{n}:") for n in nomes)]


def resumo(empresa_id):
    e = db.session.get(Empresa, empresa_id)
    rot = estado("rotinas")
    chk = estado("checagem")
    if rot:
        rot["resultado"] = _da_empresa(rot.get("resultado") or [], e)
        rot["ok"] = not any("ERRO" in l for l in rot["resultado"])
    if chk:
        chk["falhas"] = [f for f in chk.get("falhas") or [] if f.get("empresa_id") == empresa_id]
        chk["ok"] = not chk["falhas"]
    agora = agora_utc()
    tc = estado(f"teste_copia:{empresa_id}")
    return {"commit": commit_publicado(), "rotinas": rot,
            "rotinas_atrasadas": not rot or rot["em"] < agora - timedelta(hours=3),
            "checagem": chk, "backup_em": e.backup_em,
            "backup_atrasado": not e.backup_em or e.backup_em < agora - timedelta(days=2),
            "teste_copia": tc,
            "teste_copia_atrasado": not tc or tc["em"] < agora - timedelta(days=DIAS_TESTE_COPIA),
            "erros": erros(empresa_id)}
