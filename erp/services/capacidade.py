"""Capacidade da oficina: as horas que a equipe tem por semana contra as horas que as OS abertas ainda precisam.

Capacidade = colaboradores ativos que contam na produção × horas produtivas por pessoa na semana (40 se não
configurado), menos as ausências marcadas na agenda (folga, férias, curso, atestado). Carga = horas de mão de obra
orçadas que ainda faltam em cada OS aberta (orçadas − apontadas).

A fila simula a oficina trabalhando as OS por ordem de entrega (atrasadas primeiro, depois pela previsão, as sem
previsão por último) até acabar a capacidade de cada semana. Daí sai o término estimado de cada OS, as que vão
atrasar e o prazo realista para uma obra nova."""
import math
from datetime import timedelta
from decimal import Decimal

from erp.models import AlocacaoEquipe, Colaborador, Empresa, OrdemServico, OSCusto, OSOrcamentoItem, db
from erp.util import ZERO, hoje

PADRAO_PESSOA = Decimal(40)
AUSENCIAS = ("folga", "férias", "ferias", "curso", "atestado", "licença", "licenca", "afastado", "feriado")
HORIZONTE = 52  # semanas
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def _segunda(d):
    return d - timedelta(days=d.weekday())


def _rotulo(ini):
    fim = ini + timedelta(days=4)
    return f"{ini.day:02d}/{MESES[ini.month - 1]} a {fim.day:02d}/{MESES[fim.month - 1]}"


def horas_pessoa(e):
    return Decimal(e.horas_pessoa_semana) if e and e.horas_pessoa_semana else PADRAO_PESSOA


def equipe():
    return Colaborador.query.filter_by(ativo=True, na_producao=True).order_by(Colaborador.nome).all()


def _ausencias(ids, de, ate, por_dia):
    """Horas fora da oficina por semana (segunda), pelas marcações da agenda sem OS."""
    saida = {}
    if not ids:
        return saida
    for a in AlocacaoEquipe.query.filter(AlocacaoEquipe.colaborador_id.in_(ids), AlocacaoEquipe.os_id.is_(None),
                                         AlocacaoEquipe.data >= de, AlocacaoEquipe.data <= ate).all():
        local = (a.local or "").lower()
        if a.data.weekday() >= 5 or not any(p in local for p in AUSENCIAS):
            continue
        h = por_dia if a.turno == "dia" else por_dia / 2
        k = _segunda(a.data)
        saida[k] = saida.get(k, ZERO) + h
    return saida


def _horas(modelo, ids):
    if not ids:
        return {}
    return {k: Decimal(v or 0) for k, v in db.session.query(modelo.os_id, db.func.sum(modelo.quantidade))
            .filter(modelo.os_id.in_(ids), modelo.grupo == "mao_de_obra").group_by(modelo.os_id).all()}


def _dias_uteis(segunda, d):
    """Dias úteis da semana ainda pela frente (a semana atual começa hoje)."""
    return [segunda + timedelta(days=i) for i in range(5) if segunda + timedelta(days=i) >= d]


