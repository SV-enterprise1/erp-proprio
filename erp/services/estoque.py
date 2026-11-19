"""Estoque: kardex (todo movimento fica registrado), ajuste, inventário, entrada de compra com custo médio e preço
calculado pelo markup (a formação de preço do painel da DEPIS, simplificada)."""
from decimal import ROUND_HALF_UP, Decimal

from erp.models import Empresa, MovimentoEstoque, Produto, db
from erp.util import CEM, CENTAVO, QUATRO, ZERO

TIPOS = {"venda": "Venda", "cancelamento": "Cancelamento de venda", "compra": "Compra recebida", "ajuste": "Ajuste",
         "inventario": "Inventário", "cadastro": "Cadastro", "retirada": "Saída para OS",
         "devolucao_os": "Devolução de OS"}
MOTIVOS_AJUSTE = ["Correção de contagem", "Perda ou avaria", "Uso interno", "Devolução de cliente", "Amostra", "Outro"]


def movimentar(p, quantidade, tipo, autor="", obs="", venda_id=None, compra_id=None, custo=None, os_id=None,
               colaborador=None, gasto_devolvido=None):
    """Soma `quantidade` (negativa = saída) ao estoque e grava a linha no kardex."""
    quantidade = Decimal(quantidade)
    p.estoque = Decimal(p.estoque or 0) + quantidade
    m = MovimentoEstoque(produto=p, tipo=tipo, quantidade=quantidade, saldo=p.estoque,
                         venda_id=venda_id, compra_id=compra_id, autor=(autor or "")[:120],
                         observacao=(obs or "")[:200], os_id=os_id, colaborador=colaborador,
                         gasto_devolvido=gasto_devolvido,
                         custo_unitario=Decimal(custo).quantize(QUATRO) if custo is not None else None)
    db.session.add(m)
    return m


def ajustar(p, novo, tipo="ajuste", autor="", obs=""):
    diferenca = Decimal(novo) - Decimal(p.estoque or 0)
    if diferenca:
        movimentar(p, diferenca, tipo, autor, obs)
    return diferenca


def entrada_compra(p, quantidade, custo, compra_id, autor="", os_id=None):
    """Entrada de mercadoria: novo custo médio = (estoque × médio + entrada × custo) / (estoque + entrada)."""
    quantidade, custo = Decimal(quantidade), Decimal(custo)
    antes = max(Decimal(p.estoque or 0), ZERO)
    if p.custo_medio is None or not antes:
        medio = custo
    else:
        medio = (Decimal(p.custo_medio) * antes + custo * quantidade) / (antes + quantidade)
    p.custo_medio = medio.quantize(QUATRO, ROUND_HALF_UP)
    movimentar(p, quantidade, "compra", autor, compra_id=compra_id, custo=custo, os_id=os_id)
    if p.preco_auto:
        sugerido = preco_sugerido(p)
        if sugerido:
            p.preco = sugerido


def custo_atual(p):
    """Custo médio; sem compra recebida, o preço do fornecedor principal (com IPI e ST)."""
    if p.custo_medio is not None and p.custo_medio > 0:
        return Decimal(p.custo_medio)
    fonte = next((c for c in p.custos if c.principal), None) or (p.custos[0] if p.custos else None)
    if not fonte:
        return None
    pct = Decimal(fonte.ipi_pct or 0) + Decimal(fonte.st_pct or 0) + Decimal(fonte.fornecedor.frete_pct or 0)
    return (Decimal(fonte.preco_compra) * (CEM + pct) / CEM).quantize(QUATRO)


def markup_de(p):
    if p.markup is not None:
        return Decimal(p.markup)
    if p.categoria and p.categoria.markup is not None:
        return Decimal(p.categoria.markup)
    emp = db.session.get(Empresa, p.empresa_id) if p.empresa_id else None
    return Decimal(emp.markup_padrao if emp else 60)


def preco_sugerido(p):
    custo = custo_atual(p)
    if custo is None:
        return None
    return (custo * (CEM + markup_de(p)) / CEM).quantize(CENTAVO, ROUND_HALF_UP)


def historico(pid, limite=300):
    return (MovimentoEstoque.query.filter_by(produto_id=pid)
            .order_by(MovimentoEstoque.quando.desc(), MovimentoEstoque.id.desc()).limit(limite).all())


def abaixo_do_minimo():
    return (Produto.query.filter(Produto.ativo.is_(True), Produto.estoque_minimo > 0,
                                 Produto.estoque <= Produto.estoque_minimo).order_by(Produto.nome).all())


def valor_em_estoque():
    total = ZERO
    for p in Produto.query.filter(Produto.ativo.is_(True), Produto.estoque > 0).all():
        c = custo_atual(p)
        if c:
            total += c * Decimal(p.estoque)
    return total.quantize(CENTAVO)
