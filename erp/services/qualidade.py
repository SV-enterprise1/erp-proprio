"""Inspeção de qualidade da OS: checklist por etapa (corte, solda, dimensional, pintura, montagem), com resultado,
medida, observação, foto e quem inspecionou. No fim sai o data book em PDF para o cliente: capa, inspeções,
materiais aplicados, fotos, documentos e o termo de entrega."""
import io
from datetime import timedelta

from erp.models import Empresa, InspecaoItem, OSAnexo, agora_utc, db
from erp.services import almox

MODELO = """Corte: Material conforme especificação (perfil, bitola, espessura)
Corte: Medidas de corte conforme desenho
Solda: Cordões sem trincas, porosidade ou mordedura
Solda: Dimensão do filete conforme projeto
Solda: Limpeza de escória e respingos
Dimensional: Medidas gerais conforme desenho
Dimensional: Esquadro, alinhamento e empeno
Pintura: Preparação da superfície (limpeza, desengraxe, jateamento)
Pintura: Espessura da camada seca (µm)
Pintura: Aspecto (sem escorrimento, falhas ou bolhas)
Montagem: Fixação, parafusos e chumbadores conforme projeto
Montagem: Prumo, nível e acabamento final"""

RESULTADOS = {"ok": "Conforme", "nc": "Não conforme", "na": "Não se aplica", "": "Pendente"}


class ErroQualidade(Exception):
    pass


def modelo(e):
    linhas = []
    for linha in ((e.inspecao_modelo if e else "") or MODELO).splitlines():
        if ":" in linha:
            etapa, item = linha.split(":", 1)
            etapa, item = " ".join(etapa.split())[:40], " ".join(item.split())[:200]
            if etapa and item:
                linhas.append((etapa, item))
    return linhas


def normalizar_modelo(texto):
    linhas = [" ".join(l.split()) for l in (texto or "").splitlines() if l.strip()]
    ruins = [l for l in linhas if ":" not in l or not l.split(":", 1)[1].strip()]
    if ruins:
        raise ErroQualidade(f'Use uma linha por item, no formato "Etapa: item". Confira: {ruins[0][:60]}')
    return "\n".join(linhas)


def itens(o):
    return InspecaoItem.query.filter_by(os_id=o.id).order_by(InspecaoItem.ordem, InspecaoItem.id).all()


def iniciar(o, autor=""):
    if o.status == "cancelada":
        raise ErroQualidade("OS cancelada.")
    if InspecaoItem.query.filter_by(os_id=o.id).first():
        return 0
    e = db.session.get(Empresa, o.empresa_id)
    for n, (etapa, item) in enumerate(modelo(e)):
        db.session.add(InspecaoItem(os_id=o.id, etapa=etapa, item=item, ordem=n))
    almox.registrar(o, "qualidade", "Checklist de inspeção iniciado", autor)
    db.session.flush()
    return len(modelo(e))


def adicionar(o, etapa, item):
    etapa, item = " ".join((etapa or "").split())[:40], " ".join((item or "").split())[:200]
    if not etapa or not item:
        raise ErroQualidade("Informe a etapa e o item a inspecionar.")
    ultimo = db.session.query(db.func.max(InspecaoItem.ordem)).filter(InspecaoItem.os_id == o.id,
                                                                       InspecaoItem.etapa == etapa).scalar()
    if ultimo is None:
        ultimo = db.session.query(db.func.coalesce(db.func.max(InspecaoItem.ordem), 0)).filter(
            InspecaoItem.os_id == o.id).scalar() + 100
    # reabre espaço para entrar logo depois dos itens da mesma etapa
    InspecaoItem.query.filter(InspecaoItem.os_id == o.id, InspecaoItem.ordem > ultimo).update(
        {InspecaoItem.ordem: InspecaoItem.ordem + 1}, synchronize_session=False)
    it = InspecaoItem(os_id=o.id, etapa=etapa, item=item, ordem=ultimo + 1)
    db.session.add(it)
    db.session.flush()
    return it


