"""Cronograma das OS abertas por semana de entrega (previsão), com horas orçadas, feitas e a carga de cada semana.

Carga da semana = horas de mão de obra que ainda faltam (orçadas − feitas) nas OS com entrega naquela semana. A
capacidade (horas por semana da equipe) é informada na tela; nada fica fixo no sistema."""
from datetime import timedelta
from decimal import Decimal

from erp.models import OrdemServico, OSCusto, OSOrcamentoItem, db
from erp.util import ZERO, hoje

MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def _segunda(d):
    return d - timedelta(days=d.weekday())


def _horas(modelo, ids):
    if not ids:
        return {}
    return dict(db.session.query(modelo.os_id, db.func.sum(modelo.quantidade))
                .filter(modelo.os_id.in_(ids), modelo.grupo == "mao_de_obra").group_by(modelo.os_id).all())


def montar(semanas=8, capacidade=None, responsavel=""):
    d = hoje()
    inicio = _segunda(d)
    q = OrdemServico.query.filter_by(status="aberta")
    if responsavel:
        q = q.filter(OrdemServico.responsavel == responsavel)
    abertas = q.order_by(OrdemServico.previsao, OrdemServico.numero).all()
    ids = [o.id for o in abertas]
    orcadas = _horas(OSOrcamentoItem, ids)
    feitas = _horas(OSCusto, ids)

    def item(o):
        h_orc, h_feita = Decimal(orcadas.get(o.id) or 0), Decimal(feitas.get(o.id) or 0)
        return {"os": o, "orcadas": h_orc, "feitas": h_feita, "faltam": max(h_orc - h_feita, ZERO),
                "progresso": int(min(h_feita * 100 / h_orc, 100)) if h_orc else None,
                "estourou": bool(h_orc) and h_feita > h_orc,
                "atraso": (d - o.previsao).days if o.previsao and o.previsao < d else 0}

    atrasadas = [item(o) for o in abertas if o.previsao and o.previsao < d]
    sem_previsao = [item(o) for o in abertas if not o.previsao]
    lista_semanas = []
    for n in range(semanas):
        ini = inicio + timedelta(weeks=n)
        fim = ini + timedelta(days=6)
        itens = [item(o) for o in abertas if o.previsao and max(ini, d) <= o.previsao <= fim]
        carga = sum((x["faltam"] for x in itens), ZERO)
        lista_semanas.append({"inicio": ini, "fim": fim, "itens": itens, "carga": carga, "atual": n == 0,
                              "rotulo": f"{ini.day:02d}/{MESES[ini.month - 1]} a {fim.day:02d}/{MESES[fim.month - 1]}",
                              "uso": int(carga * 100 / capacidade) if capacidade else None,
                              "passou": bool(capacidade) and carga > capacidade})
    ultimo_dia = inicio + timedelta(weeks=semanas, days=-1)
    depois = [item(o) for o in abertas if o.previsao and o.previsao > ultimo_dia]
    carga_atrasadas = sum((x["faltam"] for x in atrasadas), ZERO)
    responsaveis = sorted({o.responsavel for o in OrdemServico.query.filter_by(status="aberta").all() if o.responsavel})
    return {"atrasadas": atrasadas, "carga_atrasadas": carga_atrasadas, "semanas": lista_semanas,
            "depois": depois, "sem_previsao": sem_previsao, "hoje": d, "capacidade": capacidade,
            "responsaveis": responsaveis, "total": len(abertas)}


def mudar_previsao(o, nova, autor=""):
    from erp.services import almox
    almox.exigir_aberta(o)
    antes = o.previsao
    o.previsao = nova
    almox.registrar(o, "previsao", "Previsão de entrega: "
                    + (f"{antes:%d/%m/%Y} → " if antes else "")
                    + (f"{nova:%d/%m/%Y}" if nova else "sem data"), autor)
