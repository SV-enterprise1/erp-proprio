"""Custo-hora real da oficina: quanto custa de verdade cada hora trabalhada.

    custo-hora = (folha e encargos + despesas fixas + outros custos do mês) ÷ horas apontadas nas OS

Os valores vêm das contas a pagar do período (pela data de vencimento), separadas por categoria: a pessoa marca quais
categorias são folha/encargos e quais são despesas fixas da oficina. Compras de material ficam de fora (já entram na
OS pelo almoxarifado). Custos que não passam pelo contas a pagar (pró-labore, depreciação de máquinas) entram como
"outros", por mês. As horas são as apontadas nas OS no mesmo período.

Também mostra a ocupação (horas apontadas ÷ horas disponíveis da equipe): hora parada também custa, e o custo-hora
cai quando a oficina trabalha mais. O resultado pode virar o custo-hora da empresa (usado quando o colaborador não
tem valor próprio e nas linhas de mão de obra do orçamento sem valor) e, se quiser, o valor da hora de todos."""
import json
import re
from calendar import monthrange
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from erp.models import Colaborador, Empresa, Lancamento, OrdemServico, OSCusto, OSOrcamentoItem, agora_utc, db
from erp.util import CENTAVO, ZERO, dinheiro, hoje

SEM_CATEGORIA = "(sem categoria)"
FOLHA = re.compile(r"folha|sal[aá]rio|inss|fgts|encargo|f[eé]rias|13|d[eé]cimo|pr[oó].?labore|vale|benef|"
                   r"rescis|pessoal|m[aã]o de obra|holerite", re.I)
FIXAS = re.compile(r"aluguel|energia|luz|[aá]gua|internet|telefon|contab|contador|seguro|manuten|iptu|software|"
                   r"sistema|limpeza|g[aá]s|oxig[eê]nio|g[aá]s|ferrament|epi|uniforme|frete fixo|condom[ií]nio", re.I)
HORAS_MES_PADRAO = Decimal(176)  # 8 h × 22 dias


class ErroCustoHora(Exception):
    pass


