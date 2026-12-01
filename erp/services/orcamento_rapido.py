"""Orçamento rápido por kg: a partir das OS encerradas (peso do aço consumido × quanto foi faturado), sugere o preço
de um serviço novo pelo peso, usando as OS mais parecidas (pela descrição). A IA estima o peso pela descrição quando
ainda não há levantamento."""
import json
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal

from erp.models import OrdemServico
from erp.services import almox
from erp.util import ZERO

PALAVRAS_VAZIAS = {"de", "da", "do", "das", "dos", "com", "para", "em", "e", "a", "o", "os", "as", "na", "no", "um",
                   "uma", "por", "sem", "tipo", "obra", "servico", "fabricacao", "fornecimento", "montagem", "instalacao"}
CENTAVO = Decimal("0.01")


class ErroOrcamentoRapido(Exception):
    pass


def _tokens(texto):
    t = unicodedata.normalize("NFKD", (texto or "").lower()).encode("ascii", "ignore").decode()
    return {p for p in re.findall(r"[a-z]{3,}", t) if p not in PALAVRAS_VAZIAS}


def _kg(l):
    """Peso (kg) do material consumido numa linha do resumo da OS; None se não dá para saber."""
    p, q = l["p"], Decimal(l["consumo"])
    un = (p.unidade or "").upper().replace("²", "2")
    if un == "KG":
        return q
    if not p.peso_unitario:
        return None
    peso = Decimal(p.peso_unitario)
    if un in ("M", "M2"):
        return q * peso
    if un in ("BR", "BARRA", "UN", "PC", "PÇ") and p.formato == "longo" and p.comprimento_padrao:
        return q * Decimal(p.comprimento_padrao) * peso
    return None


def peso_os(o):
    peso = sum((k for k in (_kg(l) for l in almox.resumo_os(o)["itens"] if l["consumo"] > 0) if k), ZERO)
    if not peso and o.peso_historico:  # OS importada do histórico: o peso veio da planilha
        return Decimal(o.peso_historico)
    return peso


def _pesos(oss):
    """Peso consumido de cada OS de uma vez (o mesmo de peso_os, em poucas consultas)."""
    from erp.models import MovimentoEstoque, Produto, db
    ids = [o.id for o in oss]
    consumo = {}
    for i in range(0, len(ids), 1000):
        for os_id, pid, q in db.session.execute(
                db.select(MovimentoEstoque.os_id, MovimentoEstoque.produto_id, -db.func.sum(MovimentoEstoque.quantidade))
                .where(MovimentoEstoque.os_id.in_(ids[i:i + 1000]),
                       MovimentoEstoque.tipo.in_(("retirada", "devolucao_os")))
                .group_by(MovimentoEstoque.os_id, MovimentoEstoque.produto_id)):
            consumo.setdefault(os_id, []).append((pid, Decimal(q or 0)))
    pids = {pid for lista in consumo.values() for pid, _ in lista}
    produtos = {p.id: p for p in Produto.query.filter(Produto.id.in_(pids)).all()} if pids else {}
    pesos = {}
    for o in oss:
        peso = sum((k for k in (_kg({"p": produtos[pid], "consumo": q}) for pid, q in consumo.get(o.id, [])
                                if q > 0 and pid in produtos) if k), ZERO)
        pesos[o.id] = Decimal(o.peso_historico) if not peso and o.peso_historico else peso
    return pesos


def historico(limite=400):
    """OS encerradas de cliente, com peso e faturamento: base do preço por kg."""
    from erp.services import margem, orcamento
    linhas = []
    oss = orcamento.precarregar(OrdemServico.query.filter(OrdemServico.status == "encerrada",
                                                          OrdemServico.interna.is_(False))
                                .order_by(OrdemServico.encerrada_em.desc()).limit(limite).all())
    pesos = _pesos(oss)
    for o in oss:
        peso = pesos[o.id]
        if peso < 1:
            continue
        m = margem.linha(o)
        receita = Decimal(m["receita"] or 0)
        if receita <= 0:
            continue
        custo = Decimal(m["custo_real"] or 0)
        linhas.append({"os": o, "peso": peso.quantize(Decimal("0.1")), "receita": receita, "custo": custo,
                       "preco_kg": (receita / peso).quantize(CENTAVO), "custo_kg": (custo / peso).quantize(CENTAVO),
                       "margem": m["margem_real"], "tokens": _tokens(o.descricao)})
    return linhas


