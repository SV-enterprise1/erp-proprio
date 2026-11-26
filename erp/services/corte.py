"""Plano de corte de aço longo (perfil, cantoneira, barra, tubo).

Dada a lista de peças, decide de onde cortar cada uma para sobrar menos: primeiro os retalhos da prateleira, depois
barras inteiras do comprimento padrão do produto. Heurística "maior peça primeiro, no lugar onde sobra menos"
(best-fit decreasing), que fica perto do ótimo nos casos de oficina e roda na hora. Tudo em milímetros inteiros.

A espessura do corte (serra) e a menor sobra que vale guardar como retalho são informadas a cada plano."""
import re
from decimal import Decimal

from erp.services import almox

MM = Decimal(1000)


class ErroCorte(Exception):
    pass


def _mm(texto, unidade=None):
    v = Decimal(texto.replace(",", "."))
    unidade = (unidade or "").lower()
    if unidade == "mm":
        return int(v)
    if unidade == "cm":
        return int(v * 10)
    if unidade == "m":
        return int(v * MM)
    return int(v) if v > 20 else int(v * MM)  # sem unidade: até 20 é metro, acima é milímetro


NUM = r"(\d+(?:[.,]\d+)?)\s*(mm|cm|m)?"


def _comprimento_e_o_segundo(a, ua, b, ub):
    """Qual dos dois números é o comprimento: o que tem unidade; senão o que tem casas decimais; senão (dois
    inteiros) o maior, se passar de 20 (milímetros); senão o primeiro."""
    if ua or ub:
        return bool(ub) and not ua
    da, db = ("," in a or "." in a), ("," in b or "." in b)
    if da != db:
        return db
    va, vb = Decimal(a.replace(",", ".")), Decimal(b.replace(",", "."))
    if max(va, vb) > 20:
        return vb > va
    return False


def ler_pecas(texto):
    """Uma linha por peça: "1,20 x 4", "1200mm x 4", "4 x 1,2 m", "4 peças de 1200". Devolve [(mm, qtd)]."""
    pecas, erros = [], []
    for n, linha in enumerate((texto or "").splitlines()[:200], start=1):
        t = linha.strip().lower()
        if not t:
            continue
        achados = re.findall(NUM, t)
        if len(achados) == 1:  # só o comprimento: 1 peça
            achados.append(("1", ""))
        if len(achados) != 2:
            erros.append(f"linha {n}: \"{linha.strip()}\" (use comprimento x quantidade, ex.: 1,20 x 4)")
            continue
        (a, ua), (b, ub) = achados
        comp_e_b = _comprimento_e_o_segundo(a, ua, b, ub)
        comp, quant = (_mm(b, ub), a) if comp_e_b else (_mm(a, ua), b)
        try:
            q = int(Decimal(quant.replace(",", ".")))
        except Exception:
            q = 0
        if comp <= 0 or q <= 0 or q > 1000:
            erros.append(f"linha {n}: \"{linha.strip()}\"")
            continue
        pecas.append((comp, q))
    if erros:
        raise ErroCorte("Não entendi: " + "; ".join(erros) + ".")
    if not pecas:
        raise ErroCorte("Informe as peças, uma por linha (comprimento x quantidade).")
    return pecas


def planejar(p, pecas, serra_mm=3, sobra_minima_mm=300, usar_retalhos=True):
    """Plano de corte. `pecas` = [(mm, qtd)]. Devolve dict com as barras, totais e a comparação com o estoque."""
    if p.formato != "longo":
        raise ErroCorte("O plano de corte é para aço longo (perfil, cantoneira, barra, tubo).")
    if not p.comprimento_padrao:
        raise ErroCorte(f"Cadastre o comprimento da barra inteira de {p.nome_tecnico} (ex.: 6 m).")
    barra_mm = int(Decimal(p.comprimento_padrao) * MM)
    serra_mm, sobra_minima_mm = max(int(serra_mm), 0), max(int(sobra_minima_mm), 0)
    lista = sorted((c for c, q in pecas for _ in range(q)), reverse=True)
    grandes = [c for c in lista if c > barra_mm]
    if grandes:
        raise ErroCorte(f"Peça de {grandes[0] / 1000:g} m é maior que a barra de {barra_mm / 1000:g} m.")
    if len(lista) > 2000:
        raise ErroCorte("No máximo 2.000 peças por plano.")

    # "lugares" de onde cortar: retalhos disponíveis (ainda não usados) e barras já abertas
    retalhos = []
    if usar_retalhos and p.unidade == "M":
        for r in almox.retalhos(p):
            retalhos.append({"tipo": "retalho", "retalho": r, "inicio": int(Decimal(r.comprimento) * MM),
                             "livre": int(Decimal(r.comprimento) * MM), "cortes": []})
    abertas = []
    for peca in lista:
        candidatos = [x for x in abertas + retalhos if x["livre"] >= peca]
        if candidatos:
            lugar = min(candidatos, key=lambda x: (x["livre"] - peca, x["tipo"] == "barra"))
            if lugar in retalhos:
                retalhos.remove(lugar)
                abertas.append(lugar)
        else:
            lugar = {"tipo": "barra", "retalho": None, "inicio": barra_mm, "livre": barra_mm, "cortes": []}
            abertas.append(lugar)
        lugar["cortes"].append(peca)
        lugar["livre"] = max(lugar["livre"] - peca - serra_mm, 0)

    barras = []
    for x in abertas:
        usado = sum(x["cortes"])
        sobra = x["inicio"] - usado - serra_mm * len(x["cortes"])
        sobra = max(sobra, 0)
        segmentos, pos = [], 0  # para o desenho: (início, largura) de cada peça, em mm
        for c in x["cortes"]:
            segmentos.append((pos, c))
            pos += c + serra_mm
        barras.append({"tipo": x["tipo"], "retalho": x["retalho"], "inicio": x["inicio"], "cortes": x["cortes"],
                       "sobra": sobra, "aproveita": sobra >= sobra_minima_mm and sobra > 0, "segmentos": segmentos,
                       "sobra_x": min(pos, x["inicio"])})
    barras.sort(key=lambda b: (b["tipo"] != "retalho", -b["inicio"]))
    novas = sum(1 for b in barras if b["tipo"] == "barra")
    material = sum(b["inicio"] for b in barras)
    pecas_mm = sum(lista)
    retalho_novo = sum(b["sobra"] for b in barras if b["aproveita"])
    situacao = almox.situacao_fracionada(p) or {}
    inteiras = situacao.get("pecas")
    return {"barras": barras, "pecas": len(lista), "pecas_mm": pecas_mm, "barra_mm": barra_mm,
            "novas": novas, "retalhos_usados": sum(1 for b in barras if b["tipo"] == "retalho"),
            "material_mm": material, "retalho_novo_mm": retalho_novo,
            "perda_mm": material - pecas_mm - retalho_novo,
            "aproveitamento": (Decimal(pecas_mm) * 100 / material).quantize(Decimal("0.1")) if material else None,
            "inteiras_estoque": inteiras, "falta_comprar": max(novas - int(inteiras), 0) if inteiras is not None
            else None, "serra_mm": serra_mm, "sobra_minima_mm": sobra_minima_mm}
