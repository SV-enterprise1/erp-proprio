"""Segurança do trabalho: entrega de EPI com assinatura (ficha de EPI da NR-6), trocas previstas e treinamentos com
validade (NR-12, NR-35, NR-10...), com aviso no celular do que vence."""
import io
from datetime import date, timedelta

from erp.models import Colaborador, EpiEntrega, Treinamento, db
from erp.util import hoje

ANTECEDENCIA = 30  # avisa treinamento que vence nos próximos 30 dias
TREINAMENTOS = {"NR-35 Trabalho em altura": 24, "NR-12 Máquinas e equipamentos": 12, "NR-10 Eletricidade": 24,
                "NR-06 Uso de EPI": 12, "NR-18 Construção civil": 24, "NR-33 Espaço confinado": 12,
                "NR-11 Ponte rolante / empilhadeira": 12, "Integração de segurança": None}
EPIS = {"Luva de vaqueta": 30, "Óculos de proteção": 90, "Protetor auricular": 30, "Botina de segurança": 180,
        "Capacete": 365, "Máscara de solda": 365, "Avental de raspa": 180, "Perneira de raspa": 180,
        "Cinto paraquedista": 365, "Respirador PFF2": 7, "Uniforme": 180}
MOTIVOS = {"entrega": "Entrega", "troca": "Troca por desgaste", "perda": "Perda", "dano": "Dano"}


class ErroSST(Exception):
    pass


def _int(v, nome, minimo=0):
    if v in (None, ""):
        return None
    try:
        n = int(str(v).strip())
    except ValueError:
        raise ErroSST(f"{nome}: use um número inteiro.")
    if n < minimo:
        raise ErroSST(f"{nome}: número inválido.")
    return n


def vence_em(t):
    if not t.validade_meses:
        return None
    m = t.realizado_em.month - 1 + t.validade_meses
    ano, mes = t.realizado_em.year + m // 12, m % 12 + 1
    dia = min(t.realizado_em.day, [31, 29 if ano % 4 == 0 and (ano % 100 or ano % 400 == 0) else 28, 31, 30, 31, 30,
                                   31, 31, 30, 31, 30, 31][mes - 1])
    return date(ano, mes, dia)


def troca_em(x):
    return x.entregue_em + timedelta(days=x.troca_dias) if x.troca_dias else None


def entregar_epi(c, item, ca, quantidade, entregue_em, troca_dias, motivo, assinatura, entregue_por):
    from erp.services.portal import ErroPortal, _png
    item = " ".join((item or "").split())[:120]
    if not item:
        raise ErroSST("Informe o EPI entregue.")
    try:
        png = _png(assinatura)
    except ErroPortal as e:
        raise ErroSST(str(e).replace("confirmar", "registrar a entrega"))
    x = EpiEntrega(colaborador_id=c.id, item=item, ca=" ".join((ca or "").split())[:20],
                   quantidade=_int(quantidade, "Quantidade", 1) or 1, entregue_em=entregue_em or hoje(),
                   troca_dias=_int(troca_dias, "Troca a cada (dias)", 1),
                   motivo=motivo if motivo in MOTIVOS else "entrega", entregue_por=(entregue_por or "")[:120],
                   assinatura=png)
    db.session.add(x)
    db.session.flush()
    return x


def registrar_treinamento(c, nome, realizado_em, validade_meses, carga_horaria, instituicao, arquivo=None):
    nome = " ".join((nome or "").split())[:120]
    if not nome or not realizado_em:
        raise ErroSST("Informe o treinamento e a data em que foi feito.")
    t = Treinamento(colaborador_id=c.id, nome=nome, realizado_em=realizado_em,
                    validade_meses=_int(validade_meses, "Validade (meses)", 1),
                    carga_horaria=_int(carga_horaria, "Carga horária", 1),
                    instituicao=" ".join((instituicao or "").split())[:120])
    if arquivo and arquivo[1]:
        from erp.services.anexos import TIPOS
        nome_arq = arquivo[0].rsplit("/", 1)[-1][:160]
        ext = ("." + nome_arq.rsplit(".", 1)[-1].lower()) if "." in nome_arq else ""
        if ext not in (".pdf", ".jpg", ".jpeg", ".png"):
            raise ErroSST("Certificado: envie PDF ou foto (JPG, PNG).")
        if len(arquivo[1]) > 8 * 1024 * 1024:
            raise ErroSST("Certificado passa de 8 MB.")
        t.arquivo_nome, t.arquivo_mime, t.arquivo = nome_arq, TIPOS[ext], arquivo[1]
    db.session.add(t)
    db.session.flush()
    return t


def situacao_colaborador(c, d=None):
    """Treinamentos (o mais recente de cada nome) e EPIs em uso, com situação."""
    d = d or hoje()
    trein = {}
    for t in Treinamento.query.filter_by(colaborador_id=c.id).order_by(Treinamento.realizado_em).all():
        trein[t.nome.lower()] = t
    treinos = []
    for t in sorted(trein.values(), key=lambda t: t.nome):
        v = vence_em(t)
        sit = "ok" if v is None or v > d + timedelta(days=ANTECEDENCIA) else ("vencendo" if v >= d else "vencido")
        treinos.append({"t": t, "vence": v, "situacao": sit})
    ultimos = {}
    for x in (EpiEntrega.query.filter_by(colaborador_id=c.id).filter(EpiEntrega.devolvido_em.is_(None))
              .order_by(EpiEntrega.entregue_em, EpiEntrega.id).all()):
        ultimos[x.item.lower()] = x
    epis = []
    for x in sorted(ultimos.values(), key=lambda x: x.item):
        t = troca_em(x)
        sit = "ok" if t is None or t > d + timedelta(days=7) else ("trocar" if t >= d else "atrasada")
        epis.append({"x": x, "troca": t, "situacao": sit})
    return {"treinamentos": treinos, "epis": epis,
            "pendencias": sum(1 for t in treinos if t["situacao"] != "ok") + sum(1 for e in epis if e["situacao"] != "ok")}


