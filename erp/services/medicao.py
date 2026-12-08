"""Medição de obra: boletim por período com o % acumulado executado (pelo andamento das peças, ou digitado), o valor
do período sobre o valor fechado da OS e a retenção contratual (se houver). Faturada, vira conta a receber pelo
faturamento da OS: o total medido + o faturado por fora nunca passa do valor da OS."""
import io
import json
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from erp.models import Lancamento, Medicao, db
from erp.util import CENTAVO, brl, hoje

CEM = Decimal(100)


class ErroMedicao(Exception):
    pass


def _pct(v, nome):
    try:
        n = Decimal(str(v or "").strip().replace(",", ".")).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ErroMedicao(f"{nome}: número inválido.")
    return n


def lista(o):
    return Medicao.query.filter_by(os_id=o.id).order_by(Medicao.numero).all()


def _validas(o):
    return [m for m in lista(o) if m.status != "cancelada"]


def proxima(o):
    """Sugestão do próximo boletim."""
    from erp.services import producao
    ant = _validas(o)
    ultima = ant[-1] if ant else None
    s = producao.situacao(o)
    return {"numero": (max((m.numero for m in lista(o)), default=0) + 1),
            "inicio": min(ultima.fim + timedelta(days=1), hoje()) if ultima else (o.aberta_em - timedelta(hours=3)).date(),
            "fim": hoje(), "pct_anterior": Decimal(ultima.pct_acumulado) if ultima else Decimal(0),
            "pct_pecas": Decimal(s["pct"]) if s["total"] else None, "etapas": s["etapas"],
            "rascunho": next((m for m in ant if m.status == "rascunho"), None),
            "contrato": Decimal(o.valor_venda) if o.valor_venda is not None else None,
            "medido": sum((Decimal(m.valor_bruto) for m in ant), Decimal(0))}


def criar(o, f, autor=""):
    from erp.services import faturamento
    if o.status == "cancelada":
        raise ErroMedicao("OS cancelada.")
    if o.valor_venda is None or Decimal(o.valor_venda) <= 0:
        raise ErroMedicao("Defina o valor fechado da OS (no orçamento) antes de medir.")
    p = proxima(o)
    if p["rascunho"]:
        raise ErroMedicao(f"O BM {p['rascunho'].numero} ainda está em rascunho: fature ou cancele antes de abrir outro.")
    base = "pecas" if f.get("base") == "pecas" and p["pct_pecas"] is not None else "manual"
    acumulado = p["pct_pecas"] if base == "pecas" else _pct(f.get("pct_acumulado"), "% acumulado")
    if acumulado > CEM:
        raise ErroMedicao("O acumulado não passa de 100%.")
    if acumulado <= p["pct_anterior"]:
        raise ErroMedicao(f"O acumulado ({acumulado}%) precisa passar do medido até agora ({p['pct_anterior']}%).")
    retencao = _pct(f.get("retencao") or "0", "Retenção")
    if retencao < 0 or retencao > 30:
        raise ErroMedicao("Retenção entre 0 e 30%.")
    from erp.util import data
    try:
        inicio, fim = data(f.get("inicio")) or p["inicio"], data(f.get("fim")) or hoje()
    except ValueError:
        raise ErroMedicao("Datas inválidas.")
    if fim < inicio or fim > hoje():
        raise ErroMedicao("Confira o período (o fim não pode estar no futuro nem antes do início).")
    contrato = Decimal(o.valor_venda)
    bruto = (contrato * (acumulado - p["pct_anterior"]) / CEM).quantize(CENTAVO)
    valor = (bruto * (1 - retencao / CEM)).quantize(CENTAVO)
    ja = faturamento.resumo(o)["faturado"]
    if ja + valor > contrato:
        raise ErroMedicao(f"Passa do valor da OS: já faturado {brl(ja)} de {brl(contrato)}.")
    m = Medicao(os_id=o.id, numero=p["numero"], inicio=inicio, fim=fim, base=base, pct_anterior=p["pct_anterior"],
                pct_acumulado=acumulado, valor_contrato=contrato, valor_bruto=bruto, retencao_pct=retencao,
                valor=valor, etapas=json.dumps(p["etapas"]) if base == "pecas" else "",
                obs=" ".join((f.get("obs") or "").split())[:500], autor=(autor or "")[:120])
    db.session.add(m)
    from erp.services import almox
    almox.registrar(o, "faturamento", f"Medição BM {m.numero}: {acumulado}% acumulado, {brl(valor)} a faturar", autor)
    return m


def faturar(m, f, autor=""):
    from erp.services import faturamento
    if m.status != "rascunho":
        raise ErroMedicao("Este boletim já foi faturado ou cancelado.")
    try:
        criadas = faturamento.faturar(m.os, {"valor": f"{m.valor:.2f}".replace(".", ","),
                                             "prazos": f.get("prazos") or "30", "data": f.get("data") or "",
                                             "forma": f.get("forma"), "documento": f.get("documento"),
                                             "descricao": f"Medição BM {m.numero} · OS {m.os.numero} · {m.os.descricao}"},
                                     autor)
    except faturamento.ErroFaturamento as e:
        raise ErroMedicao(str(e))
    db.session.flush()
    m.status, m.lancamentos = "faturada", ",".join(str(l.id) for l in criadas)
    return criadas


