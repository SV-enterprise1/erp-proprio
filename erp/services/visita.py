"""Visita técnica: o técnico registra na obra (pelo celular, até sem internet) o que o cliente quer, as medidas, as
fotos e um croqui. A visita vira a OS (com as fotos nos anexos) e é a base do orçamento rápido e da proposta com IA."""
import base64
import json
import re

from erp.models import Cliente, OrdemServico, VisitaFoto, VisitaTecnica, db
from erp.util import data as ler_data
from erp.util import hoje

LIMITE_FOTO = 4 * 1024 * 1024
MAX_FOTOS = 30


class ErroVisita(Exception):
    pass


def _t(v, n):
    return " ".join(str(v or "").split())[:n]


def _imagem(dataurl, tipos=("image/jpeg", "image/png", "image/webp")):
    m = re.match(r"data:(image/[a-z]+);base64,(.*)$", dataurl or "", re.S)
    if not m or m.group(1) not in tipos:
        raise ErroVisita("Imagem inválida.")
    try:
        bruto = base64.b64decode(m.group(2), validate=True)
    except ValueError:
        raise ErroVisita("Imagem inválida.")
    if len(bruto) > LIMITE_FOTO:
        raise ErroVisita("Foto grande demais (limite de 4 MB).")
    return m.group(1), bruto


def medidas(v):
    try:
        return [m for m in json.loads(v.medidas or "[]") if isinstance(m, dict)]
    except ValueError:
        return []


def receber(u, d):
    """Grava a visita vinda do aparelho. Devolve (visita, nova?)."""
    chave = _t(d.get("chave"), 40)
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,40}", chave or ""):
        raise ErroVisita("Envio sem identificação.")
    ja = VisitaTecnica.query.filter_by(chave=chave).first()
    if ja:
        return ja, False
    servico = _t(d.get("servico"), 300)
    if not servico and not _t(d.get("cliente_nome"), 160):
        raise ErroVisita("Informe o cliente ou o serviço.")
    try:
        quando = ler_data(d.get("data")) or hoje()
    except ValueError:
        quando = hoje()
    os_id = None
    if d.get("os_id"):
        o = OrdemServico.query.filter_by(id=int(d["os_id"])).first()
        os_id = o.id if o else None
    lista = []
    for m in (d.get("medidas") or [])[:200]:
        if isinstance(m, dict) and (_t(m.get("descricao"), 120) or _t(m.get("valor"), 30)):
            lista.append({"descricao": _t(m.get("descricao"), 120), "valor": _t(m.get("valor"), 30),
                          "unidade": _t(m.get("unidade"), 10)})
    v = VisitaTecnica(chave=chave, os_id=os_id, cliente_nome=_t(d.get("cliente_nome"), 160),
                      contato=_t(d.get("contato"), 120), telefone=_t(d.get("telefone"), 30),
                      endereco=_t(d.get("endereco"), 300), data=quando, tecnico=_t(d.get("tecnico"), 120) or u.nome,
                      servico=servico, medidas=json.dumps(lista, ensure_ascii=False),
                      observacoes=str(d.get("observacoes") or "").strip()[:8000], autor=u.nome[:120])
    if v.cliente_nome:
        c = Cliente.query.filter(db.func.lower(Cliente.nome) == v.cliente_nome.lower()).first()
        v.cliente_id = c.id if c else None
    if d.get("croqui"):
        _, v.croqui = _imagem(d["croqui"], ("image/png",))
    for f in (d.get("fotos") or [])[:MAX_FOTOS]:
        mime, bruto = _imagem(f.get("imagem") if isinstance(f, dict) else "")
        v.fotos.append(VisitaFoto(mime=mime, conteudo=bruto, legenda=_t(f.get("legenda"), 200)))
    db.session.add(v)
    db.session.flush()
    if v.os_id:
        _para_os(v, v.os, u.nome)
    return v, True


def _para_os(v, o, autor):
    """Copia fotos e croqui para os anexos da OS e registra no diário."""
    from erp.services import almox, anexos
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
    for n, f in enumerate(v.fotos, 1):
        anexos.anexar(o, f"visita_{v.id}_foto{n}{ext.get(f.mime, '.jpg')}", f.conteudo,
                      f"Visita técnica: {f.legenda}" if f.legenda else "Visita técnica", autor)
    if v.croqui:
        anexos.anexar(o, f"visita_{v.id}_croqui.png", v.croqui, "Croqui da visita técnica", autor)
    almox.registrar(o, "visita", f"Visita técnica de {v.data:%d/%m} ({v.tecnico}): {len(medidas(v))} medida(s), "
                                 f"{len(v.fotos)} foto(s)", autor)


def criar_os(v, autor=""):
    from erp.services import almox
    if v.os_id:
        raise ErroVisita("Esta visita já tem OS.")
    c = v.cliente
    if c is None and v.cliente_nome:
        c = Cliente(nome=v.cliente_nome, telefone=v.telefone)
        db.session.add(c)
        db.session.flush()
        v.cliente_id = c.id
    obs = "\n".join(x for x in (f"Contato: {v.contato} {v.telefone}".strip() if v.contato or v.telefone else "",
                                f"Endereço: {v.endereco}" if v.endereco else "", v.observacoes) if x)
    o = almox.nova_os(v.servico or f"Serviço para {v.cliente_nome}", autor, c.id if c else None, observacoes=obs[:2000])
    if v.endereco and hasattr(o, "local_obra"):
        o.local_obra = v.endereco[:200]
    v.os_id = o.id
    db.session.flush()
    _para_os(v, o, autor)
    return o


def ligar(v, o, autor=""):
    if v.os_id:
        raise ErroVisita("Esta visita já tem OS.")
    v.os_id = o.id
    db.session.flush()
    _para_os(v, o, autor)


def texto(v):
    """Resumo da visita para a IA e para o orçamento rápido."""
    linhas = [f"Visita técnica em {v.data:%d/%m/%Y} por {v.tecnico}."]
    if v.servico:
        linhas.append(f"O que o cliente quer: {v.servico}")
    if v.endereco:
        linhas.append(f"Local: {v.endereco}")
    ms = medidas(v)
    if ms:
        linhas.append("Medidas: " + "; ".join(f"{m['descricao']} {m['valor']} {m['unidade']}".strip() for m in ms))
    if v.observacoes:
        linhas.append(f"Observações: {v.observacoes}")
    return "\n".join(linhas)
