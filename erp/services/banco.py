"""Conciliação bancária pelo extrato OFX (C6, Itaú e os outros bancos exportam esse arquivo): cada crédito ou débito
do extrato é comparado com as contas a receber e a pagar em aberto; quando há um título só com o mesmo valor e data
próxima (ou o nome do cliente aparece no histórico), a baixa é feita sozinha. O resto fica para conciliar à mão."""
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from erp.models import ContaBancaria, ExtratoLinha, Lancamento, LancamentoHistorico, db
from erp.util import CENTAVO, ZERO, hoje

# baixa automática: vencimento até 60 dias antes (pago com atraso) ou 15 dias depois (adiantado) da data do banco
ATRASO_AUTO, ADIANTADO_AUTO = 60, 15


class ErroBanco(Exception):
    pass


def _limpo(t):
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().upper()


def _campo(bloco, nome):
    m = re.search(rf"<{nome}>\s*([^<\r\n]*)", bloco, re.IGNORECASE)
    return m.group(1).strip() if m else ""


def _data_ofx(texto):
    t = re.sub(r"\D", "", texto or "")[:8]
    try:
        return date(int(t[:4]), int(t[4:6]), int(t[6:8]))
    except (ValueError, IndexError):
        return None


def _valor_ofx(texto):
    t = (texto or "").strip().replace(" ", "")
    if "," in t and "." not in t:
        t = t.replace(",", ".")
    try:
        return Decimal(t).quantize(CENTAVO)
    except (InvalidOperation, ValueError):
        return None


def ler_ofx(conteudo):
    """OFX 1 (SGML) ou 2 (XML). Devolve {"banco", "conta", "saldo", "saldo_em", "linhas": [...]}."""
    if isinstance(conteudo, bytes):
        for cod in ("utf-8", "cp1252", "latin-1"):
            try:
                conteudo = conteudo.decode(cod)
                break
            except UnicodeDecodeError:
                continue
    if "<OFX" not in conteudo.upper():
        raise ErroBanco("O arquivo não parece um extrato OFX (exporte do internet banking em OFX/Money).")
    linhas = []
    for bloco in re.findall(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|</BANKTRANLIST>)", conteudo,
                            re.IGNORECASE | re.DOTALL):
        valor, quando = _valor_ofx(_campo(bloco, "TRNAMT")), _data_ofx(_campo(bloco, "DTPOSTED"))
        if valor is None or quando is None:
            continue
        fitid = _campo(bloco, "FITID") or f"{quando:%Y%m%d}-{valor}-{len(linhas)}"
        descricao = " ".join(x for x in (_campo(bloco, "NAME"), _campo(bloco, "MEMO")) if x)
        linhas.append({"fitid": fitid[:80], "data": quando, "valor": valor, "descricao": descricao[:300],
                       "documento": (_campo(bloco, "CHECKNUM") or _campo(bloco, "REFNUM"))[:60]})
    saldo_bloco = re.search(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|$)", conteudo, re.IGNORECASE | re.DOTALL)
    return {"banco": _campo(conteudo, "BANKID"), "conta": _campo(conteudo, "ACCTID"), "linhas": linhas,
            "saldo": _valor_ofx(_campo(saldo_bloco.group(1), "BALAMT")) if saldo_bloco else None,
            "saldo_em": _data_ofx(_campo(saldo_bloco.group(1), "DTASOF")) if saldo_bloco else None}


def importar(conta, conteudo, autor=""):
    """Extrato OFX: grava as linhas novas (repetidas são puladas) e concilia o que der. Devolve um resumo."""
    dados = ler_ofx(conteudo)
    return gravar_linhas(conta, dados["linhas"], dados["saldo"], dados["saldo_em"], autor)


def gravar_linhas(conta, linhas, saldo=None, saldo_em=None, autor=""):
    """Linhas do extrato (do OFX ou do banco conectado): [{"fitid", "data", "valor", "descricao", "documento"}]."""
    novas = []
    existentes = {fitid for (fitid,) in db.session.query(ExtratoLinha.fitid).filter_by(conta_id=conta.id)}
    for l in linhas:
        if l["fitid"] in existentes:
            continue
        existentes.add(l["fitid"])
        x = ExtratoLinha(conta_id=conta.id, **l)
        db.session.add(x)
        novas.append(x)
    if saldo is not None and (not conta.saldo_em or (saldo_em or hoje()) >= conta.saldo_em):
        conta.saldo, conta.saldo_em = saldo, saldo_em or hoje()
    db.session.flush()
    automaticas = conciliar_automatico(novas, autor)
    return {"lidas": len(linhas), "novas": len(novas), "automaticas": automaticas,
            "pendentes": len(novas) - automaticas}


