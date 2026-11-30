"""Agenda da equipe: quem vai para qual obra (ou fica na oficina) em cada dia, com carro, horário de saída e
ferramentas. Avisa carro em dois lugares ao mesmo tempo e OS com entrega na semana sem ninguém escalado; na
véspera, à tarde, cada um recebe no celular a agenda do dia seguinte (se o colaborador estiver ligado a um usuário)."""
import re
from datetime import timedelta

from erp.models import AlocacaoEquipe, AvisoEnviado, Colaborador, OrdemServico, Usuario, db
from erp.util import hoje

TURNOS = {"dia": "Dia todo", "manha": "Manhã", "tarde": "Tarde"}
HORA_AVISO = 17  # véspera, a partir das 17h


class ErroAgenda(Exception):
    pass


def segunda(d):
    return d - timedelta(days=d.weekday())


def semana(inicio):
    inicio = segunda(inicio)
    dias = [inicio + timedelta(days=i) for i in range(6)]  # segunda a sábado
    colabs = Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all()
    alocs = (AlocacaoEquipe.query.filter(AlocacaoEquipe.data >= dias[0], AlocacaoEquipe.data <= dias[-1])
             .order_by(AlocacaoEquipe.turno).all())
    grade = {}
    for a in alocs:
        grade.setdefault((a.colaborador_id, a.data), []).append(a)
    return {"inicio": inicio, "dias": dias, "colaboradores": colabs, "grade": grade,
            "conflitos": conflitos(alocs), "sem_equipe": sem_equipe(dias, alocs)}


def conflitos(alocs):
    """O mesmo carro em obras diferentes no mesmo dia/turno."""
    por = {}
    for a in alocs:
        if a.veiculo:
            turnos = ("manha", "tarde") if a.turno == "dia" else (a.turno,)
            for t in turnos:
                por.setdefault((a.veiculo.lower(), a.data, t), set()).add(a.os_id or a.local.lower())
    saida = []
    for (veic, d, t), destinos in sorted(por.items(), key=lambda x: (x[0][1], x[0][0])):
        if len(destinos) > 1:
            saida.append(f"{veic.title()} em {len(destinos)} lugares em {d:%d/%m} ({TURNOS[t].lower()})")
    return list(dict.fromkeys(saida))


def sem_equipe(dias, alocs):
    """OS abertas com entrega até o fim da semana e ninguém escalado nela na semana."""
    com_gente = {a.os_id for a in alocs if a.os_id}
    return (OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.interna.is_(False),
                                      OrdemServico.previsao.isnot(None), OrdemServico.previsao <= dias[-1],
                                      OrdemServico.previsao >= dias[0] - timedelta(days=14))
            .filter(OrdemServico.id.notin_(com_gente or [0])).order_by(OrdemServico.previsao).all())


def _hora(texto):
    t = (texto or "").strip()
    if not t:
        return ""
    m = re.fullmatch(r"(\d{1,2})[:h]?(\d{2})?", t)
    if not m or int(m.group(1)) > 23 or int(m.group(2) or 0) > 59:
        raise ErroAgenda("Hora de saída: use 7:00 ou 07h30.")
    return f"{int(m.group(1)):02d}:{int(m.group(2) or 0):02d}"


def alocar(colaborador_ids, de, ate, turno="dia", os_id=None, local="", veiculo="", saida="", ferramentas="", obs="",
           sabado=False, autor=""):
    """Escala os colaboradores nos dias (segunda a sexta; sábado se marcado). Troca o que já havia no mesmo turno."""
    if turno not in TURNOS:
        raise ErroAgenda("Escolha o turno.")
    if not colaborador_ids:
        raise ErroAgenda("Escolha quem vai.")
    if de is None:
        raise ErroAgenda("Informe o dia.")
    ate = ate or de
    if ate < de:
        raise ErroAgenda("A data final está antes da inicial.")
    if (ate - de).days > 31:
        raise ErroAgenda("Escale no máximo 31 dias de uma vez.")
    local = " ".join((local or "").split())[:200]
    if not os_id and not local:
        raise ErroAgenda("Escolha a OS ou escreva o local (oficina, folga, curso...).")
    o = OrdemServico.query.filter_by(id=os_id).first() if os_id else None
    if os_id and o is None:
        raise ErroAgenda("OS não encontrada.")
    saida = _hora(saida)
    colabs = Colaborador.query.filter(Colaborador.id.in_(colaborador_ids), Colaborador.ativo.is_(True)).all()
    n = 0
    d = de
    while d <= ate:
        if d.weekday() < 5 or (d.weekday() == 5 and sabado) or de == ate:
            for c in colabs:
                velhos = AlocacaoEquipe.query.filter_by(data=d, colaborador_id=c.id)
                velhos = velhos.all() if turno == "dia" else velhos.filter(AlocacaoEquipe.turno.in_((turno, "dia"))).all()
                for v in velhos:
                    db.session.delete(v)
                db.session.flush()
                db.session.add(AlocacaoEquipe(data=d, turno=turno, colaborador_id=c.id, os_id=o.id if o else None,
                                              local=local, veiculo=" ".join((veiculo or "").split())[:60], saida=saida,
                                              ferramentas=" ".join((ferramentas or "").split())[:300],
                                              obs=" ".join((obs or "").split())[:300], autor=(autor or "")[:120]))
                n += 1
        d += timedelta(days=1)
    db.session.flush()
    return n


