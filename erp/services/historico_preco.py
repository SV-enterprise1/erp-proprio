"""Histórico de preço por material e alerta de preço fora do normal.

O preço pago vem das compras recebidas (custo por unidade do estoque, já com IPI, ST e o frete rateado, como entra no
custo médio). A referência de um material é a média das compras dos últimos 6 meses, ponderada pela quantidade; sem
compra nesse prazo, vale a última compra (até 2 anos).

Na cotação, cada preço (com IPI) é comparado com a referência: 15% ou mais acima vira alerta; 40% ou mais abaixo
pede para conferir a unidade (preço de barra digitado como metro, kg como peça...)."""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from erp.models import Compra, Fornecedor, MovimentoEstoque, Produto, agora_utc, db
from erp.util import CEM, CENTAVO, ZERO

LIMITE_ALTA = Decimal(15)  # % acima da referência que vira alerta
LIMITE_BAIXA = Decimal(-40)  # % abaixo que pede para conferir a unidade
JANELA = timedelta(days=183)
LIMITE_ULTIMA = timedelta(days=730)
QUATRO = Decimal("0.0001")


def _compras(produto_ids, desde):
    q = (db.session.query(MovimentoEstoque.produto_id, MovimentoEstoque.quando, MovimentoEstoque.quantidade,
                          MovimentoEstoque.custo_unitario, Compra.numero, Fornecedor.nome)
         .outerjoin(Compra, Compra.id == MovimentoEstoque.compra_id)
         .outerjoin(Fornecedor, Fornecedor.id == Compra.fornecedor_id)
         .filter(MovimentoEstoque.tipo == "compra", MovimentoEstoque.custo_unitario.isnot(None),
                 MovimentoEstoque.quantidade > 0, MovimentoEstoque.quando >= desde))
    if produto_ids is not None:
        q = q.filter(MovimentoEstoque.produto_id.in_(list(produto_ids)))
    return q.order_by(MovimentoEstoque.quando).all()


def pontos(p, meses=24):
    """Compras do material, da mais antiga para a mais nova: [{data, preco, quantidade, fornecedor, compra}]."""
    desde = agora_utc() - timedelta(days=31 * meses)
    return [{"data": quando, "preco": Decimal(custo), "quantidade": Decimal(q), "fornecedor": forn or "—",
             "compra": num} for _, quando, q, custo, num, forn in _compras([p.id], desde)]


def _ref(linhas, agora):
    recentes = [l for l in linhas if l[1] >= agora - JANELA]
    if recentes:
        qtd = sum((Decimal(l[2]) for l in recentes), ZERO)
        valor = sum((Decimal(l[2]) * Decimal(l[3]) for l in recentes), ZERO)
        media = (valor / qtd) if qtd else Decimal(recentes[-1][3])
        return {"valor": media.quantize(QUATRO, ROUND_HALF_UP), "compras": len(recentes),
                "base": f"média de {len(recentes)} compra(s) em 6 meses", "ultima": linhas[-1]}
    ult = linhas[-1]
    return {"valor": Decimal(ult[3]).quantize(QUATRO), "compras": 1,
            "base": f"última compra, em {ult[1]:%d/%m/%Y}", "ultima": ult}


def referencias(produto_ids):
    """{produto_id: {valor, base, compras, ultima}} para vários materiais de uma vez."""
    ids = set(produto_ids)
    if not ids:
        return {}
    agora = agora_utc()
    por = {}
    for linha in _compras(ids, agora - LIMITE_ULTIMA):
        por.setdefault(linha[0], []).append(linha)
    return {pid: _ref(linhas, agora) for pid, linhas in por.items()}


def comparar(preco, ref):
    """Preço (por unidade do estoque, com IPI) contra a referência. Devolve None ou {pct, tipo, texto}."""
    if ref is None or not ref["valor"] or preco is None:
        return None
    pct = ((Decimal(preco) - ref["valor"]) * CEM / ref["valor"]).quantize(Decimal("0.1"), ROUND_HALF_UP)
    if pct >= LIMITE_ALTA:
        return {"pct": pct, "tipo": "acima",
                "texto": f"{pct:.0f}% acima do histórico (R$ {ref['valor']:.2f}, {ref['base']})".replace(".", ",", 1)}
    if pct <= LIMITE_BAIXA:
        return {"pct": pct, "tipo": "abaixo",
                "texto": f"{-pct:.0f}% abaixo do histórico (R$ {ref['valor']:.2f}): confira a unidade".replace(".", ",", 1)}
    return None


