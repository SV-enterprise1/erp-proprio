"""Faturamento da OS: gera as contas a receber do serviço, de uma vez ou em partes (sinal, medições, saldo).

O total faturado não passa do valor de venda da OS (o do orçamento: o combinado ou, sem ele, o preço sugerido) e
respeita o limite de crédito do cliente. Parcela ainda não recebida pode ser cancelada; a recebida, só depois de
estornar a baixa no financeiro."""
from datetime import date
from decimal import Decimal

from erp.models import Lancamento, OrdemServico, db
from erp.services import almox
from erp.services.financeiro import FORMAS
from erp.services.vendas import em_aberto_do_cliente
from erp.util import CENTAVO, ZERO, brl, dinheiro, hoje, ler_prazos, parcelas

CATEGORIA = "Serviço"


class ErroFaturamento(Exception):
    pass


def valor_da_os(o):
    """O valor de venda que vale para faturar: o combinado ou, sem ele, o preço sugerido do orçamento."""
    if o.valor_venda is not None:
        return Decimal(o.valor_venda)
    from erp.services import orcamento
    return orcamento.calcular(o)["sugerido"]


def resumo(o):
    faturas = list(o.faturas)
    faturado = sum((Decimal(l.valor) for l in faturas), ZERO)
    recebido = sum((Decimal(l.valor_pago or 0) for l in faturas if l.pago_em), ZERO)
    valor = valor_da_os(o)
    return {"faturas": faturas, "faturado": faturado, "recebido": recebido,
            "em_aberto": sum((Decimal(l.valor) for l in faturas if not l.pago_em), ZERO),
            "valor": valor, "a_faturar": max(valor - faturado, ZERO) if valor is not None else None}


def faturar(o, f, autor=""):
    """Lê o formulário (valor, prazos "30/60/90", data, forma, documento, observação) e cria as parcelas."""
    if o.status == "cancelada":
        raise ErroFaturamento("OS cancelada não é faturada.")
    if o.interna or not o.cliente_id:
        raise ErroFaturamento("OS interna ou sem cliente não é faturada. Escolha o cliente na OS antes.")
    r = resumo(o)
    if r["valor"] is None:
        raise ErroFaturamento("Defina o valor de venda no orçamento da OS antes de faturar.")
    try:
        valor = dinheiro(f.get("valor"), CENTAVO, r["a_faturar"])
        dias = ler_prazos(f.get("prazos"))
        base = date.fromisoformat(f.get("data")) if f.get("data") else hoje()
    except (ValueError, ArithmeticError):
        raise ErroFaturamento("Confira o valor (como 1.500,00), os prazos (como 30/60/90) e a data.")
    if valor <= 0:
        raise ErroFaturamento("Não há valor a faturar." if not r["a_faturar"] else "O valor precisa ser maior que zero.")
    if r["faturado"] + valor > r["valor"]:
        raise ErroFaturamento(f"Passa do valor de venda da OS ({brl(r['valor'])}); já faturado {brl(r['faturado'])}. "
                              "Se o valor mudou, ajuste o valor de venda no orçamento.")
    cliente = o.cliente
    if cliente.limite_credito is not None and em_aberto_do_cliente(cliente) + valor > Decimal(cliente.limite_credito):
        raise ErroFaturamento(f"Passa do limite de crédito de {cliente.nome} ({brl(cliente.limite_credito)}).")
    forma = f.get("forma") if f.get("forma") in FORMAS else "boleto"
    documento = (f.get("documento") or "").strip()[:60]
    descricao = (" ".join((f.get("descricao") or "").split()) or f"OS {o.numero} · {o.descricao}")[:160]
    criadas = []
    for rotulo, vencimento, parte in parcelas(valor, dias, base):
        l = Lancamento(tipo="receber", descricao=descricao, categoria=CATEGORIA, valor=parte, vencimento=vencimento,
                       parcela=rotulo, forma=forma, cliente_id=o.cliente_id, os_id=o.id, documento=documento,
                       data_emissao=base if documento else None,
                       observacao=(f.get("observacao") or "").strip()[:300])
        o.faturas.append(l)
        criadas.append(l)
    almox.registrar(o, "faturamento", f"Faturado {brl(valor)} em {len(criadas)} parcela(s)"
                    + (f" · NF {documento}" if documento else ""), autor)
    return criadas


def cancelar(o, lancamento, autor=""):
    if lancamento.os_id != o.id:
        raise ErroFaturamento("Essa parcela não é desta OS.")
    if lancamento.pago_em:
        raise ErroFaturamento("Parcela já recebida: estorne a baixa no financeiro antes de cancelar.")
    almox.registrar(o, "faturamento", f"Parcela cancelada: {brl(lancamento.valor)}"
                    f" (vencimento {lancamento.vencimento:%d/%m/%Y})", autor)
    o.faturas.remove(lancamento)
    if lancamento in db.session and lancamento.id is not None:
        db.session.delete(lancamento)
    else:
        db.session.expunge(lancamento)


def a_faturar():
    """OS encerradas com valor de venda e algo ainda por faturar (para os alertas do financeiro)."""
    lista = []
    from erp.services import orcamento
    for o in orcamento.precarregar(OrdemServico.query.filter(OrdemServico.status == "encerrada",
                                                             OrdemServico.interna.is_(False),
                                                             OrdemServico.cliente_id.isnot(None))
                                   .order_by(OrdemServico.encerrada_em).all()):
        r = resumo(o)
        if r["a_faturar"]:
            lista.append({"os": o, "a_faturar": r["a_faturar"]})
    return lista