def _quartil(valores, q):
    v = sorted(valores)
    if not v:
        return None
    pos = (len(v) - 1) * q
    baixo, alto = int(pos), min(int(pos) + 1, len(v) - 1)
    return (v[baixo] + (v[alto] - v[baixo]) * Decimal(str(pos - baixo))).quantize(CENTAVO, ROUND_HALF_UP)


def estimar(descricao, peso, hist=None):
    """Preço sugerido pelo peso: mediana do R$/kg das OS parecidas (ou de todas, se poucas parecidas)."""
    hist = historico() if hist is None else hist
    if not hist:
        raise ErroOrcamentoRapido("Ainda não há OS encerradas com material e faturamento para comparar. O orçamento "
                                  "por kg usa o histórico: encerre as OS com as saídas de material e o faturamento.")
    alvo = _tokens(descricao)
    for l in hist:
        uniao = alvo | l["tokens"]
        l["parecido"] = len(alvo & l["tokens"]) / len(uniao) if uniao else 0
    parecidas = sorted((l for l in hist if l["parecido"] > 0), key=lambda l: (-l["parecido"], -l["os"].numero))[:8]
    base = parecidas if len(parecidas) >= 2 else hist
    precos = [l["preco_kg"] for l in base]
    custos = [l["custo_kg"] for l in base]
    r = {"base": "parecidas" if base is parecidas else "todas", "n": len(base), "parecidas": parecidas,
         "preco_kg": _quartil(precos, 0.5), "preco_kg_min": _quartil(precos, 0.25),
         "preco_kg_max": _quartil(precos, 0.75), "custo_kg": _quartil(custos, 0.5), "peso": None}
    if peso:
        peso = Decimal(peso)
        r["peso"] = peso
        r["preco"] = (peso * r["preco_kg"]).quantize(CENTAVO)
        r["preco_min"] = (peso * r["preco_kg_min"]).quantize(CENTAVO)
        r["preco_max"] = (peso * r["preco_kg_max"]).quantize(CENTAVO)
        r["custo"] = (peso * r["custo_kg"]).quantize(CENTAVO)
        r["margem"] = ((r["preco"] - r["custo"]) * 100 / r["preco"]).quantize(Decimal("0.1")) if r["preco"] else None
    return r


SISTEMA = """Você é orçamentista de uma metalúrgica (estruturas metálicas, escadas, portões, guarda-corpos, \
mezaninos, coberturas). Estime o PESO DE AÇO (kg) do serviço descrito, listando as peças principais com perfil, \
medida e peso aproximado (use pesos de tabela: cantoneira, tubo, perfil U/I/W, chapa = espessura mm × 7,85 kg/m² \
por mm). Quando faltar medida, assuma o usual do mercado e diga a premissa. Não estime preço, só peso."""

FORMATO = {"type": "object", "additionalProperties": False, "required": ["peso_kg", "itens", "premissas"],
           "properties": {
               "peso_kg": {"type": "number"},
               "premissas": {"type": "array", "items": {"type": "string"}},
               "itens": {"type": "array", "items": {
                   "type": "object", "additionalProperties": False,
                   "required": ["descricao", "quantidade", "unidade", "peso_kg"],
                   "properties": {"descricao": {"type": "string"}, "quantidade": {"type": "number"},
                                  "unidade": {"type": "string"}, "peso_kg": {"type": "number"}}}}}}


def peso_ia(descricao):
    from erp.services import correspondencia
    descricao = " ".join((descricao or "").split())[:3000]
    if len(descricao) < 8:
        raise ErroOrcamentoRapido("Descreva o serviço com as medidas (ex.: escada marinheiro 6 m com gaiola).")
    r = correspondencia.chamar(SISTEMA, [{"role": "user", "content": descricao}], max_tokens=6000, timeout=120.0,
                               output_config={"format": {"type": "json_schema", "schema": FORMATO}})
    try:
        d = json.loads("".join(b.text for b in r.content if b.type == "text"))
        peso = Decimal(str(d["peso_kg"])).quantize(Decimal("0.1"))
    except (ValueError, KeyError, ArithmeticError):
        raise correspondencia.ErroIA("A IA devolveu a estimativa em formato inesperado; tente de novo.")
    if peso <= 0:
        raise ErroOrcamentoRapido("A IA não conseguiu estimar o peso; informe as medidas principais.")
    return {"peso": peso, "itens": d.get("itens", [])[:60], "premissas": [p for p in d.get("premissas", []) if p][:10]}
