"""Orçado × realizado da OS.

Orçado: linhas (material, mão de obra, terceiros, outros) com quantidade e valor unitário, mais as taxas da OS, todas
editáveis (nome, % e base: sobre o custo ou sobre o valor de venda). Nenhum valor ou taxa é fixo no sistema.

Realizado: o material vem do almoxarifado (retiradas menos devoluções, pelo custo da saída); horas, terceiros e
outros custos são lançados na OS. As mesmas taxas são aplicadas ao realizado: as sobre o custo, ao custo realizado;
as sobre a venda, ao valor de venda.

Preço sugerido = custo com as taxas sobre o custo ÷ (1 − (taxas sobre a venda + margem desejada) / 100).
Resultado = valor de venda − custo − taxas. No realizado, a receita é o valor faturado da OS, quando houver."""
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from erp.models import OrdemServico, OSCusto, OSOrcamentoItem, OSTaxa, db
from erp.services import almox
from erp.util import CEM, CENTAVO, MILESIMO, QUATRO, ZERO, brl, dinheiro, hoje

GRUPOS = {"material": "Material", "mao_de_obra": "Mão de obra", "terceiros": "Serviços de terceiros",
          "outros": "Outros custos"}
BASES = {"custo": "sobre o custo", "venda": "sobre a venda"}


class ErroOrcamento(Exception):
    pass


def _q(v):
    return Decimal(v).quantize(CENTAVO, ROUND_HALF_UP)


def _num(texto, casas, nome, padrao=None):
    """Número digitado no orçamento: "3.800" é três mil e oitocentos (util.dinheiro)."""
    try:
        return dinheiro(texto, casas, padrao)
    except (ValueError, ArithmeticError):
        raise ErroOrcamento(f"{nome}: \"{texto}\" não é um número (use 12,50).")


def _texto(v, limite):
    return " ".join((v or "").split())[:limite]


# ---------- gravação ----------
def _qtd_novas(f, campo):
    """Quantas linhas novas vieram do formulário (o botão '+' acrescenta); com teto."""
    try:
        return max(0, min(int(f.get(campo) or 0), 100))
    except (TypeError, ValueError):
        return 0


def salvar_orcamento(o, f):
    """Lê o formulário do orçamento: linhas, taxas, margem e valor de venda. Linha com descrição vazia é apagada.

    Campos: item_<id>_grupo/descricao/unidade/qtd/valor (existentes) e novo_<n>_... (novas); taxa_<id>_nome/pct/base
    e taxa_nova_<n>_...; margem_desejada; valor_venda."""
    erros = []
    for i in list(o.orcamento):
        _ler_item(o, i, f, f"item_{i.id}_", erros)
    for n in range(_qtd_novas(f, "novos")):
        _ler_item(o, None, f, f"novo_{n}_", erros)
    for t in list(o.taxas):
        _ler_taxa(o, t, f, f"taxa_{t.id}_", erros)
    for n in range(_qtd_novas(f, "taxas_novas")):
        _ler_taxa(o, None, f, f"taxa_nova_{n}_", erros)
    try:
        margem = _num(f.get("margem_desejada"), CENTAVO, "Margem desejada") if (f.get("margem_desejada") or "").strip() else None
        venda = _num(f.get("valor_venda"), CENTAVO, "Valor de venda") if (f.get("valor_venda") or "").strip() else None
        if margem is not None and not 0 <= margem < 100:
            raise ErroOrcamento("A margem desejada fica entre 0 e 99,99%.")
        if venda is not None and venda < 0:
            raise ErroOrcamento("O valor de venda não pode ser negativo.")
        o.margem_desejada, o.valor_venda = margem, venda
    except ErroOrcamento as e:
        erros.append(str(e))
    if erros:
        raise ErroOrcamento(" ".join(erros))


def rotulo_produto(p):
    """Como o produto aparece no campo do orçamento (e é lido de volta por achar_produto)."""
    return f"#{p.id} · {p.nome_tecnico}" + (f" ({p.codigo})" if p.codigo else "")


def achar_produto(texto):
    """'#12 · ...' (da lista), código ou nome exato. Devolve o Produto ou None."""
    from erp.models import Produto
    t = (texto or "").strip()
    if not t:
        return None
    m = re.match(r"#(\d+)\b", t)
    if m:
        return Produto.query.filter_by(id=int(m.group(1))).first()
    return (Produto.query.filter(Produto.codigo == t).first()
            or Produto.query.filter(db.or_(db.func.lower(Produto.nome) == t.lower(),
                                           db.func.lower(Produto.descricao_tecnica) == t.lower())).first())


