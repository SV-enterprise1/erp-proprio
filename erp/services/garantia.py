"""Pós-obra e garantia: cada OS entregue tem garantia (12 meses por padrão, ajustável por OS). O cliente abre chamado
pelo portal (o que aconteceu e fotos), a empresa responde e, se for o caso, abre a OS de atendimento. Perto do
aniversário da obra e do fim da garantia, o sistema lembra de oferecer manutenção (repintura, revisão)."""
import calendar
from datetime import date, timedelta
from urllib.parse import quote

from erp.models import AvisoEnviado, ChamadoGarantia, Empresa, OrdemServico, db
from erp.util import hoje

STATUS = {"aberto": "Aberto", "agendado": "Agendado", "resolvido": "Resolvido", "recusado": "Fora da garantia"}
JANELA = 30  # lembrete 30 dias antes do aniversário/fim da garantia
MAX_FOTOS = 6


class ErroGarantia(Exception):
    pass


def _mais_meses(d, meses):
    m = d.month - 1 + meses
    ano, mes = d.year + m // 12, m % 12 + 1
    return date(ano, mes, min(d.day, calendar.monthrange(ano, mes)[1]))


def entregue_em(o):
    quando = o.entrega_em or o.encerrada_em
    return (quando - timedelta(hours=3)).date() if quando else None


def meses(o):
    if o.garantia_meses is not None:
        return o.garantia_meses
    e = db.session.get(Empresa, o.empresa_id)
    return e.garantia_meses if e and e.garantia_meses is not None else 12


def validade(o):
    d = entregue_em(o)
    return _mais_meses(d, meses(o)) if d and meses(o) else None


def situacao(o, d=None):
    d = d or hoje()
    v = validade(o)
    return {"entregue": entregue_em(o), "meses": meses(o), "ate": v, "valida": bool(v and v >= d),
            "dias": (v - d).days if v else None}


def abrir(o, descricao, nome="", telefone="", fotos=()):
    """Chamado vindo do portal. fotos = [(nome_arquivo, bytes)]."""
    from erp.services import almox, anexos, avisos
    if not entregue_em(o):
        raise ErroGarantia("O chamado abre depois da entrega da obra.")
    descricao = (descricao or "").strip()[:4000]
    if len(descricao) < 10:
        raise ErroGarantia("Conte o que aconteceu (pelo menos uma frase).")
    s = situacao(o)
    c = ChamadoGarantia(os_id=o.id, descricao=descricao, nome=" ".join((nome or "").split())[:120],
                        telefone=" ".join((telefone or "").split())[:30], dentro_garantia=s["valida"])
    db.session.add(c)
    db.session.flush()
    for n, (arq, conteudo) in enumerate([f for f in fotos if f and f[1]][:MAX_FOTOS], 1):
        try:
            a = anexos.anexar(o, arq, conteudo, f"Chamado #{c.id} - foto do cliente", c.nome or "cliente")
        except anexos.ErroAnexo as e:
            raise ErroGarantia(str(e))
        a.visivel_cliente = True
    almox.registrar(o, "cliente", f"Chamado #{c.id} do cliente ({'na' if s['valida'] else 'fora da'} garantia): "
                                  f"{descricao[:200]}", c.nome or "cliente")
    avisos.avisar("chamado_garantia", f"Chamado da OS {o.numero}" + ("" if s["valida"] else " (fora da garantia)"),
                  f"{o.cliente.nome if o.cliente else ''}: {descricao[:150]}", "/os/chamados", f"chamado-{c.id}")
    return c


def responder(c, status, resposta, autor=""):
    from erp.models import agora_utc
    from erp.services import almox
    if status not in STATUS:
        raise ErroGarantia("Escolha a situação.")
    c.status, c.resposta, c.respondido_em = status, (resposta or "").strip()[:4000], agora_utc()
    almox.registrar(c.os, "cliente", f"Chamado #{c.id}: {STATUS[status].lower()}" + (f" · {c.resposta[:200]}" if c.resposta else ""),
                    autor)


def abrir_os(c, autor=""):
    from erp.services import almox
    if c.os_servico_id:
        raise ErroGarantia("Este chamado já tem OS.")
    o = almox.nova_os(f"{'Garantia' if c.dentro_garantia else 'Manutenção'} da OS {c.os.numero}: {c.descricao[:200]}",
                      autor, c.os.cliente_id, observacoes=f"Chamado #{c.id} do cliente.\n{c.descricao}")
    o.local_obra = c.os.local_obra
    c.os_servico_id = o.id
    if c.status == "aberto":
        c.status = "agendado"
    return o


def oportunidades(d=None, dias=60):
    """Obras com aniversário ou fim de garantia nos próximos `dias`: hora de oferecer manutenção."""
    d = d or hoje()
    saida = []
    for o in (OrdemServico.query.filter(OrdemServico.interna.is_(False), OrdemServico.cliente_id.isnot(None),
                                        db.or_(OrdemServico.entrega_em.isnot(None), OrdemServico.status == "encerrada"))
              .options(db.selectinload(OrdemServico.cliente)).all()):
        ent = entregue_em(o)
        if not ent:
            continue
        anos = d.year - ent.year
        for k in (anos, anos + 1):
            if k < 1:
                continue
            aniv = _mais_meses(ent, 12 * k)
            if d <= aniv <= d + timedelta(days=dias):
                saida.append({"os": o, "data": aniv, "motivo": f"{k} ano(s) da entrega"})
        v = validade(o)
        if v and d <= v <= d + timedelta(days=dias):
            saida.append({"os": o, "data": v, "motivo": "fim da garantia"})
    saida.sort(key=lambda x: x["data"])
    return saida


def whatsapp(x):
    from erp.services.pedido_preco import numero_whatsapp
    o = x["os"]
    e = db.session.get(Empresa, o.empresa_id)
    texto = (f"Olá! Aqui é da {e.nome}. A obra \"{o.descricao}\" (OS {o.numero}) está completando "
             f"{x['motivo']} em {x['data']:%d/%m}. Que tal uma revisão (pintura, parafusos, soldas) para manter tudo "
             "em ordem? Podemos agendar uma visita sem compromisso.")
    n = numero_whatsapp(o.cliente.telefone if o.cliente else "")
    return f"https://wa.me/{n}?text={quote(texto)}" if n else f"https://wa.me/?text={quote(texto)}"


def rotina(d=None):
    """De manhã: lembra (uma vez por obra e motivo) de oferecer manutenção perto do aniversário/fim da garantia."""
    from erp.services import avisos
    d = d or hoje()
    linhas = []
    for x in oportunidades(d, JANELA):
        chave = f"posobra:{x['os'].id}:{x['data'].isoformat()}"
        if AvisoEnviado.query.filter_by(chave=chave).first():
            continue
        db.session.add(AvisoEnviado(chave=chave))
        n = avisos.avisar("pos_obra", f"Oferecer manutenção: OS {x['os'].numero}",
                          f"{x['os'].cliente.nome}: {x['motivo']} em {x['data']:%d/%m}.", "/os/chamados", f"posobra-{x['os'].id}")
        linhas.append(f"pós-obra: OS {x['os'].numero} ({n} aparelho(s))")
    return linhas
