"""Relatório diário de obra (RDO): por OS e dia, o clima, quem estava (da agenda), o que foi feito, as ocorrências e as
fotos, com a assinatura do responsável do cliente na tela do celular. Assinado, não muda mais. Vai para o histórico
da OS e para o data book."""
from erp.models import AlocacaoEquipe, OSAnexo, RelatorioObra, agora_utc, db
from erp.util import hoje

CLIMAS = {"sol": "Sol", "nublado": "Nublado", "chuva": "Chuva", "impraticavel": "Impraticável (parou)"}
MAX_FOTOS = 8


class ErroRdo(Exception):
    pass


def _txt(v, n):
    return (v or "").strip()[:n]


def equipe_da_agenda(o, d):
    alocs = AlocacaoEquipe.query.filter_by(os_id=o.id, data=d).all()
    return ", ".join(sorted({a.colaborador.nome for a in alocs if a.colaborador}))


def do_dia(o, d):
    return RelatorioObra.query.filter_by(os_id=o.id, data=d).first()


def salvar(o, d, f, fotos=(), autor=""):
    """Cria ou atualiza o RDO do dia (enquanto não assinado). fotos = [(nome, bytes)]."""
    from erp.services import almox, anexos
    if o.status == "cancelada":
        raise ErroRdo("OS cancelada.")
    d = d or hoje()
    if d > hoje():
        raise ErroRdo("O RDO é do dia de hoje ou de um dia que passou.")
    r = do_dia(o, d)
    if r and r.assinado_em:
        raise ErroRdo(f"O RDO de {d:%d/%m/%Y} já foi assinado pelo cliente e não muda mais.")
    for campo in ("clima_manha", "clima_tarde"):
        if f.get(campo) and f.get(campo) not in CLIMAS:
            raise ErroRdo("Escolha o clima.")
    atividades = _txt(f.get("atividades"), 6000)
    if len(atividades) < 5:
        raise ErroRdo("Escreva o que foi feito no dia.")
    novo = r is None
    if novo:
        r = RelatorioObra(os_id=o.id, data=d, autor=(autor or "")[:120])
        db.session.add(r)
    r.clima_manha, r.clima_tarde = f.get("clima_manha") or "", f.get("clima_tarde") or ""
    r.equipe = _txt(f.get("equipe"), 2000) or equipe_da_agenda(o, d)
    r.atividades, r.ocorrencias = atividades, _txt(f.get("ocorrencias"), 4000)
    db.session.flush()
    for nome, conteudo in [x for x in fotos if x and x[1]][:MAX_FOTOS]:
        try:
            a = anexos.anexar(o, nome, conteudo, f"RDO {d:%d/%m/%Y}", autor)
        except anexos.ErroAnexo as e:
            raise ErroRdo(str(e))
        a.rdo_id = r.id
    if novo:
        almox.registrar(o, "rdo", f"RDO de {d:%d/%m/%Y}: {atividades[:150]}", autor)
    return r


def assinar(r, nome, assinatura):
    from erp.services.portal import ErroPortal, _png
    if r.assinado_em:
        raise ErroRdo("Este RDO já foi assinado.")
    nome = " ".join((nome or "").split())[:120]
    if len(nome) < 3:
        raise ErroRdo("Escreva o nome de quem assina pelo cliente.")
    try:
        r.assinatura = _png(assinatura)
    except ErroPortal:
        raise ErroRdo("Assine no quadro antes de confirmar.")
    r.cliente_nome, r.assinado_em = nome, agora_utc()
    from erp.services import almox
    almox.registrar(r.os, "rdo", f"RDO de {r.data:%d/%m/%Y} assinado por {nome}", nome)


def fotos(r):
    return OSAnexo.query.filter_by(rdo_id=r.id).order_by(OSAnexo.id).all()


def da_os(o):
    return RelatorioObra.query.filter_by(os_id=o.id).order_by(RelatorioObra.data.desc()).all()
