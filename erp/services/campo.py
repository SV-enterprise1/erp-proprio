"""Modo campo: apontamento de horas e saída/devolução de material feitos no celular sem internet.

O aparelho baixa uma vez a lista de OS abertas, colaboradores e materiais (`dados`), guarda cada lançamento numa
fila com uma chave única e envia quando a conexão volta (`receber`). Cada lançamento passa pelas mesmas regras da
tela normal (OS aberta, saldo, troca, reserva); o que for recusado volta com o motivo para a pessoa corrigir. A
chave impede lançar duas vezes se o envio se repetir (internet que cai no meio)."""
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from werkzeug.datastructures import MultiDict

from erp.models import Colaborador, LancamentoCampo, OrdemServico, Produto, agora_utc, db
from erp.services import almox
from erp.services import apontamento as svc_apont
from erp.util import MILESIMO, numero

TIPOS = ("apontamento", "retirada", "devolucao")
MAX_POR_ENVIO = 200
LIMITE_PRODUTOS = 5000


class ErroCampo(Exception):
    pass


def pode_apontar(u):
    return u.pode("os") or u.pode("almoxarifado")


def pode_saida(u):
    return u.pode("almoxarifado")


def dados(u, csrf):
    """O que o celular guarda para trabalhar sem internet (só o necessário para os formulários)."""
    saida = {"usuario": {"id": u.id, "nome": u.nome, "apontar": pode_apontar(u), "saida": pode_saida(u)},
             "csrf": csrf, "gerado_em": agora_utc().replace(tzinfo=timezone.utc).isoformat(),
             "os": [], "colaboradores": [], "produtos": []}
    if not (pode_apontar(u) or pode_saida(u)):
        return saida
    saida["os"] = [{"id": o.id, "numero": o.numero, "descricao": o.descricao[:80]}
                   for o in OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.numero.desc())]
    saida["colaboradores"] = [c.nome for c in Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome)]
    if pode_saida(u):
        saida["produtos"] = [{"id": p.id, "nome": p.nome_tecnico[:120], "codigo": p.codigo or "", "ean": p.ean or "",
                              "unidade": p.unidade,
                              "troca": bool(p.exige_troca)}
                             for p in Produto.query.filter(Produto.ativo.is_(True),
                                                           Produto.tipo.in_(("materia_prima", "consumivel")))
                             .order_by(Produto.nome).limit(LIMITE_PRODUTOS)]
    return saida


def _feito_em(texto):
    try:
        d = datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if d.tzinfo:
        d = d.astimezone(timezone.utc).replace(tzinfo=None)
    agora = agora_utc()
    return d if agora - timedelta(days=60) < d < agora + timedelta(hours=1) else None


def _rotulo(feito):
    if not feito:
        return "lançado sem internet"
    local = feito - timedelta(hours=3)  # horário de Brasília
    return f"lançado sem internet em {local:%d/%m %H:%M}"


def _aplicar(u, tipo, d, feito):
    if tipo == "apontamento":
        if not pode_apontar(u):
            raise ErroCampo("Seu usuário não aponta horas.")
        f = MultiDict({k: str(d.get(k) or "") for k in ("os", "colaborador", "horas", "data", "descricao")})
        try:
            c = svc_apont.apontar(f, u)
        except almox.ErroAlmox:
            raise ErroCampo("Informe quem trabalhou.")
        c.descricao = (c.descricao + f" ({_rotulo(feito)})")[:200]
        return f"{c.colaborador}: {d.get('horas')} h"
    if not pode_saida(u):
        raise ErroCampo("Seu usuário não registra saída de material.")
    o = OrdemServico.query.filter_by(id=int(d.get("os") or 0)).first()
    p = Produto.query.filter_by(id=int(d.get("produto") or 0)).first()
    if o is None:
        raise ErroCampo("Escolha a OS.")
    if p is None:
        raise ErroCampo("Material não encontrado no cadastro.")
    try:
        q = numero(str(d.get("quantidade") or ""), MILESIMO)
        texto_gasto = str(d.get("gasto_devolvido") or "").strip()
        gasto = numero(texto_gasto, MILESIMO) if texto_gasto else None
    except ValueError:
        raise ErroCampo("Confira a quantidade (como 2,5).")
    obs = " ".join(str(d.get("obs") or "").split())[:120]
    obs = (obs + " · " if obs else "") + _rotulo(feito)
    if tipo == "retirada":
        almox.retirar(o, p, q, d.get("quem"), u.nome, gasto, None, None, obs)
        return f"saída de {q.normalize():f} {p.unidade} de {p.nome_tecnico} na OS {o.numero}"
    almox.devolver(o, p, q, d.get("quem"), u.nome, None, obs)
    return f"devolução de {q.normalize():f} {p.unidade} de {p.nome_tecnico} na OS {o.numero}"


def receber(u, itens):
    """Grava a fila que veio do celular, um lançamento por vez. Devolve [{chave, situacao, mensagem}]."""
    if not isinstance(itens, list):
        raise ErroCampo("Envio inválido.")
    if len(itens) > MAX_POR_ENVIO:
        raise ErroCampo(f"No máximo {MAX_POR_ENVIO} lançamentos por envio.")
    resultados = []
    for it in itens:
        chave = str((it or {}).get("chave") or "")
        if not re.fullmatch(r"[A-Za-z0-9-]{8,40}", chave):
            resultados.append({"chave": chave[:40], "situacao": "recusado", "mensagem": "Lançamento sem código."})
            continue
        ja = LancamentoCampo.query.filter_by(chave=chave).first()
        if ja is not None:  # já chegou antes (o envio repetiu): não lança de novo
            resultados.append({"chave": chave, "situacao": ja.situacao, "mensagem": ja.mensagem})
            continue
        tipo, d = it.get("tipo"), it.get("dados") or {}
        feito = _feito_em(it.get("feito_em"))
        try:
            if tipo not in TIPOS or not isinstance(d, dict):
                raise ErroCampo("Tipo de lançamento desconhecido.")
            msg = _aplicar(u, tipo, d, feito)
            situacao = "ok"
        except (ErroCampo, almox.ErroAlmox, svc_apont.ErroApontamento, ValueError, ArithmeticError) as e:
            db.session.rollback()
            msg = str(e) if not isinstance(e, (ValueError, ArithmeticError)) else "Confira os números."
            situacao = "recusado"
        db.session.add(LancamentoCampo(chave=chave, tipo=tipo if tipo in TIPOS else "?", usuario_id=u.id,
                                       feito_em=feito, situacao=situacao, mensagem=msg[:300]))
        try:
            db.session.commit()  # o lançamento e o registro da chave entram juntos (ou nenhum dos dois)
        except IntegrityError:  # o mesmo envio chegou duas vezes ao mesmo tempo: vale o primeiro
            db.session.rollback()
            ja = LancamentoCampo.query.filter_by(chave=chave).first()
            situacao, msg = (ja.situacao, ja.mensagem) if ja else ("recusado", "Tente enviar de novo.")
        resultados.append({"chave": chave, "situacao": situacao, "mensagem": msg[:300]})
    return resultados
