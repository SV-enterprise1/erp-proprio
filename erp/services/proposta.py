"""Proposta comercial da OS em PDF: dados da empresa e do cliente, objeto, escopo, valor global e condições.

Custos, taxas e margem do orçamento nunca entram na proposta. O valor é o de venda da OS (o combinado ou, sem ele,
o preço sugerido). Os textos (escopo, prazo, pagamento, validade, garantia, observações) ficam salvos na OS e são
todos livres e editáveis."""
from datetime import timedelta
from decimal import Decimal

from erp.models import ConfigFiscal, agora_utc
from erp.services import almox
from erp.util import brl, data_br

CAMPOS = {"proposta_escopo": 8000, "proposta_prazo": 120, "proposta_pagamento": 200, "proposta_garantia": 200,
          "proposta_obs": 4000}
# a fonte padrão do PDF só tem os caracteres do latim-1: troca os que faltam por equivalentes
TROCAS = {"—": "-", "–": "-", "“": '"', "”": '"', "‘": "'", "’": "'", "•": "-", "…": "...", " ": " ",
          "≤": "<=", "≥": ">=", "€": "EUR", "\t": "    "}


class ErroProposta(Exception):
    pass


def salvar(o, f):
    for campo, limite in CAMPOS.items():
        texto = (f.get(campo) or "").replace("\r\n", "\n").strip()
        if campo not in ("proposta_escopo", "proposta_obs"):
            texto = " ".join(texto.split())
        setattr(o, campo, texto[:limite])
    validade = (f.get("proposta_validade") or "").strip()
    if validade and (not validade.isdigit() or not 1 <= int(validade) <= 365):
        raise ErroProposta("Validade em dias, de 1 a 365 (vazio = não mostrar).")
    o.proposta_validade = int(validade) if validade else None


def valor(o):
    from erp.services import faturamento
    return faturamento.valor_da_os(o)


def _txt(v):
    t = str(v or "")
    for a, b in TROCAS.items():
        t = t.replace(a, b)
    return t.encode("latin-1", "replace").decode("latin-1")


def _doc(d):
    d = "".join(c for c in (d or "") if c.isdigit())
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    return d


def _cep(c):
    c = "".join(x for x in (c or "") if x.isdigit())
    return f"{c[:5]}-{c[5:]}" if len(c) == 8 else c


def _empresa(empresa):
    """Nome e linhas de contato da empresa: da configuração fiscal, se preenchida; senão, do cadastro."""
    cfg = ConfigFiscal.query.first()
    if cfg and (cfg.razao_social or cfg.cnpj):
        nome = cfg.nome_fantasia or cfg.razao_social or empresa.nome
        linhas = []
        if cfg.razao_social and cfg.razao_social != nome:
            linhas.append(cfg.razao_social)
        if cfg.cnpj:
            linhas.append("CNPJ " + _doc(cfg.cnpj) + (f" · IE {cfg.ie}" if cfg.ie else ""))
        rua = ", ".join(x for x in (cfg.logradouro, cfg.numero, cfg.complemento, cfg.bairro) if x)
        cidade = " / ".join(x for x in (cfg.municipio, cfg.uf) if x)
        if rua or cidade:
            linhas.append(" · ".join(x for x in (rua, cidade, _cep(cfg.cep)) if x))
        if cfg.telefone or empresa.telefone:
            linhas.append("Telefone " + (cfg.telefone or empresa.telefone))
        return nome, linhas
    linhas = [x for x in ("CNPJ " + _doc(empresa.documento) if empresa.documento else "", empresa.endereco,
                          ("Telefone " + empresa.telefone) if empresa.telefone else "") if x]
    return empresa.nome, linhas


def _cliente(c):
    linhas = [c.nome]
    if c.documento:
        linhas.append(("CNPJ " if len(c.documento) == 14 else "CPF ") + _doc(c.documento))
    rua = ", ".join(x for x in (c.endereco, c.numero, c.complemento, c.bairro) if x)
    cidade = " / ".join(x for x in (c.municipio, c.uf) if x)
    if rua or cidade:
        linhas.append(" · ".join(x for x in (rua, cidade, _cep(c.cep)) if x))
    contato = " · ".join(x for x in (c.telefone, c.email) if x)
    if contato:
        linhas.append(contato)
    return linhas