def registrar(o, it, resultado, medida="", obs="", inspetor="", foto=None):
    """Grava o resultado do item. foto = (nome_arquivo, bytes) ou None."""
    if resultado not in RESULTADOS:
        raise ErroQualidade("Resultado inválido.")
    obs = (obs or "").strip()[:2000]
    if resultado == "nc" and not obs:
        raise ErroQualidade(f"{it.item}: descreva a não conformidade (o que está errado e o que será feito).")
    if resultado and not (inspetor or "").strip():
        raise ErroQualidade("Informe quem inspecionou.")
    anterior = it.resultado
    it.resultado, it.medida, it.obs = resultado, " ".join((medida or "").split())[:60], obs
    it.inspetor = " ".join((inspetor or "").split())[:120] if resultado else ""
    it.quando = agora_utc() if resultado else None
    if foto and foto[1]:
        from erp.services import anexos
        a = anexos.anexar(o, foto[0], foto[1], f"Inspeção · {it.etapa}: {it.item}"[:200], inspetor)
        db.session.flush()
        it.anexo_id = a.id
    if resultado != anterior and resultado:
        texto = f"Qualidade · {it.etapa}: {it.item} → {RESULTADOS[resultado].lower()}"
        if resultado == "nc" or (anterior == "nc" and resultado == "ok"):
            texto += f" ({obs[:200]})" if obs else ""
        if anterior == "nc" and resultado == "ok":
            texto += " · não conformidade corrigida"
        almox.registrar(o, "qualidade", texto, inspetor)
    if resultado == "nc" and anterior != "nc":
        from erp.models import NaoConformidade
        from erp.services import nc
        if not NaoConformidade.query.filter(NaoConformidade.inspecao_item_id == it.id,
                                            NaoConformidade.status.notin_(("fechada", "cancelada"))).first():
            nc.abrir(f"{it.etapa}: {it.item}", "inspecao", obs, os_id=o.id, autor=inspetor, inspecao_item_id=it.id)
    return it


def excluir(it):
    if it.resultado:
        raise ErroQualidade("Item já inspecionado não pode ser excluído; marque como \"não se aplica\".")
    db.session.delete(it)


def resumo(o, lista=None):
    lista = itens(o) if lista is None else lista
    etapas = {}
    for it in lista:
        etapas.setdefault(it.etapa, []).append(it)
    cont = {k: sum(1 for it in lista if it.resultado == k) for k in RESULTADOS}
    if not lista:
        situacao = "sem checklist"
    elif cont["nc"]:
        situacao = "com não conformidade"
    elif cont[""]:
        situacao = "em andamento"
    else:
        situacao = "aprovada"
    return {"etapas": [{"nome": k, "itens": v, "pend": sum(1 for x in v if not x.resultado),
                        "nc": sum(1 for x in v if x.resultado == "nc")} for k, v in etapas.items()],
            "total": len(lista), "ok": cont["ok"], "nc": cont["nc"], "na": cont["na"], "pend": cont[""],
            "situacao": situacao}