def periodo(meses, ate=None):
    """Os últimos `meses` meses completos (até o fim do mês passado)."""
    d = ate or hoje()
    fim_ano, fim_mes = (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
    fim = date(fim_ano, fim_mes, monthrange(fim_ano, fim_mes)[1])
    ini_mes, ini_ano = fim_mes - meses + 1, fim_ano
    while ini_mes <= 0:
        ini_mes += 12
        ini_ano -= 1
    return date(ini_ano, ini_mes, 1), fim


def config(e):
    try:
        c = json.loads(e.custo_hora_config or "{}")
    except ValueError:
        c = {}
    c.setdefault("meses", 3)
    c.setdefault("folha", None)  # None = ainda não escolheu: sugere pelos nomes
    c.setdefault("fixas", None)
    c.setdefault("extras", [])
    c.setdefault("horas_pessoa", str(HORAS_MES_PADRAO))
    return c


def categorias(de, ate):
    """[(categoria, total, quantidade)] das contas a pagar do período, sem as compras de material."""
    linhas = (db.session.query(Lancamento.categoria, db.func.sum(Lancamento.valor), db.func.count(Lancamento.id))
              .filter(Lancamento.tipo == "pagar", Lancamento.compra_id.is_(None),
                      Lancamento.vencimento >= de, Lancamento.vencimento <= ate)
              .group_by(Lancamento.categoria).all())
    juntas = {}
    for cat, total, n in linhas:
        nome = (cat or "").strip() or SEM_CATEGORIA
        t, q = juntas.get(nome, (ZERO, 0))
        juntas[nome] = (t + Decimal(total or 0), q + n)
    return sorted(((c, t, n) for c, (t, n) in juntas.items()), key=lambda x: -x[1])


def sugestao(cats):
    folha = [c for c, _, _ in cats if FOLHA.search(c)]
    fixas = [c for c, _, _ in cats if c not in folha and FIXAS.search(c)]
    return folha, fixas


def horas(de, ate):
    linhas = (db.session.query(OSCusto.colaborador, db.func.sum(OSCusto.quantidade))
              .filter(OSCusto.grupo == "mao_de_obra", OSCusto.data >= de, OSCusto.data <= ate)
              .group_by(OSCusto.colaborador).all())
    por_pessoa = sorted(((c or "?", Decimal(h or 0)) for c, h in linhas), key=lambda x: -x[1])
    return sum((h for _, h in por_pessoa), ZERO), por_pessoa


def _media(valores):
    valores = [Decimal(v) for v in valores if v is not None and Decimal(v) > 0]
    return (sum(valores) / len(valores)).quantize(CENTAVO, ROUND_HALF_UP) if valores else None


def calcular(e):
    c = config(e)
    meses = int(c["meses"])
    de, ate = periodo(meses)
    cats = categorias(de, ate)
    folha_sel, fixas_sel = (c["folha"], c["fixas"]) if c["folha"] is not None else sugestao(cats)
    folha_sel, fixas_sel = set(folha_sel or []), set(fixas_sel or []) - set(folha_sel or [])
    folha = sum((t for cat, t, _ in cats if cat in folha_sel), ZERO)
    fixas = sum((t for cat, t, _ in cats if cat in fixas_sel), ZERO)
    extras = sum((Decimal(x["valor"]) for x in c["extras"]), ZERO) * meses
    total = folha + fixas + extras
    h, por_pessoa = horas(de, ate)
    pessoas = Colaborador.query.filter_by(ativo=True).count()
    horas_pessoa = Decimal(c["horas_pessoa"] or HORAS_MES_PADRAO)
    capacidade = horas_pessoa * pessoas * meses
    def por_hora(valor, base):
        return (valor / base).quantize(CENTAVO, ROUND_HALF_UP) if base else None
    abertas = [o.id for o in OrdemServico.query.filter_by(status="aberta").all()]
    orcado = _media(i.valor_unitario for i in OSOrcamentoItem.query.filter(
        OSOrcamentoItem.grupo == "mao_de_obra", OSOrcamentoItem.os_id.in_(abertas)).all()) if abertas else None
    return {
        "config": c, "meses": meses, "de": de, "ate": ate, "categorias": cats,
        "folha_sel": folha_sel, "fixas_sel": fixas_sel, "sugerido": c["folha"] is None,
        "folha": folha, "fixas": fixas, "extras": extras, "total": total,
        "horas": h, "por_pessoa": por_pessoa, "pessoas": pessoas, "capacidade": capacidade,
        "ocupacao": int(h * 100 / capacidade) if capacidade else None,
        "custo_hora": por_hora(total, h), "so_folha": por_hora(folha, h), "rateio": por_hora(fixas + extras, h),
        "custo_cheio": por_hora(total, capacidade),  # se a equipe toda trabalhasse em OS o tempo todo
        "comparar": {"colaboradores": _media(x.valor_hora for x in Colaborador.query.filter_by(ativo=True)),
                     "apontado": _media(x.valor_unitario for x in OSCusto.query.filter(
                         OSCusto.grupo == "mao_de_obra", OSCusto.data >= de, OSCusto.data <= ate)),
                     "orcado": orcado, "empresa": e.custo_hora},
    }


def salvar_config(e, f):
    try:
        meses = int(f.get("meses") or 3)
        if meses not in (1, 2, 3, 6, 12):
            raise ValueError
        horas_pessoa = dinheiro(f.get("horas_pessoa") or str(HORAS_MES_PADRAO), Decimal("0.1"))
        if not 0 < horas_pessoa <= 400:
            raise ValueError
        extras = []
        for n in range(int(f.get("n_extras") or 0)):
            nome = " ".join((f.get(f"extra_nome_{n}") or "").split())[:60]
            valor = (f.get(f"extra_valor_{n}") or "").strip()
            if nome and valor:
                v = dinheiro(valor, CENTAVO)
                if v < 0:
                    raise ValueError
                extras.append({"nome": nome, "valor": str(v)})
    except (ValueError, ArithmeticError):
        raise ErroCustoHora("Confira os meses, as horas por pessoa (até 400 por mês) e os valores dos outros custos.")
    folha = f.getlist("folha")
    fixas = [c for c in f.getlist("fixas") if c not in folha]
    e.custo_hora_config = json.dumps({"meses": meses, "folha": folha, "fixas": fixas, "extras": extras,
                                      "horas_pessoa": str(horas_pessoa)}, ensure_ascii=False)


def aplicar(e, valor, colaboradores=False):
    """Grava o custo-hora da empresa (e, se pedido, como valor da hora de todos os colaboradores ativos)."""
    if valor is None or valor <= 0:
        raise ErroCustoHora("Sem custo-hora calculado: faltam horas apontadas ou custos no período.")
    e.custo_hora, e.custo_hora_em = Decimal(valor).quantize(CENTAVO), agora_utc()
    n = 0
    if colaboradores:
        for c in Colaborador.query.filter_by(ativo=True).all():
            c.valor_hora = e.custo_hora
            n += 1
    return n


def da_empresa(empresa_id):
    e = db.session.get(Empresa, empresa_id)
    return Decimal(e.custo_hora) if e and e.custo_hora else None