def gerar_pdf(o, empresa, autor=""):
    """Bytes do PDF. Levanta ErroProposta se a OS não tem cliente ou valor."""
    from fpdf import FPDF
    if o.interna or not o.cliente:
        raise ErroProposta("Proposta é para OS de cliente: escolha o cliente na OS.")
    v = valor(o)
    if not v:
        raise ErroProposta("Defina o valor de venda (ou monte o orçamento) antes de gerar a proposta.")
    emissao = data_br(agora_utc())
    nome_empresa, linhas_empresa = _empresa(empresa)

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, margin=22)
    pdf.set_margins(18, 16, 18)
    pdf.alias_nb_pages()
    rodape = _txt(f"{nome_empresa} · Proposta {o.numero} · página ")

    def footer():
        pdf.set_y(-14)
        pdf.set_font("Helvetica", "", 8)
        pdf.set_text_color(120)
        pdf.cell(0, 5, rodape + f"{pdf.page_no()}/{{nb}}", align="C")
    pdf.footer = footer
    pdf.add_page()
    largura = pdf.w - pdf.l_margin - pdf.r_margin

    # cabeçalho: empresa à esquerda, número e data à direita
    pdf.set_text_color(20, 32, 43)
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(largura * 0.62, 8, _txt(nome_empresa))
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(largura * 0.38, 8, _txt(f"PROPOSTA Nº {o.numero}"), align="R", new_x="LMARGIN", new_y="NEXT")
    topo = pdf.get_y()
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(80)
    for linha in linhas_empresa:
        pdf.multi_cell(largura * 0.62, 4.5, _txt(linha), new_x="LMARGIN", new_y="NEXT")
    fim_empresa = pdf.get_y()
    pdf.set_xy(pdf.l_margin + largura * 0.62, topo)
    pdf.cell(largura * 0.38, 4.5, _txt(f"Emitida em {emissao:%d/%m/%Y}"), align="R", new_x="RIGHT", new_y="NEXT")
    if o.proposta_validade:
        pdf.set_x(pdf.l_margin + largura * 0.62)
        validade = emissao + timedelta(days=o.proposta_validade)
        pdf.cell(largura * 0.38, 4.5, _txt(f"Válida até {validade:%d/%m/%Y}"), align="R")
    pdf.set_y(max(fim_empresa, pdf.get_y()) + 4)
    pdf.set_draw_color(240, 138, 60)
    pdf.set_line_width(0.8)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(5)

    def titulo(texto):
        pdf.ln(2)
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(168, 78, 21)
        pdf.cell(0, 6, _txt(texto.upper()), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(20, 32, 43)

    def corpo(texto, estilo=""):
        pdf.set_font("Helvetica", estilo, 10)
        pdf.multi_cell(0, 5, _txt(texto), new_x="LMARGIN", new_y="NEXT")

    titulo("Cliente")
    for n, linha in enumerate(_cliente(o.cliente)):
        corpo(linha, "B" if n == 0 else "")

    titulo("Objeto")
    corpo(o.descricao, "B")

    if o.proposta_escopo:
        titulo("Escopo do fornecimento")
        corpo(o.proposta_escopo)

    titulo("Valor")
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 9, _txt(f"{brl(Decimal(v))}"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(80)
    pdf.cell(0, 5, _txt("Valor global do fornecimento descrito acima."), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(20, 32, 43)

    condicoes = [("Prazo de entrega", o.proposta_prazo or (f"Previsão: {o.previsao:%d/%m/%Y}" if o.previsao else "")),
                 ("Condições de pagamento", o.proposta_pagamento),
                 ("Validade da proposta", f"{o.proposta_validade} dias" if o.proposta_validade else ""),
                 ("Garantia", o.proposta_garantia)]
    condicoes = [(k, t) for k, t in condicoes if t]
    if condicoes:
        titulo("Condições")
        for rotulo, texto in condicoes:
            pdf.set_font("Helvetica", "B", 10)
            pdf.cell(48, 5.5, _txt(rotulo + ":"))
            pdf.set_font("Helvetica", "", 10)
            pdf.multi_cell(0, 5.5, _txt(texto), new_x="LMARGIN", new_y="NEXT")

    if o.proposta_obs:
        titulo("Observações")
        corpo(o.proposta_obs)

    # aceite
    if pdf.get_y() > pdf.h - 70:
        pdf.add_page()
    pdf.ln(14)
    pdf.set_draw_color(120)
    pdf.set_line_width(0.2)
    y = pdf.get_y() + 12
    meia = (largura - 14) / 2
    pdf.line(pdf.l_margin, y, pdf.l_margin + meia, y)
    pdf.line(pdf.l_margin + meia + 14, y, pdf.w - pdf.r_margin, y)
    pdf.set_y(y + 1)
    pdf.set_font("Helvetica", "", 9)
    pdf.cell(meia, 5, _txt(nome_empresa), align="C")
    pdf.cell(14, 5, "")
    pdf.cell(meia, 5, _txt(f"De acordo: {o.cliente.nome}"), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(meia, 5, "")
    pdf.cell(14, 5, "")
    pdf.cell(meia, 5, _txt("Data: ____/____/______"), align="C")

    o.proposta_emitida_em = agora_utc()
    almox.registrar(o, "proposta", f"Proposta gerada ({brl(Decimal(v))})", autor)
    return bytes(pdf.output())