def _ler_item(o, item, f, prefixo, erros):
    texto_produto = (f.get(prefixo + "produto") or "").strip()
    produto = achar_produto(texto_produto)
    if texto_produto and produto is None:
        erros.append(f"Produto \"{texto_produto[:60]}\" não encontrado no cadastro.")
        return
    descricao = _texto(f.get(prefixo + "descricao"), 200) or (produto.nome_tecnico[:200] if produto else "")
    if not descricao:
        if item is not None:
            db.session.delete(item)
        return
    grupo = f.get(prefixo + "grupo")
    if grupo not in GRUPOS:
        erros.append(f"{descricao}: escolha o grupo.")
        return
    if produto is not None and grupo != "material":
        erros.append(f"{descricao}: só linha de material tem produto do cadastro.")
        return
    try:
        qtd = _num(f.get(prefixo + "qtd"), MILESIMO, f"{descricao}, quantidade", Decimal(1))
        valor_texto = (f.get(prefixo + "valor") or "").strip()
        if not valor_texto and produto is not None:
            from erp.services import estoque
            valor = (estoque.custo_atual(produto) or ZERO).quantize(QUATRO)
        elif not valor_texto and grupo == "mao_de_obra":
            from erp.services.custo_hora import da_empresa
            valor = (da_empresa(o.empresa_id) or ZERO).quantize(QUATRO)  # vazio: o custo-hora da oficina
        else:
            valor = _num(valor_texto, QUATRO, f"{descricao}, valor unitário", ZERO)
    except ErroOrcamento as e:
        erros.append(str(e))
        return
    if qtd < 0 or valor < 0:
        erros.append(f"{descricao}: quantidade e valor não podem ser negativos.")
        return
    if item is None:
        item = OSOrcamentoItem(os_id=o.id)
        o.orcamento.append(item)
    item.grupo, item.descricao, item.quantidade, item.valor_unitario = grupo, descricao, qtd, valor
    item.produto = produto
    item.unidade = _texto(f.get(prefixo + "unidade"), 6).upper() or (produto.unidade if produto else "")


def _ler_taxa(o, taxa, f, prefixo, erros):
    nome = _texto(f.get(prefixo + "nome"), 80)
    if not nome:
        if taxa is not None:
            db.session.delete(taxa)
        return
    try:
        pct = _num(f.get(prefixo + "pct"), MILESIMO, f"Taxa {nome}", ZERO)
    except ErroOrcamento as e:
        erros.append(str(e))
        return
    if not 0 <= pct < 100:
        erros.append(f"Taxa {nome}: o percentual fica entre 0 e 99,999%.")
        return
    base = f.get(prefixo + "base")
    if base not in BASES:
        erros.append(f"Taxa {nome}: escolha se é sobre o custo ou sobre a venda.")
        return
    if taxa is None:
        taxa = OSTaxa(os_id=o.id)
        o.taxas.append(taxa)
    taxa.nome, taxa.percentual, taxa.base = nome, pct, base


def copiar_taxas(o, origem):
    """Copia as taxas (e a margem desejada) de outra OS; depois tudo continua editável nesta."""
    if o.taxas:
        raise ErroOrcamento("Esta OS já tem taxas: apague-as antes de copiar.")
    for t in origem.taxas:
        o.taxas.append(OSTaxa(os_id=o.id, nome=t.nome, percentual=t.percentual, base=t.base))
    if o.margem_desejada is None:
        o.margem_desejada = origem.margem_desejada


def ultima_com_taxas(o):
    """A OS mais recente (outra que não esta) que tem taxas, para oferecer a cópia."""
    return (OrdemServico.query.filter(OrdemServico.id != o.id, OrdemServico.taxas.any())
            .order_by(OrdemServico.id.desc()).first())


def lancar_custo(o, f, autor=""):
    """Custo realizado: horas trabalhadas, serviço de terceiro ou outro custo."""
    if o.status == "cancelada":
        raise ErroOrcamento("OS cancelada não recebe custos.")
    grupo = f.get("grupo")
    if grupo not in GRUPOS:
        raise ErroOrcamento("Escolha o grupo do custo.")
    descricao = _texto(f.get("descricao"), 200)
    if not descricao:
        raise ErroOrcamento("Descreva o custo (ex.: soldagem da base, pintura, frete).")
    qtd = _num(f.get("qtd"), MILESIMO, "Quantidade/horas", Decimal(1))
    valor = _num(f.get("valor"), QUATRO, "Valor unitário")
    if qtd <= 0 or valor < 0:
        raise ErroOrcamento("Quantidade/horas maior que zero e valor não negativo.")
    try:
        quando = date.fromisoformat(f.get("data")) if f.get("data") else hoje()
    except ValueError:
        raise ErroOrcamento("Data inválida.")
    c = OSCusto(os_id=o.id, grupo=grupo, data=quando, descricao=descricao, quantidade=qtd, valor_unitario=valor,
                colaborador=_texto(f.get("colaborador"), 120), autor=(autor or "")[:120])
    o.custos.append(c)
    almox.registrar(o, "custo", f"Custo lançado · {GRUPOS[grupo]}: {descricao} ({brl(_q(qtd * valor))})", autor)
    return c