def montar(e=None, d=None, nova_horas=None, excluir=None):
    from erp.tenant import empresa_atual_id
    e = e or db.session.get(Empresa, empresa_atual_id())
    d = d or hoje()
    pessoa = horas_pessoa(e)
    time = equipe()
    inicio = _segunda(d)
    fim_horizonte = inicio + timedelta(weeks=HORIZONTE)
    ausencias = _ausencias([c.id for c in time], inicio, fim_horizonte, pessoa / 5)

    semanas = []
    for n in range(HORIZONTE):
        seg = inicio + timedelta(weeks=n)
        dias = _dias_uteis(seg, d)
        cheia = pessoa * len(time)
        cap = max(cheia * len(dias) / 5 - ausencias.get(seg, ZERO), ZERO) if dias else ZERO
        semanas.append({"inicio": seg, "rotulo": _rotulo(seg), "dias": dias, "capacidade": cap, "carga": ZERO,
                        "ausencia": ausencias.get(seg, ZERO), "os": [], "atual": n == 0})

    abertas = [o for o in OrdemServico.query.filter_by(status="aberta").all() if o.id != excluir]
    ids = [o.id for o in abertas]
    orcadas, feitas = _horas(OSOrcamentoItem, ids), _horas(OSCusto, ids)
    fila, sem_horas = [], []
    for o in abertas:
        orc, feita = orcadas.get(o.id, ZERO), feitas.get(o.id, ZERO)
        if not orc:
            sem_horas.append({"os": o, "feitas": feita})
            continue
        faltam = orc - feita
        if faltam <= 0:
            continue
        fila.append({"os": o, "orcadas": orc, "feitas": feita, "faltam": faltam})
    fila.sort(key=lambda x: (x["os"].previsao is None, x["os"].previsao or d, x["os"].numero))

    livre = [s["capacidade"] for s in semanas]

    def encaixar(horas, consumir=True):
        """Põe `horas` nas semanas a partir da primeira com sobra; devolve (data de término, semana) ou (None, None)."""
        resto, sobra = Decimal(horas), list(livre)
        for i, s in enumerate(semanas):
            if sobra[i] <= 0:
                continue
            usa = min(resto, sobra[i])
            usado_antes = s["capacidade"] - sobra[i]
            sobra[i] -= usa
            resto -= usa
            if consumir:
                s["carga"] += usa
            if resto <= 0:
                if consumir:
                    livre[:] = sobra
                frac = (usado_antes + usa) / s["capacidade"]
                dia = s["dias"][max(math.ceil(frac * len(s["dias"])) - 1, 0)]
                return dia, i
        if consumir:
            livre[:] = sobra
        return None, None

    if not time:
        return {"equipe": [], "pessoa": pessoa, "semanas": [], "fila": fila, "sem_horas": sem_horas, "sem_equipe": True,
                "vao_atrasar": [], "carga_total": sum((x["faltam"] for x in fila), ZERO), "nova": None, "hoje": d}

    for x in fila:
        termino, i = encaixar(x["faltam"])
        x["termino"] = termino
        if i is not None:
            semanas[i]["os"].append(x)
        prev = x["os"].previsao
        x["atraso"] = (termino - prev).days if termino and prev and termino > prev else (
            None if termino else (999 if prev else None))
        x["ja_atrasada"] = bool(prev and prev < d)

    nova = None
    if nova_horas and nova_horas > 0:
        fim_fila, _ = encaixar(nova_horas, consumir=False)
        # passando na frente: começa já, com toda a capacidade
        resto, prioridade = Decimal(nova_horas), None
        for s in semanas:
            if s["capacidade"] <= 0:
                continue
            if resto <= s["capacidade"]:
                frac = resto / s["capacidade"]
                prioridade = s["dias"][max(math.ceil(frac * len(s["dias"])) - 1, 0)]
                break
            resto -= s["capacidade"]
        nova = {"horas": Decimal(nova_horas), "fim_fila": fim_fila, "prioridade": prioridade}

    ultima = max((i for i, s in enumerate(semanas) if s["carga"] > 0), default=0)
    mostrar = semanas[:max(ultima + 2, 8)]
    for s in mostrar:
        s["uso"] = int(s["carga"] * 100 / s["capacidade"]) if s["capacidade"] else None
        s["cheia"] = bool(s["capacidade"]) and s["carga"] >= s["capacidade"] * Decimal("0.95")
    livre_total = sum((s["capacidade"] - s["carga"] for s in semanas[:4]), ZERO)
    return {"equipe": time, "pessoa": pessoa, "semanas": mostrar, "fila": fila, "sem_horas": sem_horas,
            "sem_equipe": False, "vao_atrasar": [x for x in fila if x["atraso"] and not x["ja_atrasada"]],
            "atrasadas": [x for x in fila if x["ja_atrasada"]],
            "carga_total": sum((x["faltam"] for x in fila), ZERO),
            "capacidade_semana": pessoa * len(time), "livre_4_semanas": livre_total,
            "livre_em": next((s["inicio"] for s in semanas if s["capacidade"] - s["carga"] >= s["capacidade"] / 2
                              and s["capacidade"] > 0), None),
            "nova": nova, "hoje": d}


FOLGA_MATERIAL = 5  # dias úteis para comprar e receber o material depois do aceite


def _dias_uteis_entre(de, ate):
    return sum(1 for i in range(1, (ate - de).days + 1) if (de + timedelta(days=i)).weekday() < 5)


def prazo_proposta(o, e=None, d=None):
    """Prazo de entrega realista para a proposta da OS: as horas de mão de obra orçadas (menos as já feitas) entram
    no fim da fila da oficina, mais a folga do material. Devolve None (sem horas ou sem equipe) ou
    {"horas", "pronta", "dias_uteis", "texto"}."""
    d = d or hoje()
    orc = _horas(OSOrcamentoItem, [o.id]).get(o.id, ZERO)
    feitas = _horas(OSCusto, [o.id]).get(o.id, ZERO)
    faltam = orc - feitas
    if faltam <= 0:
        return None
    r = montar(e, d, nova_horas=faltam, excluir=o.id)
    if r["sem_equipe"] or not r["nova"] or not r["nova"]["fim_fila"]:
        return None
    pronta = r["nova"]["fim_fila"]
    dias = _dias_uteis_entre(d, pronta) + FOLGA_MATERIAL
    dias = -(-dias // 5) * 5  # arredonda para cima, de 5 em 5 (uma semana)
    return {"horas": faltam, "pronta": pronta, "dias_uteis": dias, "fila": r["carga_total"],
            "texto": f"{dias} dias úteis após o aceite"}


def horas_por_kg(limite=200):
    """Horas apontadas por kg nas OS encerradas (mediana): para estimar as horas de uma obra pelo peso."""
    from erp.services import orcamento_rapido
    oss = (OrdemServico.query.filter(OrdemServico.status == "encerrada", OrdemServico.interna.is_(False))
           .order_by(OrdemServico.encerrada_em.desc()).limit(limite).all())
    pesos = orcamento_rapido._pesos(oss)
    feitas = _horas(OSCusto, [o.id for o in oss])
    taxas = sorted(feitas[o.id] / pesos[o.id] for o in oss if pesos.get(o.id, 0) >= 1 and feitas.get(o.id, 0) > 0)
    if len(taxas) < 3:
        return None, len(taxas)
    meio = len(taxas) // 2
    med = taxas[meio] if len(taxas) % 2 else (taxas[meio - 1] + taxas[meio]) / 2
    return med.quantize(Decimal("0.001")), len(taxas)


def texto_aviso(d=None):
    """Segunda de manhã: OS que, pela capacidade, vão passar da previsão."""
    r = montar(d=d)
    x = r["vao_atrasar"]
    if not x:
        return "", ""
    return (f"Capacidade: {len(x)} OS devem atrasar",
            "; ".join(f"OS {i['os'].numero} entrega {i['os'].previsao:%d/%m}, termina ~"
                      + (f"{i['termino']:%d/%m}" if i["termino"] else "sem data") for i in x[:6])
            + ("…" if len(x) > 6 else ""))
