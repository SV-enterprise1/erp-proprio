"""Vendas (pedido manual e PDV): orçamento -> confirmada (baixa o estoque, guarda o custo e cria as contas a
receber) -> cancelada (devolve o estoque e apaga as contas)."""
from decimal import Decimal

from erp.models import Caixa, Cliente, Lancamento, Produto, Venda, VendaItem, agora_utc, db, proximo_numero
from erp.services import estoque
from erp.util import CENTAVO, ZERO, data_br, hoje, ler_prazos, parcelas

STATUS = {"orcamento": "Orçamento", "confirmada": "Confirmada", "cancelada": "Cancelada"}
FORMAS = {"dinheiro": "Dinheiro", "pix": "Pix", "debito": "Cartão de débito", "credito": "Cartão de crédito",
          "boleto": "Boleto", "prazo": "A prazo (crediário)"}
A_PRAZO = ("boleto", "prazo")  # geram parcelas em aberto; as outras entram como recebidas


class ErroVenda(Exception):
    pass


def nova(origem="pedido", vendedor=None, cliente=None, caixa=None):
    v = Venda(numero=proximo_numero("venda"), origem=origem, status="orcamento",
              vendedor_id=vendedor.id if vendedor else None, caixa_id=caixa.id if caixa else None)
    definir_cliente(v, cliente)
    db.session.add(v)
    db.session.flush()  # o id entra no kardex e nas contas
    return v


def definir_cliente(v, cliente):
    v.cliente = cliente
    v.cliente_nome = cliente.nome if cliente else ""


def incluir(v, p, quantidade, preco=None):
    quantidade = Decimal(quantidade)
    if quantidade <= 0:
        raise ErroVenda("Quantidade precisa ser maior que zero.")
    if p.unidade == "UN" and quantidade != quantidade.to_integral():
        raise ErroVenda(f"{p.nome} é vendido por unidade: use quantidade inteira.")
    preco = Decimal(p.preco if preco is None else preco).quantize(CENTAVO)
    item = next((i for i in v.itens if i.produto_id == p.id and Decimal(i.preco) == preco), None)
    if item:
        item.quantidade = Decimal(item.quantidade) + quantidade
    else:
        item = VendaItem(produto=p, quantidade=quantidade, preco=preco)
        v.itens.append(item)
    recalcular(v)
    return item


def validar_desconto(v, u):
    """Vendedor e caixa dão até o desconto máximo da empresa (em Configurações) sobre o preço de tabela, somando o
    desconto em R$ e preço de item baixado à mão. Acima disso, só gerente ou dono."""
    from erp.models import Empresa
    if u is None or u.papel in ("dono", "gerente"):
        return
    tabela = sum((Decimal(i.produto.preco or 0) * Decimal(i.quantidade) for i in v.itens if i.produto), Decimal(0))
    if tabela <= 0:
        return
    e = db.session.get(Empresa, v.empresa_id)
    maximo = Decimal(e.desconto_max if e and e.desconto_max is not None else 10)
    pago = Decimal(v.subtotal or 0) - Decimal(v.desconto or 0)
    if pago < (tabela * (1 - maximo / 100)).quantize(CENTAVO):
        raise ErroVenda(f"Desconto passa de {maximo:.0f}% do preço de tabela: só gerente ou dono aprova.")


def recalcular(v):
    v.total = max(v.subtotal - Decimal(v.desconto or 0) + Decimal(v.acrescimo or 0), ZERO).quantize(CENTAVO)


def em_aberto_do_cliente(cliente, exceto=None):
    q = db.session.query(db.func.coalesce(db.func.sum(Lancamento.valor), 0)).filter(
        Lancamento.tipo == "receber", Lancamento.pago_em.is_(None), Lancamento.cliente_id == cliente.id)
    if exceto:
        q = q.filter(db.or_(Lancamento.venda_id.is_(None), Lancamento.venda_id != exceto.id))
    return Decimal(q.scalar() or 0)