def candidatos(x, limite=8):
    """Títulos em aberto que podem ser este movimento: mesmo tipo e valor; os de nome parecido primeiro."""
    tipo = "receber" if x.valor > 0 else "pagar"
    valor = abs(Decimal(x.valor))
    q = Lancamento.query.filter(Lancamento.tipo == tipo, Lancamento.pago_em.is_(None),
                                Lancamento.valor == valor,
                                Lancamento.vencimento >= x.data - timedelta(days=365),
                                Lancamento.vencimento <= x.data + timedelta(days=90))
    lista = [(l, _nota_nome(l, x), abs((l.vencimento - x.data).days)) for l in q.all()]
    lista.sort(key=lambda t: (-t[1], t[2]))
    return [l for l, _, _ in lista[:limite]], lista


def _nota_nome(l, x):
    """Quanto o histórico do banco lembra o título: nome do cliente/fornecedor, CNPJ/CPF ou nº do documento."""
    texto = _limpo(x.descricao)
    pessoa = l.cliente or l.fornecedor
    nota = 0
    if pessoa:
        partes = [p for p in _limpo(pessoa.nome).split() if len(p) > 2 and p not in ("LTDA", "S.A.", "EIRELI", "ME")]
        nota += sum(1 for p in partes if re.search(rf"\b{re.escape(p)}\b", texto))
        if pessoa.documento and pessoa.documento in re.sub(r"\D", "", x.descricao):
            nota += 5
    if l.documento and l.documento in texto:
        nota += 3
    return nota


def sugestoes(x, limite=8):
    """Para conciliar à mão: [{"ids": "1,2", "titulos": [...], "tipo": exato|aproximado|soma, "dif": R$}].
    Aproximado = até 10% de diferença (juros, multa ou desconto); soma = vários títulos de quem aparece no
    histórico que, juntos, dão o valor do banco (cliente pagou duas faturas numa transferência)."""
    from itertools import combinations
    tipo = "receber" if x.valor > 0 else "pagar"
    valor = abs(Decimal(x.valor))
    exatos, _ = candidatos(x, limite)
    saida = [{"ids": str(l.id), "titulos": [l], "tipo": "exato", "dif": ZERO} for l in exatos]
    abertos = Lancamento.query.filter(Lancamento.tipo == tipo, Lancamento.pago_em.is_(None),
                                      Lancamento.vencimento >= x.data - timedelta(days=730),
                                      Lancamento.vencimento <= x.data + timedelta(days=120)).all()
    perto = [l for l in abertos if Decimal(l.valor) != valor and abs(Decimal(l.valor) - valor) <= valor / 10]
    perto.sort(key=lambda l: (-_nota_nome(l, x), abs(Decimal(l.valor) - valor)))
    saida += [{"ids": str(l.id), "titulos": [l], "tipo": "aproximado", "dif": valor - Decimal(l.valor)}
              for l in perto[:4]]
    da_pessoa = sorted((l for l in abertos if _nota_nome(l, x) > 0 and Decimal(l.valor) < valor),
                       key=lambda l: l.vencimento)[:12]
    achadas = 0
    for n in (2, 3, 4):
        for combo in combinations(da_pessoa, n):
            if sum((Decimal(l.valor) for l in combo), ZERO) == valor:
                saida.append({"ids": ",".join(str(l.id) for l in combo), "titulos": list(combo), "tipo": "soma",
                              "dif": ZERO})
                achadas += 1
                if achadas >= 3:
                    return saida
    return saida


def conciliar_automatico(linhas, autor=""):
    n = 0
    usados = set()
    for x in linhas:
        if x.status != "pendente":
            continue
        _, notas = candidatos(x)
        dentro = [(l, nota, dias) for l, nota, dias in notas if l.id not in usados and
                  x.data - timedelta(days=ATRASO_AUTO) <= l.vencimento <= x.data + timedelta(days=ADIANTADO_AUTO)]
        escolhido = None
        if len(dentro) == 1:
            escolhido = dentro[0][0]
        elif len(dentro) > 1:
            melhores = [d for d in dentro if d[1] == dentro[0][1]]
            if dentro[0][1] > 0 and len(melhores) == 1:  # só um com o nome do cliente/fornecedor no histórico
                escolhido = dentro[0][0]
        if escolhido:
            baixar(x, escolhido, autor, automatica=True)
            usados.add(escolhido.id)
            n += 1
    return n