def painel(d=None):
    d = d or hoje()
    linhas = []
    for c in Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all():
        s = situacao_colaborador(c, d)
        linhas.append({"c": c, **s})
    alertas = [{"c": l["c"], "texto": f"{t['t'].nome}: " + ("vencido" if t["situacao"] == "vencido" else "vence")
                + f" em {t['vence']:%d/%m/%Y}", "grave": t["situacao"] == "vencido"}
               for l in linhas for t in l["treinamentos"] if t["situacao"] != "ok"]
    alertas += [{"c": l["c"], "texto": f"{e['x'].item}: troca " + ("atrasada desde" if e["situacao"] == "atrasada"
                                                                    else "prevista para") + f" {e['troca']:%d/%m/%Y}",
                 "grave": e["situacao"] == "atrasada"}
                for l in linhas for e in l["epis"] if e["situacao"] != "ok"]
    alertas.sort(key=lambda a: (not a["grave"], a["c"].nome))
    return {"linhas": linhas, "alertas": alertas}


def texto_aviso(d=None):
    """Texto do aviso diário (vazio se nada vence)."""
    a = painel(d)["alertas"]
    graves = [x for x in a if x["grave"]]
    if not a:
        return "", ""
    titulo = f"Segurança: {len(graves)} vencido(s)" if graves else f"Segurança: {len(a)} vencendo"
    return titulo, "; ".join(f"{x['c'].nome} - {x['texto']}" for x in a[:6]) + ("…" if len(a) > 6 else "")


def ficha_pdf(c):
    """Ficha de controle de EPI (NR-6) com as assinaturas, e os treinamentos."""
    from fpdf import FPDF

    from erp.models import Empresa
    from erp.services.proposta import _empresa, _txt
    from erp.tenant import empresa_atual_id
    e = db.session.get(Empresa, empresa_atual_id())
    nome_empresa, linhas_empresa = _empresa(e)
    pdf = FPDF(format="A4")
    pdf.set_margins(14, 14, 14)
    pdf.set_auto_page_break(True, 14)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 7, _txt(nome_empresa), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8.5)
    for l in linhas_empresa:
        pdf.cell(0, 4, _txt(l), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 8, _txt("FICHA DE CONTROLE DE EPI (NR-6)"), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 6, _txt(f"Colaborador: {c.nome}" + (f"   ·   Setor: {c.setor}" if c.setor else "")),
             new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8)
    pdf.multi_cell(0, 4, _txt("Declaro ter recebido os EPIs abaixo, gratuitamente, e ter sido orientado sobre o uso "
                              "correto, a guarda e a conservação, comprometendo-me a usá-los apenas para a finalidade "
                              "a que se destinam e a comunicar qualquer alteração que os torne impróprios (NR-6)."),
                   new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    entregas = (EpiEntrega.query.filter_by(colaborador_id=c.id).order_by(EpiEntrega.entregue_em, EpiEntrega.id).all())
    with pdf.table(col_widths=(20, 58, 18, 10, 24, 50), line_height=4.5,
                   text_align=("CENTER", "LEFT", "CENTER", "CENTER", "LEFT", "CENTER")) as t:
        pdf.set_font("Helvetica", "", 8)
        cab = t.row()
        for x in ("Data", "EPI", "CA", "Qtd.", "Motivo", "Assinatura"):
            cab.cell(x)
        for x in entregas:
            r = t.row()
            r.cell(f"{x.entregue_em:%d/%m/%Y}")
            r.cell(_txt(x.item + (f" (devolvido {x.devolvido_em:%d/%m/%Y})" if x.devolvido_em else "")))
            r.cell(_txt(x.ca))
            r.cell(str(x.quantidade))
            r.cell(_txt(MOTIVOS.get(x.motivo, x.motivo)))
            if x.assinatura:
                r.cell(img=io.BytesIO(x.assinatura), img_fill_width=True)
            else:
                r.cell("")
    treinos = Treinamento.query.filter_by(colaborador_id=c.id).order_by(Treinamento.realizado_em).all()
    if treinos:
        pdf.ln(5)
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 7, "Treinamentos", new_x="LMARGIN", new_y="NEXT")
        with pdf.table(col_widths=(70, 25, 25, 20, 40), line_height=4.5) as t:
            pdf.set_font("Helvetica", "", 8)
            cab = t.row()
            for x in ("Treinamento", "Realizado", "Vence", "Horas", "Instituição"):
                cab.cell(x)
            for x in treinos:
                r = t.row()
                v = vence_em(x)
                r.cell(_txt(x.nome))
                r.cell(f"{x.realizado_em:%d/%m/%Y}")
                r.cell(f"{v:%d/%m/%Y}" if v else "não vence")
                r.cell(str(x.carga_horaria or ""))
                r.cell(_txt(x.instituicao))
    return bytes(pdf.output())