def alertas_cotacao(c, m):
    """{(item_id, fornecedor_id): alerta} para a matriz de uma cotação."""
    refs = referencias({l["i"].produto_id for l in m["linhas"]})
    saida = {}
    for l in m["linhas"]:
        ref = refs.get(l["i"].produto_id)
        for fid, v in l["precos"].items():
            unit = v["preco"] * (CEM + v["ipi"]) / CEM
            a = comparar(unit, ref)
            if a:
                saida[(l["i"].id, fid)] = a
    return saida, refs


def resumo(p):
    """Para a tela do produto: pontos, referência, mínimo, máximo e variação da última contra a referência."""
    pts = pontos(p)
    if not pts:
        return None
    ref = referencias([p.id]).get(p.id)
    precos = [x["preco"] for x in pts]
    ultima = pts[-1]
    return {"pontos": pts, "ref": ref, "min": min(precos), "max": max(precos), "ultima": ultima,
            "variacao": comparar(ultima["preco"], ref) if ref and ref["compras"] > 1 else None,
            "grafico": grafico(pts)}


def grafico(pts, largura=600, altura=160, margem=8):
    """Linha do preço no tempo, em coordenadas de SVG (sem estilo inline)."""
    if len(pts) < 2:
        return None
    t0, t1 = pts[0]["data"].timestamp(), pts[-1]["data"].timestamp()
    v0, v1 = min(x["preco"] for x in pts), max(x["preco"] for x in pts)
    if v1 == v0:
        v0, v1 = v0 * Decimal("0.9"), v1 * Decimal("1.1") or Decimal(1)
    def xy(x):
        px = margem + (x["data"].timestamp() - t0) / ((t1 - t0) or 1) * (largura - 2 * margem)
        py = altura - margem - float((x["preco"] - v0) / (v1 - v0)) * (altura - 2 * margem)
        return round(px, 1), round(py, 1)
    coords = [xy(x) for x in pts]
    return {"largura": largura, "altura": altura, "linha": " ".join(f"{a},{b}" for a, b in coords),
            "pontos": [{"x": a, "y": b, "titulo": f"{x['data']:%d/%m/%Y} · R$ {x['preco']:.2f} · {x['fornecedor']}"}
                       for (a, b), x in zip(coords, pts)],
            "min": v0, "max": v1}


def variacoes(meses=12):
    """Materiais comprados no período: última compra × referência anterior a ela (média dos 6 meses antes)."""
    agora = agora_utc()
    por = {}
    for linha in _compras(None, agora - timedelta(days=31 * meses)):
        por.setdefault(linha[0], []).append(linha)
    produtos = {p.id: p for p in Produto.query.filter(Produto.id.in_(list(por))).all()} if por else {}
    saida = []
    for pid, linhas in por.items():
        ult = linhas[-1]
        anteriores = [l for l in linhas[:-1] if l[1] >= ult[1] - JANELA]
        if anteriores:
            qtd = sum((Decimal(l[2]) for l in anteriores), ZERO)
            media = sum((Decimal(l[2]) * Decimal(l[3]) for l in anteriores), ZERO) / qtd if qtd else None
        else:
            media = None
        pct = ((Decimal(ult[3]) - media) * CEM / media).quantize(Decimal("0.1"), ROUND_HALF_UP) if media else None
        if pid in produtos:
            saida.append({"p": produtos[pid], "ultima": Decimal(ult[3]), "quando": ult[1], "fornecedor": ult[5] or "—",
                          "media": media.quantize(CENTAVO, ROUND_HALF_UP) if media else None, "pct": pct,
                          "compras": len(linhas)})
    saida.sort(key=lambda x: (x["pct"] is None, -(x["pct"] or 0)))
    return saida