def _forma(descricao):
    t = _limpo(descricao)
    if "PIX" in t:
        return "pix"
    if "BOLETO" in t or "COBRANCA" in t or "LIQUIDACAO" in t:
        return "boleto"
    if "TED" in t or "DOC" in t or "TRANSF" in t:
        return "transferencia"
    return ""


def baixar(x, l, autor="", automatica=False):
    """Concilia a linha do extrato com o título: baixa na data do banco, pelo valor do banco."""
    if x.status != "pendente":
        raise ErroBanco("Esta linha do extrato já foi conciliada.")
    if l.pago_em:
        raise ErroBanco("Este título já está baixado.")
    if (x.valor > 0) != (l.tipo == "receber"):
        raise ErroBanco("Crédito só concilia com conta a receber; débito, com conta a pagar.")
    l.pago_em, l.valor_pago = x.data, abs(Decimal(x.valor))
    l.forma = _forma(x.descricao) or l.forma or "transferencia"
    x.status, x.lancamento_id, x.automatica = "conciliada", l.id, automatica
    db.session.add(LancamentoHistorico(lancamento_id=l.id, autor=(autor or "")[:120], acao="conciliado",
                                       resumo=f"{l.descricao} · venc. {l.vencimento:%d/%m/%Y}"[:300],
                                       depois=f"pago {x.data:%d/%m/%Y} R$ {abs(x.valor):.2f}",
                                       motivo=("baixa automática pelo extrato" if automatica else "conciliação manual")
                                       + f": {x.descricao}"[:200]))


def baixar_varios(x, titulos, autor=""):
    """Um movimento do banco que paga vários títulos: cada um é baixado pelo seu valor, e a soma precisa bater."""
    if len(titulos) == 1:
        return baixar(x, titulos[0], autor)
    if sum((Decimal(l.valor) for l in titulos), ZERO) != abs(Decimal(x.valor)):
        raise ErroBanco("A soma dos títulos escolhidos não é o valor do banco.")
    primeiro = titulos[0]
    baixar(x, primeiro, autor)
    primeiro.valor_pago = Decimal(primeiro.valor)
    for l in titulos[1:]:
        if l.pago_em or l.tipo != primeiro.tipo:
            raise ErroBanco("Um dos títulos já está baixado ou é de outro tipo.")
        l.pago_em, l.valor_pago, l.forma = x.data, Decimal(l.valor), primeiro.forma
        db.session.add(LancamentoHistorico(lancamento_id=l.id, autor=(autor or "")[:120], acao="conciliado",
                                           resumo=f"{l.descricao} · venc. {l.vencimento:%d/%m/%Y}"[:300],
                                           depois=f"pago {x.data:%d/%m/%Y} R$ {Decimal(l.valor):.2f}",
                                           motivo=f"pago junto com outros títulos: {x.descricao}"[:300]))
    x.outros_ids = ",".join(str(l.id) for l in titulos[1:])


def criar_lancamento(x, descricao, categoria, autor=""):
    """Movimento do extrato que não tem título (tarifa, juros, depósito avulso): cria a conta já paga."""
    if x.status != "pendente":
        raise ErroBanco("Esta linha do extrato já foi conciliada.")
    l = Lancamento(tipo="receber" if x.valor > 0 else "pagar", descricao=(descricao or x.descricao)[:160],
                   categoria=categoria[:40], valor=abs(Decimal(x.valor)), vencimento=x.data, pago_em=x.data,
                   valor_pago=abs(Decimal(x.valor)), forma=_forma(x.descricao), observacao="Criado pelo extrato")
    db.session.add(l)
    db.session.flush()
    x.status, x.lancamento_id = "conciliada", l.id
    return l


def desfazer(x, autor=""):
    """Desfaz a conciliação: o título volta a ficar em aberto."""
    if x.status == "conciliada" and x.lancamento:
        l = x.lancamento
        db.session.add(LancamentoHistorico(lancamento_id=l.id, autor=(autor or "")[:120], acao="conciliacao_desfeita",
                                           resumo=l.descricao[:300], antes=f"pago {l.pago_em:%d/%m/%Y}"))
        l.pago_em = l.valor_pago = None
        for lid in filter(None, (x.outros_ids or "").split(",")):
            outro = Lancamento.query.filter_by(id=int(lid)).first()
            if outro:
                outro.pago_em = outro.valor_pago = None
    x.status, x.lancamento_id, x.automatica, x.outros_ids = "pendente", None, False, ""


def saldo_total():
    contas = ContaBancaria.query.filter_by(ativa=True).all()
    com_saldo = [c for c in contas if c.saldo is not None]
    return (sum((Decimal(c.saldo) for c in com_saldo), ZERO) if com_saldo else None), contas
