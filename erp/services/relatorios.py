"""Relatórios: vendas por dia, lucro por produto/categoria/cliente/vendedor e curva ABC."""
from datetime import timedelta
from decimal import Decimal

from erp.models import Empresa, Venda, db
from erp.util import CEM, CENTAVO, ZERO, data_br, hoje, desarmar_planilha


def vendas_do_periodo(de, ate):
    vendas = Venda.query.filter(Venda.status == "confirmada",
                                Venda.confirmada_em >= _inicio(de), Venda.confirmada_em < _inicio(ate + timedelta(days=1))).all()
    return vendas


def _inicio(d):
    """Meia-noite de Brasília em UTC (o banco guarda UTC)."""
    from datetime import datetime
    return datetime(d.year, d.month, d.day) + timedelta(hours=3)


def por_dia(dias=30):
    ate = hoje()
    de = ate - timedelta(days=dias - 1)
    totais = {de + timedelta(days=n): ZERO for n in range(dias)}
    for v in vendas_do_periodo(de, ate):
        d = data_br(v.confirmada_em)
        if d in totais:
            totais[d] += Decimal(v.total)
    return [{"data": d, "total": t} for d, t in totais.items()]


def lucro(de, ate, empresa_id):
    emp = db.session.get(Empresa, empresa_id)
    imp = Decimal(emp.imposto_venda or 0)
    por = {"produto": {}, "categoria": {}, "cliente": {}, "vendedor": {}}
    total = {"receita": ZERO, "custo": ZERO, "impostos": ZERO, "sem_custo": 0}
    vendas = vendas_do_periodo(de, ate)
    for v in vendas:
        sub = v.subtotal
        fator = (Decimal(v.total) - Decimal(v.acrescimo or 0)) / sub if sub else ZERO  # desconto rateado
        for i in v.itens:
            receita = Decimal(i.preco) * Decimal(i.quantidade) * fator
            tem = i.custo_unitario is not None
            custo = Decimal(i.custo_unitario) * Decimal(i.quantidade) if tem else ZERO
            impostos = receita * imp / CEM
            total["receita"] += receita
            total["custo"] += custo
            total["impostos"] += impostos
            total["sem_custo"] += 0 if tem else 1
            p = i.produto
            chaves = {"produto": (p.id, p.nome), "categoria": ((p.categoria.nome if p.categoria else "—"),) * 2,
                      "cliente": (v.cliente_id or 0, v.cliente_nome or "Consumidor"),
                      "vendedor": (v.vendedor_id or 0, v.vendedor.nome if v.vendedor else "—")}
            for grupo, (chave, rotulo) in chaves.items():
                g = por[grupo].setdefault(chave, {"rotulo": rotulo, "qtd": ZERO, "receita": ZERO, "custo": ZERO,
                                                  "impostos": ZERO})
                g["qtd"] += Decimal(i.quantidade)
                g["receita"] += receita
                g["custo"] += custo
                g["impostos"] += impostos
    total["lucro"] = total["receita"] - total["custo"] - total["impostos"]
    total["margem"] = total["lucro"] * CEM / total["receita"] if total["receita"] else ZERO
    total["vendas"] = len(vendas)
    saida = {"total": total}
    for grupo, linhas in por.items():
        lista = []
        for g in linhas.values():
            g["lucro"] = g["receita"] - g["custo"] - g["impostos"]
            g["margem"] = g["lucro"] * CEM / g["receita"] if g["receita"] else ZERO
            lista.append(g)
        saida[grupo] = sorted(lista, key=lambda g: g["receita"], reverse=True)
    acumulado = ZERO
    for g in saida["produto"]:  # curva ABC pela receita
        acumulado += g["receita"]
        pct = acumulado * CEM / total["receita"] if total["receita"] else ZERO
        g["abc"] = "A" if pct <= 80 else ("B" if pct <= 95 else "C")
    return saida


def planilha(r, de, ate):
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Resumo"
    t = r["total"]
    for linha in (["Período", f"{de:%d/%m/%Y} a {ate:%d/%m/%Y}"], ["Vendas", t["vendas"]],
                  ["Receita", float(t["receita"])], ["Custo", float(t["custo"])],
                  ["Impostos (estimados)", float(t["impostos"])], ["Lucro", float(t["lucro"])],
                  ["Margem (%)", round(float(t["margem"]), 2)]):
        ws.append(linha)
    for chave, titulo in (("produto", "Produtos"), ("categoria", "Categorias"), ("cliente", "Clientes"),
                          ("vendedor", "Vendedores")):
        aba = wb.create_sheet(titulo)
        aba.append([titulo[:-1], "Quantidade", "Receita", "Custo", "Impostos", "Lucro", "Margem (%)"])
        for g in r[chave]:
            aba.append([str(g["rotulo"]), float(g["qtd"]), float(g["receita"].quantize(CENTAVO)),
                        float(g["custo"].quantize(CENTAVO)), float(g["impostos"].quantize(CENTAVO)),
                        float(g["lucro"].quantize(CENTAVO)), round(float(g["margem"]), 2)])
    for aba in wb.worksheets:
        for c in aba[1]:
            c.font = Font(bold=True)
        aba.column_dimensions["A"].width = 40
    saida = io.BytesIO()
    desarmar_planilha(wb).save(saida)
    return saida.getvalue()