def cancelar(m, autor=""):
    from erp.services import almox, faturamento
    if m.status == "cancelada":
        raise ErroMedicao("Já cancelado.")
    ultima = _validas(m.os)[-1]
    if ultima.id != m.id:
        raise ErroMedicao(f"Cancele antes o BM {ultima.numero} (o último).")
    if m.status == "faturada":
        contas = [db.session.get(Lancamento, int(i)) for i in m.lancamentos.split(",") if i]
        if any(l and l.pago_em for l in contas):
            raise ErroMedicao("Parte já foi recebida: estorne a baixa no financeiro antes.")
        for l in contas:
            if l:
                faturamento.cancelar(m.os, l, autor)
    m.status = "cancelada"
    almox.registrar(m.os, "faturamento", f"Medição BM {m.numero} cancelada", autor)


def pdf(m):
    from fpdf import FPDF
    from erp.models import Empresa
    from erp.services.producao import ETAPAS
    t = lambda s: str(s or "").encode("latin-1", "replace").decode("latin-1")
    o, e = m.os, db.session.get(Empresa, m.empresa_id)
    p = FPDF(format="A4")
    p.add_page()
    p.set_font("Helvetica", "B", 13)
    p.cell(0, 7, t(e.nome), new_x="LMARGIN", new_y="NEXT")
    p.set_font("Helvetica", "B", 16)
    p.cell(0, 10, t(f"BOLETIM DE MEDIÇÃO Nº {m.numero}"), new_x="LMARGIN", new_y="NEXT")
    if m.status == "cancelada":
        p.set_text_color(200, 20, 20)
        p.cell(0, 7, "CANCELADO", new_x="LMARGIN", new_y="NEXT")
        p.set_text_color(0, 0, 0)
    p.set_font("Helvetica", "", 10)
    for rot, v in (("OS", f"{o.numero} - {o.descricao}"), ("Cliente", o.cliente.nome if o.cliente else ""),
                   ("Local da obra", o.local_obra or ""), ("Período", f"{m.inicio:%d/%m/%Y} a {m.fim:%d/%m/%Y}"),
                   ("Valor do contrato", brl(m.valor_contrato)),
                   ("Base", "andamento das peças na oficina" if m.base == "pecas" else "avaliação no período")):
        if v:
            p.set_font("Helvetica", "B", 10)
            p.cell(40, 6, t(rot))
            p.set_font("Helvetica", "", 10)
            p.multi_cell(0, 6, t(v), new_x="LMARGIN", new_y="NEXT")
    p.ln(3)
    if m.etapas:
        etapas = json.loads(m.etapas)
        if etapas:
            p.set_font("Helvetica", "B", 10)
            p.cell(0, 6, "Andamento por etapa", new_x="LMARGIN", new_y="NEXT")
            p.set_font("Helvetica", "", 9)
            p.multi_cell(0, 5, t(" · ".join(f"{ETAPAS.get(k, k)} {v}%" for k, v in etapas.items())),
                         new_x="LMARGIN", new_y="NEXT")
            p.ln(2)
    with p.table(col_widths=(90, 45, 45), text_align=("LEFT", "RIGHT", "RIGHT"), line_height=6) as tab:
        p.set_font("Helvetica", "", 10)
        cab = tab.row()
        for c in ("", "%", "Valor"):
            cab.cell(c)
        contrato = Decimal(m.valor_contrato)
        for rot, pct in (("Acumulado anterior", m.pct_anterior), ("Este período", m.pct_acumulado - m.pct_anterior),
                         ("Acumulado até este boletim", m.pct_acumulado)):
            l = tab.row()
            l.cell(t(rot))
            l.cell(f"{Decimal(pct):.2f}".replace(".", ","))
            l.cell(t(brl((contrato * Decimal(pct) / CEM).quantize(CENTAVO))))
    p.ln(3)
    p.set_font("Helvetica", "", 10)
    if m.retencao_pct:
        p.cell(0, 6, t(f"Retenção contratual {Decimal(m.retencao_pct):.2f}%: - {brl(m.valor_bruto - m.valor)}".replace(".", ",", 1)),
               new_x="LMARGIN", new_y="NEXT")
    p.set_font("Helvetica", "B", 12)
    p.cell(0, 8, t(f"Valor a faturar neste boletim: {brl(m.valor)}"), new_x="LMARGIN", new_y="NEXT")
    if m.obs:
        p.set_font("Helvetica", "", 9)
        p.multi_cell(0, 5, t(m.obs), new_x="LMARGIN", new_y="NEXT")
    p.ln(16)
    p.set_font("Helvetica", "", 10)
    y = p.get_y()
    for i, rot in enumerate((f"{e.nome}", "Cliente (aprovação da medição)")):
        x = p.l_margin + i * 95
        p.line(x, y, x + 85, y)
        p.set_xy(x, y + 1)
        p.cell(85, 5, t(rot[:50]))
    return bytes(p.output())