# ---------- data book ----------
def databook_pdf(o):
    from fpdf import FPDF

    from erp.services.proposta import _cliente, _empresa, _txt
    e = db.session.get(Empresa, o.empresa_id)
    nome_empresa, linhas_empresa = _empresa(e)
    lista = itens(o)
    r = resumo(o, lista)

    class PDF(FPDF):
        def footer(self):
            self.set_y(-12)
            self.set_font("Helvetica", "", 8)
            self.set_text_color(120)
            self.cell(0, 5, _txt(f"Data book · OS {o.numero} · {nome_empresa}"), align="L")
            self.cell(0, 5, f"{self.page_no()}/{{nb}}", align="R")
            self.set_text_color(0)

    pdf = PDF(format="A4")
    pdf.set_margins(16, 14, 16)
    pdf.set_auto_page_break(True, 16)
    largura = pdf.w - pdf.l_margin - pdf.r_margin

    def titulo(t):
        pdf.ln(3)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_fill_color(10, 42, 107)
        pdf.set_text_color(255)
        pdf.cell(0, 8, _txt(" " + t), fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0)
        pdf.ln(2)

    def par(rotulo, valor):
        if not valor:
            return
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(42, 6, _txt(rotulo))
        pdf.set_font("Helvetica", "", 10)
        pdf.multi_cell(largura - 42, 6, _txt(valor), new_x="LMARGIN", new_y="NEXT")

    # capa
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 9, _txt(nome_empresa), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    for l in linhas_empresa:
        pdf.cell(0, 4.5, _txt(l), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(30)
    pdf.set_font("Helvetica", "B", 26)
    pdf.cell(0, 14, "DATA BOOK", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 13)
    pdf.cell(0, 8, _txt(f"Ordem de serviço {o.numero}"), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 13)
    pdf.multi_cell(largura, 7, _txt(o.descricao), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(20)
    if o.cliente:
        linhas_cliente = _cliente(o.cliente)
        par("Cliente", linhas_cliente[0])
        for l in linhas_cliente[1:]:
            par("", l)
    par("Local da obra", getattr(o, "local_obra", "") or "")
    par("Abertura", f"{(o.aberta_em - timedelta(hours=3)):%d/%m/%Y}" if o.aberta_em else "")
    par("Encerramento", f"{(o.encerrada_em - timedelta(hours=3)):%d/%m/%Y}" if o.encerrada_em else "")
    if o.entrega_em:
        par("Entrega", f"{(o.entrega_em - timedelta(hours=3)):%d/%m/%Y} · recebido por {o.entrega_nome}")
    par("Inspeção", f"{r['situacao']} · {r['ok']} conforme(s), {r['nc']} não conforme(s), {r['na']} não se aplica, "
                    f"{r['pend']} pendente(s)" if lista else "sem checklist de inspeção")
    par("Emitido em", f"{(agora_utc() - timedelta(hours=3)):%d/%m/%Y %H:%M}")

    # inspeções
    if lista:
        pdf.add_page()
        titulo("1. Inspeção de qualidade")
        for etapa in r["etapas"]:
            pdf.set_font("Helvetica", "B", 11)
            pdf.cell(0, 7, _txt(etapa["nome"]), new_x="LMARGIN", new_y="NEXT")
            with pdf.table(col_widths=(70, 24, 24, 60), text_align=("LEFT", "CENTER", "CENTER", "LEFT"),
                           line_height=4.6, first_row_as_headings=True) as t:
                pdf.set_font("Helvetica", "", 8.5)
                cab = t.row()
                for c in ("Item", "Resultado", "Medida", "Inspetor / data / observação"):
                    cab.cell(c)
                for it in etapa["itens"]:
                    linha = t.row()
                    linha.cell(_txt(it.item))
                    linha.cell(_txt(RESULTADOS[it.resultado]))
                    linha.cell(_txt(it.medida))
                    det = it.inspetor + (f" · {(it.quando - timedelta(hours=3)):%d/%m/%Y}" if it.quando else "")
                    if it.obs:
                        det += f"\n{it.obs}"
                    linha.cell(_txt(det))
            pdf.ln(3)

    # materiais
    materiais = [l for l in almox.resumo_os(o)["itens"] if l["consumo"] > 0]
    if materiais:
        if not lista:
            pdf.add_page()
        titulo("2. Materiais aplicados")
        with pdf.table(col_widths=(130, 25, 25), text_align=("LEFT", "RIGHT", "CENTER"), line_height=4.6) as t:
            pdf.set_font("Helvetica", "", 8.5)
            cab = t.row()
            for c in ("Material", "Quantidade", "Unidade"):
                cab.cell(c)
            for l in materiais:
                linha = t.row()
                linha.cell(_txt(l["p"].nome_tecnico))
                linha.cell(f"{l['consumo']:.2f}".replace(".", ","))
                linha.cell(_txt(l["p"].unidade))

    # fotos
    fotos = [it for it in lista if it.anexo_id]
    ids = {it.anexo_id for it in fotos}
    extras = [a for a in OSAnexo.query.filter_by(os_id=o.id, visivel_cliente=True).order_by(OSAnexo.id).all()
              if a.imagem and a.id not in ids]
    quadros = [(it.anexo, f"{it.etapa}: {it.item}") for it in fotos if it.anexo and it.anexo.imagem]
    quadros += [(a, a.descricao or a.nome) for a in extras]
    if quadros:
        pdf.add_page()
        titulo("3. Registro fotográfico")
        lado = (largura - 6) / 2
        for n, (a, legenda) in enumerate(quadros[:40]):
            if n % 2 == 0 and pdf.get_y() + lado + 14 > pdf.h - pdf.b_margin:
                pdf.add_page()
            x = pdf.l_margin + (n % 2) * (lado + 6)
            y = pdf.get_y()
            try:
                pdf.image(io.BytesIO(a.conteudo), x=x, y=y, w=lado, h=lado * 0.75, keep_aspect_ratio=True)
            except Exception:  # foto que o leitor de PDF não abre: fica só a legenda
                pass
            pdf.set_xy(x, y + lado * 0.75 + 1)
            pdf.set_font("Helvetica", "", 8)
            pdf.multi_cell(lado, 4, _txt(legenda[:140]), new_x="RIGHT", new_y="TOP")
            if n % 2 == 1 or n == len(quadros[:40]) - 1:
                pdf.set_xy(pdf.l_margin, y + lado * 0.75 + 14)

    # certificados de material e instrumentos calibrados
    from erp.services import manutencao, rastreio
    certs = rastreio.da_os(o)
    instrumentos = manutencao.instrumentos_validos()
    if certs or instrumentos:
        pdf.add_page()
        titulo("4. Rastreabilidade e instrumentos")
        if certs:
            pdf.set_font("Helvetica", "B", 10)
            pdf.cell(0, 6, "Certificados de material (corrida / lote)", new_x="LMARGIN", new_y="NEXT")
            with pdf.table(col_widths=(70, 30, 40, 40), line_height=4.6) as t:
                pdf.set_font("Helvetica", "", 8.5)
                cab = t.row()
                for c in ("Material", "Corrida", "Norma", "Usina / nota"):
                    cab.cell(c)
                for x in certs:
                    linha = t.row()
                    linha.cell(_txt(x["c"].produto.nome_tecnico))
                    linha.cell(_txt(x["c"].corrida))
                    linha.cell(_txt(x["c"].norma))
                    linha.cell(_txt(" · ".join(v for v in (x["c"].usina, f"NF {x['c'].nota}" if x["c"].nota else "") if v)))
            pdf.ln(4)
        if instrumentos:
            pdf.set_font("Helvetica", "B", 10)
            pdf.cell(0, 6, _txt("Instrumentos de medição com calibração válida"), new_x="LMARGIN", new_y="NEXT")
            with pdf.table(col_widths=(70, 30, 30, 50), line_height=4.6) as t:
                pdf.set_font("Helvetica", "", 8.5)
                cab = t.row()
                for c in ("Instrumento", "Calibrado em", "Válido até", "Certificado / laboratório"):
                    cab.cell(c)
                for x in instrumentos:
                    linha = t.row()
                    linha.cell(_txt(x["e"].nome + (f" ({x['e'].codigo})" if x["e"].codigo else "")))
                    linha.cell(f"{x['cal'].data:%d/%m/%Y}")
                    linha.cell(f"{x['cal'].proxima:%d/%m/%Y}" if x["cal"].proxima else "")
                    linha.cell(_txt(" · ".join(v for v in (x["cal"].certificado_numero, x["cal"].responsavel) if v)))

    # soldagem
    from erp.services import soldagem
    soldas = soldagem.da_os(o)
    if soldas:
        pdf.add_page()
        titulo("5. Soldagem: soldadores qualificados e procedimentos")
        with pdf.table(col_widths=(20, 58, 42, 30, 30), line_height=4.6) as t:
            pdf.set_font("Helvetica", "", 8.5)
            cab = t.row()
            for c in ("Data", "Junta / peça", "Soldador (sinete)", "Processo / EPS", "RQS / validade"):
                cab.cell(c)
            for x in soldas:
                q = x.qualificacao
                linha = t.row()
                linha.cell(f"{x.data:%d/%m/%Y}")
                linha.cell(_txt(x.junta))
                linha.cell(_txt(x.colaborador.nome + (f" ({x.colaborador.sinete})" if x.colaborador.sinete else "")))
                linha.cell(_txt(x.processo + (f" / {x.procedimento.codigo}" if x.procedimento else "")))
                if q:
                    v = soldagem.vence_em(q, soldagem.ultimo_uso(q.colaborador_id, q.processo, x.data))
                    linha.cell(_txt((q.numero or "registrado") + (f" · até {v:%d/%m/%Y}" if v else "")))
                else:
                    linha.cell("")
        usados = {}
        for x in soldas:
            if x.consumivel:
                k = (x.consumivel_id, x.lote_id)
                if k not in usados or (x.secagem and (not usados[k].secagem or x.secagem.quando > usados[k].secagem.quando)):
                    usados[k] = x
        if usados:
            pdf.ln(3)
            pdf.set_font("Helvetica", "B", 10)
            pdf.cell(0, 6, _txt("Consumíveis de solda"), new_x="LMARGIN", new_y="NEXT")
            with pdf.table(col_widths=(60, 30, 40, 50), line_height=4.6) as t:
                pdf.set_font("Helvetica", "", 8.5)
                cab = t.row()
                for c in ("Consumível", "Lote", "Certificado", "Secagem na estufa"):
                    cab.cell(c)
                for x in sorted(usados.values(), key=lambda x: x.consumivel.produto.nome):
                    linha = t.row()
                    linha.cell(_txt(x.consumivel.produto.nome + (f" ({x.consumivel.classe})" if x.consumivel.classe else "")))
                    linha.cell(_txt(x.lote.corrida if x.lote else "-"))
                    linha.cell(_txt(" · ".join(v for v in ((x.lote.norma if x.lote else ""),
                                                           ("anexo" if x.lote and x.lote.arquivo_nome else "")) if v)))
                    sec = x.secagem
                    linha.cell(_txt(f"{(sec.quando - timedelta(hours=3)):%d/%m/%Y %H:%M} · {sec.temperatura} °C"
                                    + (f" · {sec.horas:f} h" if sec.horas else "") if sec else
                                    ("não exige" if not x.consumivel.secagem else "-")))
        eps = {x.procedimento for x in soldas if x.procedimento}
        if eps:
            pdf.ln(2)
            pdf.set_font("Helvetica", "", 8.5)
            for p in sorted(eps, key=lambda p: p.codigo):
                pdf.multi_cell(largura, 4.6, _txt(f"{p.codigo}: {p.processo}" + "".join(
                    f" · {v}" for v in (p.norma, p.material, p.consumivel, p.posicoes, p.espessura) if v)),
                    new_x="LMARGIN", new_y="NEXT")

    # ensaios não destrutivos e não conformidades
    from erp.models import EnsaioSolda
    from erp.services import nc as svc_nc
    ends = (EnsaioSolda.query.filter_by(os_id=o.id).options(db.selectinload(EnsaioSolda.solda))
            .order_by(EnsaioSolda.data, EnsaioSolda.id).all())
    rncs = [x for x in svc_nc.da_os(o) if x.status != "cancelada"]
    if ends or rncs:
        pdf.add_page()
        titulo("5.1 Ensaios não destrutivos e não conformidades")
        if ends:
            with pdf.table(col_widths=(20, 40, 30, 24, 64), line_height=4.6) as t:
                pdf.set_font("Helvetica", "", 8.5)
                cab = t.row()
                for c in ("Data", "Junta", "Método / extensão", "Resultado", "Inspetor / laudo / critério"):
                    cab.cell(c)
                for e in ends:
                    linha = t.row()
                    linha.cell(f"{e.data:%d/%m/%Y}")
                    linha.cell(_txt(e.solda.junta))
                    linha.cell(_txt(f"{e.metodo} · {e.extensao}"))
                    linha.cell(_txt(("Aprovado" if e.resultado == "aprovado" else "Reprovado")
                                    + (" (reensaio)" if e.reensaio_de else "")))
                    linha.cell(_txt(" · ".join(v for v in (e.inspetor + (f" ({e.qualificacao})" if e.qualificacao else ""),
                                                           f"laudo {e.laudo}" if e.laudo else "", e.criterio) if v)
                                    + (f"\nDefeito: {e.defeito}" if e.defeito else "")))
            pdf.ln(3)
        if rncs:
            pdf.set_font("Helvetica", "B", 10)
            pdf.cell(0, 6, _txt("Não conformidades (RNC)"), new_x="LMARGIN", new_y="NEXT")
            with pdf.table(col_widths=(16, 52, 86, 24), line_height=4.6) as t:
                pdf.set_font("Helvetica", "", 8.5)
                cab = t.row()
                for c in ("RNC", "Ocorrência", "Correção / causa / ação", "Situação"):
                    cab.cell(c)
                for x in rncs:
                    linha = t.row()
                    linha.cell(str(x.numero))
                    linha.cell(_txt(x.titulo))
                    linha.cell(_txt("\n".join(f"{r}: {v[:300]}" for r, v in (("Correção", x.correcao), ("Causa", x.causa),
                                                                            ("Ação", x.acao), ("Verificação", x.verificacao))
                                              if v) or "-"))
                    linha.cell(_txt(svc_nc.STATUS[x.status]))

    # relatórios diários de obra
    from erp.services import rdo as svc_rdo
    rdos = sorted(svc_rdo.da_os(o), key=lambda r: r.data)
    if rdos:
        pdf.add_page()
        titulo("6. Relatórios diários de obra (RDO)")
        with pdf.table(col_widths=(20, 26, 84, 48), line_height=4.6) as t:
            pdf.set_font("Helvetica", "", 8.5)
            cab = t.row()
            for c in ("Data", "Clima", "Atividades e ocorrências", "Equipe / assinado por"):
                cab.cell(c)
            for r in rdos:
                linha = t.row()
                linha.cell(f"{r.data:%d/%m/%Y}")
                linha.cell(_txt(" / ".join(svc_rdo.CLIMAS.get(x, "") for x in (r.clima_manha, r.clima_tarde) if x)))
                linha.cell(_txt(r.atividades[:900] + (f"\nOcorrências: {r.ocorrencias[:400]}" if r.ocorrencias else "")))
                linha.cell(_txt((r.equipe or "")[:200] + (f"\nAssinado: {r.cliente_nome}" if r.assinado_em
                                                          else "\n(sem assinatura)")))

    # expedição
    from erp.models import Romaneio
    from erp.services import producao as svc_prod
    roms = [x for x in Romaneio.query.filter_by(os_id=o.id).order_by(Romaneio.numero).all() if x.status != "cancelado"]
    if roms:
        if pdf.get_y() > pdf.h - 80:
            pdf.add_page()
        titulo("6.1 Expedição (romaneios)")
        with pdf.table(col_widths=(20, 22, 70, 30, 38), line_height=4.6) as t:
            pdf.set_font("Helvetica", "", 8.5)
            cab = t.row()
            for c in ("Romaneio", "Data", "Peças", "Peso (kg)", "Recebido por"):
                cab.cell(c)
            for x in roms:
                linha = t.row()
                linha.cell(str(x.numero))
                linha.cell(f"{x.data:%d/%m/%Y}")
                linha.cell(_txt(", ".join(f"{i.peca.marca} ({i.quantidade})" for i in x.itens)[:300]))
                linha.cell(f"{svc_prod.peso_romaneio(x):.0f}")
                linha.cell(_txt(f"{x.recebido_nome} {(x.recebido_em - timedelta(hours=3)):%d/%m/%Y}" if x.recebido_em
                                else "a confirmar"))
        pdf.ln(3)

    # documentos
    docs = [a for a in OSAnexo.query.filter_by(os_id=o.id).order_by(OSAnexo.id).all() if not a.imagem]
    if docs or o.entrega_em:
        if pdf.get_y() > pdf.h - 70:
            pdf.add_page()
        titulo("7. Documentos e entrega")
        pdf.set_font("Helvetica", "", 9.5)
        for a in docs:
            pdf.multi_cell(largura, 5, _txt(f"- {a.descricao or a.nome} ({a.nome})"), new_x="LMARGIN", new_y="NEXT")
        if o.entrega_em:
            pdf.ln(2)
            quando = o.entrega_em - timedelta(hours=3)
            pdf.multi_cell(largura, 5, _txt(
                f"Entrega confirmada por {o.entrega_nome}" + (f" ({o.entrega_doc})" if o.entrega_doc else "")
                + f" em {quando:%d/%m/%Y %H:%M}, com assinatura na tela (termo de entrega nos anexos da OS)."),
                new_x="LMARGIN", new_y="NEXT")
    if any(x["c"].arquivo_nome for x in certs):
        pdf.ln(3)
        pdf.set_font("Helvetica", "I", 9)
        pdf.multi_cell(largura, 5, _txt("Os certificados de material seguem anexos nas páginas finais."),
                       new_x="LMARGIN", new_y="NEXT")
    pdf.alias_nb_pages()
    extras = []
    for q in {x.qualificacao for x in soldas if x.qualificacao and x.qualificacao.arquivo_nome}:
        extras.append((f"Qualificação {q.processo} de {q.colaborador.nome}" + (f" - RQS {q.numero}" if q.numero else ""),
                       q.arquivo_mime, q.arquivo))
    for p in {x.procedimento for x in soldas if x.procedimento and x.procedimento.arquivo_nome}:
        extras.append((f"EPS {p.codigo}", p.arquivo_mime, p.arquivo))
    ja = {x["c"].id for x in certs}
    for lt in {x.lote for x in soldas if x.lote and x.lote.arquivo_nome and x.lote.id not in ja}:
        extras.append((f"Certificado do consumível {lt.produto.nome} - lote {lt.corrida}", lt.arquivo_mime, lt.arquivo))
    for e in ends:
        if e.arquivo_nome:
            extras.append((f"Laudo {e.metodo} {e.laudo or ''} - junta {e.solda.junta}", e.arquivo_mime, e.arquivo))
    return _anexar_certificados(bytes(pdf.output()), certs, extras)


def _anexar_certificados(principal, certs, extras=()):
    """Junta ao fim do data book os arquivos dos certificados (PDF inteiro; foto vira uma página), e os extras
    (título, tipo, conteúdo): qualificações dos soldadores e EPS."""
    arquivos = [(f"Certificado: {x['c'].produto.nome_tecnico} - corrida {x['c'].corrida}", x["c"].arquivo_mime,
                 x["c"].arquivo) for x in certs if x["c"].arquivo_nome] + list(extras)
    if not arquivos:
        return principal
    from fpdf import FPDF
    from pypdf import PdfReader, PdfWriter

    from erp.services.proposta import _txt
    w = PdfWriter()
    w.append(PdfReader(io.BytesIO(principal)))
    for titulo, mime, conteudo in arquivos:
        try:
            if mime == "application/pdf":
                w.append(PdfReader(io.BytesIO(conteudo)))
            else:
                p = FPDF(format="A4")
                p.add_page()
                p.set_font("Helvetica", "B", 10)
                p.cell(0, 6, _txt(titulo), new_x="LMARGIN", new_y="NEXT")
                p.image(io.BytesIO(conteudo), x=10, y=20, w=190, h=260, keep_aspect_ratio=True)
                w.append(PdfReader(io.BytesIO(bytes(p.output()))))
        except Exception:  # arquivo que não abre: fica só a linha na tabela
            continue
    saida = io.BytesIO()
    w.write(saida)
    return saida.getvalue()
