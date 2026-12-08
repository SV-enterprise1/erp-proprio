"""Produtividade por pessoa: os kg que cada um lançou em cada etapa das peças (corte, solda, montagem...), cruzados com
as horas apontadas no período (kg por hora). Base: o "quem fez" dos avanços das peças e o apontamento de horas."""
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from erp.models import AvancoPeca, Colaborador, OSCusto, PecaOS, db

FUSO = timedelta(hours=3)


def relatorio(de, ate):
    from erp.services.producao import ETAPAS
    ini = datetime.combine(de, time(0)) + FUSO
    fim = datetime.combine(ate + timedelta(days=1), time(0)) + FUSO
    linhas = (db.session.query(AvancoPeca.colaborador_id, AvancoPeca.etapa, AvancoPeca.quantidade, AvancoPeca.quando,
                               PecaOS.peso_kg)
              .join(PecaOS, PecaOS.id == AvancoPeca.peca_id)
              .filter(AvancoPeca.quando >= ini, AvancoPeca.quando < fim).all())
    nomes = {c.id: c for c in Colaborador.query.all()}
    pessoas = defaultdict(lambda: {"kg": defaultdict(Decimal), "pecas": defaultdict(int), "semanas": defaultdict(Decimal)})
    equipe = defaultdict(Decimal)
    sem_peso = 0
    for cid, etapa, q, quando, peso in linhas:
        kg = Decimal(peso or 0) * q
        if not peso:
            sem_peso += 1
        p = pessoas[cid]
        p["kg"][etapa] += kg
        p["pecas"][etapa] += q
        semana = (quando - FUSO).date()
        p["semanas"][semana - timedelta(days=semana.weekday())] += kg
        equipe[etapa] += kg
    horas = defaultdict(Decimal)
    for nome, h in (db.session.query(OSCusto.colaborador, db.func.sum(OSCusto.quantidade))
                    .filter(OSCusto.grupo == "mao_de_obra", OSCusto.data >= de, OSCusto.data <= ate)
                    .group_by(OSCusto.colaborador).all()):
        horas[(nome or "").strip().lower()] += Decimal(h or 0)
    resultado = []
    for cid, p in pessoas.items():
        c = nomes.get(cid)
        total = sum(p["kg"].values(), Decimal(0))
        h = horas.get(c.nome.strip().lower(), Decimal(0)) if c else Decimal(0)
        resultado.append({"c": c, "kg": dict(p["kg"]), "pecas": dict(p["pecas"]), "total": total, "horas": h,
                          "kg_h": (total / h).quantize(Decimal("0.1")) if h else None,
                          "semanas": dict(sorted(p["semanas"].items()))})
    resultado.sort(key=lambda r: (r["c"] is None, -r["total"]))
    semanas = sorted({s for r in resultado for s in r["semanas"]})[-8:]
    return {"linhas": resultado, "etapas": [e for e in ETAPAS if any(e in r["kg"] for r in resultado)],
            "nomes_etapas": ETAPAS, "equipe": dict(equipe), "total": sum(equipe.values(), Decimal(0)),
            "sem_nome": next((r for r in resultado if r["c"] is None), None), "sem_peso": sem_peso,
            "semanas": semanas, "de": de, "ate": ate}