def confirmar(v, forma, prazo="", autor="", permitir_sem_estoque=True):
    """Fecha a venda. Levanta ErroVenda (nada é gravado pela função nesse caso)."""
    if v.status != "orcamento":
        raise ErroVenda("Esta venda já foi confirmada ou cancelada.")
    if not v.itens:
        raise ErroVenda("A venda está sem itens.")
    if forma not in FORMAS:
        raise ErroVenda("Escolha a forma de pagamento.")
    try:
        dias = ler_prazos(prazo) if forma in A_PRAZO else []
    except ValueError:
        raise ErroVenda("Prazo inválido: use dias separados por barra, como 30/60/90.")
    recalcular(v)
    if forma in A_PRAZO:
        if not v.cliente:
            raise ErroVenda("Venda a prazo precisa de cliente cadastrado.")
        if v.cliente.limite_credito is not None and \
                em_aberto_do_cliente(v.cliente, v) + Decimal(v.total) > Decimal(v.cliente.limite_credito):
            raise ErroVenda(f"Passa do limite de crédito de {v.cliente.nome}.")
    if not permitir_sem_estoque:
        for i in v.itens:
            if Decimal(i.produto.estoque) < Decimal(i.quantidade):
                raise ErroVenda(f"Estoque insuficiente de {i.produto.nome}.")
    for i in v.itens:
        i.custo_unitario = estoque.custo_atual(i.produto)
        estoque.movimentar(i.produto, -Decimal(i.quantidade), "venda", autor, venda_id=v.id)
    v.forma, v.prazo = forma, "/".join(str(d) for d in dias)
    v.status, v.confirmada_em = "confirmada", agora_utc()
    base = data_br(v.criada_em) if v.origem == "pedido" else hoje()
    for rotulo, venc, valor in parcelas(v.total, dias if forma in A_PRAZO else [], base):
        l = Lancamento(tipo="receber", categoria="Venda", descricao=f"Venda #{v.numero}" +
                       (f" · {v.cliente_nome}" if v.cliente_nome else ""), valor=valor, vencimento=venc,
                       forma=forma, parcela=rotulo, cliente_id=v.cliente_id)
        if forma not in A_PRAZO:
            l.pago_em, l.valor_pago = hoje(), valor
        v.lancamentos.append(l)
    return v


def cancelar(v, autor="", motivo=""):
    if v.status == "cancelada":
        raise ErroVenda("Esta venda já está cancelada.")
    if any(n.status == "contingencia" for n in v.notas):
        raise ErroVenda("Esta venda tem NFC-e em contingência: transmita a nota e cancele-a primeiro.")
    if any(n.status == "autorizada" for n in v.notas):
        raise ErroVenda("Esta venda tem NF-e autorizada: cancele a nota primeiro (ou faça uma nota de devolução).")
    if v.status == "confirmada":
        for i in v.itens:
            estoque.movimentar(i.produto, Decimal(i.quantidade), "cancelamento", autor, motivo, venda_id=v.id)
        for l in list(v.lancamentos):
            db.session.delete(l)
    v.status, v.cancelada_em = "cancelada", agora_utc()
    if motivo:
        v.observacoes = ((v.observacoes or "") + f"\nCancelada: {motivo}").strip()


def buscar_produto(termo):
    """Código, EAN ou parte do nome (para o PDV)."""
    termo = (termo or "").strip()
    if not termo:
        return []
    exato = Produto.query.filter(Produto.ativo.is_(True),
                                 db.or_(Produto.codigo == termo, Produto.ean == termo)).first()
    if exato:
        return [exato]
    return (Produto.query.filter(Produto.ativo.is_(True), Produto.nome.ilike(f"%{termo}%"))
            .order_by(Produto.nome).limit(15).all())


# ---------- caixa do PDV ----------
def caixa_aberto(usuario):
    return Caixa.query.filter_by(usuario_id=usuario.id, fechado_em=None).first()


def resumo_caixa(c):
    vendas = Venda.query.filter_by(caixa_id=c.id, status="confirmada").all()
    por_forma = {}
    for v in vendas:
        por_forma[v.forma] = por_forma.get(v.forma, ZERO) + Decimal(v.total)
    sangria = sum((Decimal(m.valor) for m in c.movimentos if m.tipo == "sangria"), ZERO)
    suprimento = sum((Decimal(m.valor) for m in c.movimentos if m.tipo == "suprimento"), ZERO)
    esperado = Decimal(c.abertura) + por_forma.get("dinheiro", ZERO) + suprimento - sangria
    return {"vendas": len(vendas), "total": sum(por_forma.values(), ZERO), "por_forma": por_forma,
            "sangria": sangria, "suprimento": suprimento, "esperado": esperado,
            "diferenca": (Decimal(c.contado) - esperado) if c.contado is not None else None}