def copiar_semana(inicio, autor=""):
    """Repete na semana de `inicio` a escala da semana anterior (só nos dias ainda vazios de cada pessoa)."""
    inicio = segunda(inicio)
    n = 0
    for a in AlocacaoEquipe.query.filter(AlocacaoEquipe.data >= inicio - timedelta(days=7),
                                         AlocacaoEquipe.data < inicio).all():
        nova = a.data + timedelta(days=7)
        if AlocacaoEquipe.query.filter_by(data=nova, colaborador_id=a.colaborador_id).first():
            continue
        if a.os_id and (a.os is None or a.os.status != "aberta"):
            continue  # OS encerrada não volta
        db.session.add(AlocacaoEquipe(data=nova, turno=a.turno, colaborador_id=a.colaborador_id, os_id=a.os_id,
                                      local=a.local, veiculo=a.veiculo, saida=a.saida, ferramentas=a.ferramentas,
                                      obs=a.obs, autor=(autor or "")[:120]))
        n += 1
    db.session.flush()
    return n


def onde(a):
    if a.os:
        return f"OS {a.os.numero} · {a.local or a.os.local_obra or a.os.descricao}"
    return a.local


def texto(a):
    partes = [onde(a)]
    if a.turno != "dia":
        partes.append(TURNOS[a.turno].lower())
    if a.veiculo:
        partes.append(f"carro {a.veiculo}")
    if a.saida:
        partes.append(f"sai {a.saida}")
    if a.ferramentas:
        partes.append(f"levar: {a.ferramentas}")
    if a.obs:
        partes.append(a.obs)
    return " · ".join(partes)


def minha(u, dias=7):
    c = Colaborador.query.filter_by(usuario_id=u.id).first()
    if c is None:
        return None, []
    d = hoje()
    return c, (AlocacaoEquipe.query.filter(AlocacaoEquipe.colaborador_id == c.id, AlocacaoEquipe.data >= d,
                                           AlocacaoEquipe.data <= d + timedelta(days=dias))
               .order_by(AlocacaoEquipe.data, AlocacaoEquipe.turno).all())


def rotina(agora_brasilia):
    """Véspera, à tarde: cada colaborador ligado a um usuário recebe a agenda de amanhã (uma vez)."""
    from erp.services import avisos
    if agora_brasilia.hour < HORA_AVISO:
        return []
    amanha = agora_brasilia.date() + timedelta(days=1)
    linhas = []
    por = {}
    for a in AlocacaoEquipe.query.filter_by(data=amanha).order_by(AlocacaoEquipe.turno).all():
        if a.colaborador and a.colaborador.usuario_id:
            por.setdefault(a.colaborador.usuario_id, []).append(a)
    for uid, alocs in por.items():
        chave = f"agenda:{amanha.isoformat()}:{uid}"
        if AvisoEnviado.query.filter_by(chave=chave).first():
            continue
        u = db.session.get(Usuario, uid)
        if u is None or not u.ativo or "agenda_amanha" in avisos.desligados(u):
            continue
        db.session.add(AvisoEnviado(chave=chave))
        db.session.flush()
        n = avisos.para_usuarios([u], f"Amanhã ({amanha:%d/%m}): {onde(alocs[0])}"[:120],
                                 " | ".join(texto(a) for a in alocs), "/agenda/minha", f"agenda-{amanha}")
        linhas.append(f"agenda de amanhã: {u.nome} ({n} aparelho(s))")
    return linhas
