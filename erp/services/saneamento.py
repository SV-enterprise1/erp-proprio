"""Saneamento do contas a receber (auditoria e correções com trilha) e alertas do financeiro."""
from datetime import timedelta
from decimal import Decimal

from erp.models import ExtratoLinha, Lancamento, LancamentoHistorico, NotaEntrada, Venda, db
from erp.services import banco
from erp.services.financeiro import fluxo
from erp.util import CENTAVO, ZERO, data, hoje, numero

FAIXAS = [("a_vencer", "A vencer", None, 0), ("ate30", "Vencido até 30 dias", 1, 30),
          ("ate90", "31 a 90 dias", 31, 90), ("ate180", "91 a 180 dias", 91, 180),
          ("mais180", "Mais de 180 dias", 181, None)]
NOMES_SUSPEITAS = {"venda_cancelada": "Venda cancelada e título ainda em aberto",
                   "parcelas_erradas": "Parcelas que não somam o total da venda",
                   "duplicados": "Possíveis duplicados (mesmo cliente, valor e vencimento)",
                   "sem_cliente": "Sem cliente e sem venda",
                   "antigos": "Vencidos há mais de 180 dias",
                   "fora_do_padrao": "Valor muito acima do normal (mais de 10× a mediana)"}


def auditoria_receber():
    """Envelhecimento do contas a receber em aberto e os títulos suspeitos (prováveis valores irreais)."""
    d = hoje()
    abertos = Lancamento.query.filter(Lancamento.tipo == "receber", Lancamento.pago_em.is_(None)).all()
    faixas = {k: {"nome": n, "valor": ZERO, "qtd": 0} for k, n, _, _ in FAIXAS}
    for l in abertos:
        atraso = (d - l.vencimento).days
        for k, _, de, ate in FAIXAS:
            if (de is None and atraso <= 0) or (de is not None and atraso >= de and (ate is None or atraso <= ate)):
                faixas[k]["valor"] += Decimal(l.valor)
                faixas[k]["qtd"] += 1
                break
    valores = sorted(Decimal(l.valor) for l in abertos)
    mediana = valores[len(valores) // 2] if valores else ZERO
    grupos = {k: [] for k in NOMES_SUSPEITAS}
    vistos = {}
    for l in abertos:
        if l.venda and l.venda.status == "cancelada":
            grupos["venda_cancelada"].append(l)
        if not l.cliente_id and not l.venda_id:
            grupos["sem_cliente"].append(l)
        if (d - l.vencimento).days > 180:
            grupos["antigos"].append(l)
        if mediana and Decimal(l.valor) > mediana * 10 and Decimal(l.valor) >= 1000:
            grupos["fora_do_padrao"].append(l)
        chave = (l.cliente_id, Decimal(l.valor), l.vencimento)
        if l.cliente_id and chave in vistos:
            for x in (vistos[chave], l):
                if x not in grupos["duplicados"]:
                    grupos["duplicados"].append(x)
        vistos.setdefault(chave, l)
    somas = (db.session.query(Lancamento.venda_id, db.func.sum(Lancamento.valor))
             .filter(Lancamento.tipo == "receber", Lancamento.venda_id.isnot(None))
             .group_by(Lancamento.venda_id).all())
    for vid, soma in somas:
        v = db.session.get(Venda, vid)
        if v and v.status == "confirmada" and abs(Decimal(soma) - Decimal(v.total)) > Decimal("0.05"):
            grupos["parcelas_erradas"] += [l for l in v.lancamentos if l.tipo == "receber" and not l.pago_em]
    suspeitos = {l.id for g in grupos.values() for l in g}
    return {"faixas": faixas, "grupos": grupos, "qtd": len(abertos), "mediana": mediana,
            "total": sum((Decimal(l.valor) for l in abertos), ZERO),
            "valor_suspeito": sum((Decimal(l.valor) for l in abertos if l.id in suspeitos), ZERO)}


def _registrar(l, acao, antes, depois, motivo, autor):
    pessoa = l.cliente or l.fornecedor
    db.session.add(LancamentoHistorico(
        lancamento_id=l.id, autor=(autor or "")[:120], acao=acao, antes=str(antes)[:120], depois=str(depois)[:120],
        motivo=(motivo or "")[:300],
        resumo=(f"{l.tipo} · {l.descricao} · {pessoa.nome if pessoa else 'sem cliente'} · "
                f"venc. {l.vencimento:%d/%m/%Y} · R$ {Decimal(l.valor):.2f}")[:300]))


def sanear(l, acao, f, autor=""):
    """Correção auditada de um título: valor, vencimento, baixa de recebimento antigo ou cancelamento.
    Devolve erro ou None."""
    motivo = " ".join((f.get("motivo") or "").split())
    if len(motivo) < 10:
        return "Explique o motivo da correção (pelo menos 10 letras): fica na trilha de auditoria."
    if l.pago_em and acao != "cancelar":
        return "Título já baixado: estorne a baixa antes."
    try:
        if acao == "valor":
            novo = numero(f.get("valor"), CENTAVO)
            if not 0 < novo < 100_000_000:
                return "Valor inválido."
            _registrar(l, "valor", f"R$ {Decimal(l.valor):.2f}", f"R$ {novo:.2f}", motivo, autor)
            l.valor = novo
        elif acao == "vencimento":
            nova = data(f.get("vencimento"))
            if not nova:
                return "Informe o novo vencimento."
            _registrar(l, "vencimento", f"{l.vencimento:%d/%m/%Y}", f"{nova:%d/%m/%Y}", motivo, autor)
            l.vencimento = nova
        elif acao == "baixa_antiga":
            quando = data(f.get("pago_em")) or l.vencimento
            _registrar(l, "baixa_antiga", "em aberto", f"recebido {quando:%d/%m/%Y}", motivo, autor)
            l.pago_em, l.valor_pago = quando, Decimal(l.valor)
            l.observacao = f"Baixa de saneamento: {motivo}"[:300]
        elif acao == "cancelar":
            _registrar(l, "cancelado", f"R$ {Decimal(l.valor):.2f}", "excluído", motivo, autor)
            for x in ExtratoLinha.query.filter_by(lancamento_id=l.id).all():
                x.status, x.lancamento_id = "pendente", None
            db.session.delete(l)
        else:
            return "Ação desconhecida."
    except (ValueError, ArithmeticError):
        return "Confira o valor ou a data."
    return None


def historico(limite=200):
    return LancamentoHistorico.query.order_by(LancamentoHistorico.id.desc()).limit(limite).all()


def alertas(dias=7, projecao=60):
    """Vencimentos, notas de fornecedor sem lançar, extrato sem conciliar e o dia em que o caixa previsto fica
    negativo (saldo do banco + o que vai entrar − o que vai sair)."""
    d = hoje()
    abertos = (Lancamento.query.filter(Lancamento.pago_em.is_(None), Lancamento.vencimento <= d + timedelta(days=dias))
               .order_by(Lancamento.vencimento).all())
    r = {}
    for t in ("receber", "pagar"):
        grupos = {"vencidos": [l for l in abertos if l.tipo == t and l.vencimento < d],
                  "hoje": [l for l in abertos if l.tipo == t and l.vencimento == d],
                  "semana": [l for l in abertos if l.tipo == t and d < l.vencimento <= d + timedelta(days=dias)]}
        for k in list(grupos):
            grupos[k + "_total"] = sum((Decimal(l.valor) for l in grupos[k]), ZERO)
        r[t] = grupos
    r["notas_entrada"] = NotaEntrada.query.filter(NotaEntrada.status.in_(("pendente", "resumo"))).count()
    r["extrato_pendente"] = ExtratoLinha.query.filter_by(status="pendente").count()
    saldo, contas = banco.saldo_total()
    r["saldo_banco"], r["contas"], r["negativo_em"] = saldo, contas, None
    if saldo is not None:
        linhas, _ = fluxo(d, d + timedelta(days=projecao))
        acumulado = Decimal(saldo)
        for linha in linhas:
            acumulado += linha["a_receber"] - linha["a_pagar"]
            if acumulado < 0:
                r["negativo_em"] = (linha["data"], acumulado)
                break
    from erp.services import faturamento
    r["os_a_faturar"] = faturamento.a_faturar()
    r["quantos"] = (len(r["receber"]["vencidos"]) + len(r["pagar"]["vencidos"]) + len(r["pagar"]["hoje"])
                    + r["notas_entrada"] + (1 if r["negativo_em"] else 0) + len(r["os_a_faturar"]))
    return r