# ---------- cálculo ----------
def precarregar(oss):
    """Carrega de uma vez (poucas consultas) o que `calcular` precisa de muitas OS: orçamento, taxas, custos,
    faturas e o custo do material retirado do estoque. Devolve a mesma lista, pronta para calcular em sequência."""
    from sqlalchemy.orm import selectinload

    from erp.models import MovimentoEstoque
    oss = list(oss)
    ids = [o.id for o in oss if o.id]
    if not ids:
        return oss
    for i in range(0, len(ids), 1000):
        parte = ids[i:i + 1000]
        (OrdemServico.query.filter(OrdemServico.id.in_(parte))
         .options(selectinload(OrdemServico.orcamento), selectinload(OrdemServico.taxas),
                  selectinload(OrdemServico.custos), selectinload(OrdemServico.faturas),
                  selectinload(OrdemServico.cliente)).all())
        custo = db.func.sum(-MovimentoEstoque.quantidade * db.func.coalesce(MovimentoEstoque.custo_unitario, 0))
        material = {}
        for os_id, _pid, total in db.session.execute(
                db.select(MovimentoEstoque.os_id, MovimentoEstoque.produto_id, custo)
                .where(MovimentoEstoque.os_id.in_(parte), MovimentoEstoque.tipo.in_(("retirada", "devolucao_os")))
                .group_by(MovimentoEstoque.os_id, MovimentoEstoque.produto_id)):
            material[os_id] = material.get(os_id, ZERO) + Decimal(total or 0).quantize(CENTAVO)  # igual ao resumo_os
        for o in oss:
            if o.id in parte:
                o.__dict__["_pre_material"] = material.get(o.id, ZERO)
    return oss


def _taxas(o, custo, venda):
    linhas = []
    for t in o.taxas:
        pct = Decimal(t.percentual)
        base = custo if t.base == "custo" else venda
        linhas.append({"t": t, "valor": _q(base * pct / CEM)})
    return linhas


def calcular(o):
    """Orçado, realizado e diferenças por grupo, taxas, valor de venda e resultado."""
    orcado = {g: ZERO for g in GRUPOS}
    for i in o.orcamento:
        orcado[i.grupo] += Decimal(i.quantidade) * Decimal(i.valor_unitario)
    realizado = {g: ZERO for g in GRUPOS}
    for c in o.custos:
        realizado[c.grupo] += Decimal(c.quantidade) * Decimal(c.valor_unitario)
    material_estoque = o.__dict__.pop("_pre_material", None)
    if material_estoque is None:
        material_estoque = almox.resumo_os(o)["custo_consumo"]
    realizado["material"] += material_estoque
    orcado = {g: _q(v) for g, v in orcado.items()}
    realizado = {g: _q(v) for g, v in realizado.items()}
    horas = {"orcado": sum((Decimal(i.quantidade) for i in o.orcamento if i.grupo == "mao_de_obra"), ZERO),
             "realizado": sum((Decimal(c.quantidade) for c in o.custos if c.grupo == "mao_de_obra"), ZERO)}

    custo_orc, custo_real = sum(orcado.values(), ZERO), sum(realizado.values(), ZERO)
    pct_custo = sum((Decimal(t.percentual) for t in o.taxas if t.base == "custo"), ZERO)
    pct_venda = sum((Decimal(t.percentual) for t in o.taxas if t.base == "venda"), ZERO)
    margem = Decimal(o.margem_desejada) if o.margem_desejada is not None else ZERO
    divisor = 1 - (pct_venda + margem) / CEM
    custo_com_taxas = custo_orc * (1 + pct_custo / CEM)
    sugerido = _q(custo_com_taxas / divisor) if divisor > 0 and custo_orc else None
    venda = Decimal(o.valor_venda) if o.valor_venda is not None else (sugerido or ZERO)

    faturado = sum((Decimal(l.valor) for l in o.faturas), ZERO)
    venda_real = faturado if faturado else venda  # receita realizada: o faturado, quando houver

    def lado(custo, receita):
        taxas = _taxas(o, custo, receita)
        total_taxas = sum((x["valor"] for x in taxas), ZERO)
        resultado = receita - custo - total_taxas
        return {"custo": custo, "taxas": taxas, "total_taxas": total_taxas, "resultado": resultado,
                "receita": receita, "margem": (resultado * CEM / receita).quantize(CENTAVO) if receita else None}

    grupos = []
    for g, nome in GRUPOS.items():
        dif = realizado[g] - orcado[g]
        grupos.append({"grupo": g, "nome": nome, "orcado": orcado[g], "realizado": realizado[g], "diferenca": dif,
                       "pct": (realizado[g] * CEM / orcado[g]).quantize(CENTAVO) if orcado[g] else None})
    return {"grupos": grupos, "orcado": lado(custo_orc, venda), "realizado": lado(custo_real, venda_real),
            "venda": venda, "faturado": faturado,
            "venda_definida": o.valor_venda is not None, "sugerido": sugerido, "divisor_invalido": divisor <= 0,
            "material_estoque": material_estoque, "horas": horas, "pct_custo": pct_custo, "pct_venda": pct_venda,
            "consumido_pct": (custo_real * CEM / custo_orc).quantize(CENTAVO) if custo_orc else None}
