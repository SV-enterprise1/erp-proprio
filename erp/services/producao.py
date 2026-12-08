"""Produção por peça e desenhos com revisão.

Desenhos: cada código (DE-101) tem revisões; subir a revisão nova deixa a anterior obsoleta (o PDF antigo sai
carimbado "OBSOLETO") e avisa quem acompanha as OS, apontando as peças que já passaram do corte por aquele desenho.

Peças: a lista de marcas da OS (colada da planilha do projeto) passa pelas etapas da oficina. Cada avanço diz quantas
peças passaram por uma etapa; uma etapa não passa da anterior. O andamento da OS é pelo peso (ou pela quantidade)."""
import io
from decimal import Decimal, InvalidOperation

from erp.models import AvancoPeca, Colaborador, DesenhoOS, PecaOS, agora_utc, db

ETAPAS = {"corte": "Corte", "montagem": "Montagem", "solda": "Solda", "acabamento": "Acabamento",
          "pintura": "Pintura", "expedicao": "Expedição"}
TIPOS_DESENHO = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".dwg": "application/acad", ".dxf": "image/vnd.dxf"}
LIMITE = 20 * 1024 * 1024
MAX_LINHAS = 2000  # peças por colagem
MAX_PECAS_OS = 5000


class ErroProducao(Exception):
    pass


def _txt(v, n):
    return " ".join(str(v or "").split())[:n]


# ---------- desenhos ----------
def enviar_desenho(o, f, arquivo, autor=""):
    """Grava o desenho. Mesmo código com revisão nova: a anterior fica obsoleta. Devolve (desenho, substituído)."""
    from erp.services import almox, avisos
    codigo = _txt(f.get("codigo"), 40).upper()
    revisao = _txt(f.get("revisao"), 8).upper()
    if not codigo:
        raise ErroProducao("Informe o código do desenho (ex.: DE-101).")
    if not revisao:
        raise ErroProducao("Informe a revisão (ex.: 0, 1, A, B).")
    if not arquivo or not arquivo[1]:
        raise ErroProducao("Escolha o arquivo do desenho.")
    nome = arquivo[0].rsplit("/", 1)[-1].rsplit("\\", 1)[-1][:160]
    ext = ("." + nome.rsplit(".", 1)[-1].lower()) if "." in nome else ""
    if ext not in TIPOS_DESENHO:
        raise ErroProducao("Desenho em PDF, DWG, DXF, PNG ou JPG.")
    if len(arquivo[1]) > LIMITE:
        raise ErroProducao("Arquivo passa de 20 MB.")
    if DesenhoOS.query.filter_by(os_id=o.id, codigo=codigo, revisao=revisao).first():
        raise ErroProducao(f"O desenho {codigo} já tem a revisão {revisao}. Use a próxima revisão.")
    anterior = DesenhoOS.query.filter_by(os_id=o.id, codigo=codigo, vigente=True).first()
    motivo = _txt(f.get("motivo"), 300)
    if anterior and len(motivo) < 3:
        raise ErroProducao(f"Diga o que mudou da revisão {anterior.revisao} para a {revisao} (a oficina precisa saber).")
    d = DesenhoOS(os_id=o.id, codigo=codigo, revisao=revisao, titulo=_txt(f.get("titulo"), 160)
                  or (anterior.titulo if anterior else ""), motivo=motivo, arquivo_nome=nome,
                  arquivo_mime=TIPOS_DESENHO[ext], arquivo=arquivo[1], autor=(autor or "")[:120])
    if anterior:
        anterior.vigente, anterior.substituido_em = False, agora_utc()
    db.session.add(d)
    db.session.flush()
    if anterior:
        feitas = [p for p in PecaOS.query.filter_by(os_id=o.id, desenho=codigo).all() if feito(p).get(p.lista()[0], 0)]
        texto = f"Desenho {codigo} passou da revisão {anterior.revisao} para a {revisao}: {motivo}"
        if feitas:
            texto += f". Já cortadas: {', '.join(p.marca for p in feitas[:10])}: conferir"
        almox.registrar(o, "qualidade", texto[:500], autor)
        avisos.avisar("desenho", f"OS {o.numero}: desenho {codigo} rev. {revisao}", texto[:150],
                      f"/os/{o.id}/desenhos", f"desenho-{o.id}-{codigo}")
    else:
        almox.registrar(o, "qualidade", f"Desenho {codigo} rev. {revisao} anexado", autor)
    return d, anterior


def desenhos(o):
    """[{codigo, vigente, antigos[]}] por código."""
    grupos = {}
    for d in DesenhoOS.query.filter_by(os_id=o.id).order_by(DesenhoOS.codigo, DesenhoOS.id.desc()).all():
        g = grupos.setdefault(d.codigo, {"codigo": d.codigo, "vigente": None, "antigos": []})
        if d.vigente:
            g["vigente"] = d
        else:
            g["antigos"].append(d)
    return list(grupos.values())


def arquivo_para_baixar(d):
    """(bytes, mime, nome). PDF de revisão obsoleta sai carimbado em todas as páginas."""
    if d.vigente or d.arquivo_mime != "application/pdf":
        return d.arquivo, d.arquivo_mime, d.arquivo_nome
    from fpdf import FPDF
    from pypdf import PdfReader, PdfWriter
    nova = DesenhoOS.query.filter_by(os_id=d.os_id, codigo=d.codigo, vigente=True).first()
    texto = f"OBSOLETO - REV. {d.revisao}" + (f" SUBSTITUÍDA PELA REV. {nova.revisao}" if nova else "")
    try:
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(d.arquivo)))
        for pg in w.pages:
            larg, alt = float(pg.mediabox.width), float(pg.mediabox.height)
            c = FPDF(unit="pt", format=(larg, alt))
            c.set_auto_page_break(False)
            c.add_page()
            c.set_text_color(200, 20, 20)
            tam = max(18, min(larg, alt) / 14)
            c.set_font("Helvetica", "B", tam)
            c.set_draw_color(200, 20, 20)
            c.set_line_width(3)
            c.rect(8, 8, larg - 16, alt - 16)
            with c.rotation(30, larg / 2, alt / 2):
                c.set_xy(0, alt / 2 - tam / 2)
                c.cell(larg, tam, texto.encode("latin-1", "replace").decode("latin-1"), align="C")
            pg.merge_page(PdfReader(io.BytesIO(bytes(c.output()))).pages[0])
        saida = io.BytesIO()
        w.write(saida)
        return saida.getvalue(), d.arquivo_mime, f"OBSOLETO_{d.arquivo_nome}"
    except Exception:  # PDF que não abre: vai como veio, com o nome avisando
        return d.arquivo, d.arquivo_mime, f"OBSOLETO_{d.arquivo_nome}"


# ---------- peças ----------
def _lista(p):
    return [e for e in (p.etapas or "").split(",") if e in ETAPAS]


PecaOS.lista = _lista


def _numero(v, nome, inteiro=False):
    v = (v or "").strip().replace(".", "").replace(",", ".") if not inteiro else (v or "").strip()
    if not v:
        return None
    try:
        n = int(v) if inteiro else Decimal(v)
    except (ValueError, InvalidOperation):
        raise ValueError(f"{nome} \"{v}\" não é um número.")
    if n < 0:
        raise ValueError(f"{nome} não pode ser negativo.")
    return n


def adicionar_pecas(o, texto, etapas, autor=""):
    """Uma peça por linha: marca; descrição; quantidade; peso unitário (kg); código do desenho.
    Aceita ; ou tabulação (colado do Excel). Marca que já existe é atualizada (o andamento fica).
    Devolve (novas, atualizadas, erros[(linha, msg)])."""
    etapas = [e for e in ETAPAS if e in (etapas or [])]
    if not etapas:
        raise ErroProducao("Escolha por quais etapas as peças passam.")
    if sum(1 for l in (texto or "").splitlines() if l.strip()) > MAX_LINHAS:
        raise ErroProducao(f"A lista passa de {MAX_LINHAS} linhas: cole em partes.")
    existentes = {p.marca.upper(): p for p in PecaOS.query.filter_by(os_id=o.id).all()}
    ordem = max([p.ordem for p in existentes.values()], default=0)
    novas = atualizadas = 0
    erros = []
    for n, linha in enumerate((texto or "").splitlines(), start=1):
        if not linha.strip():
            continue
        partes = [x.strip() for x in (linha.split("\t") if "\t" in linha else linha.split(";"))]
        partes += [""] * (5 - len(partes))
        marca, descricao, qtd, peso, desenho = partes[:5]
        if n == 1 and qtd and not qtd.replace(".", "").replace(",", "").isdigit():
            continue  # linha de títulos
        marca = _txt(marca, 40).upper()
        if not marca:
            erros.append((n, "Falta a marca da peça."))
            continue
        try:
            q = _numero(qtd, "Quantidade", inteiro=True) or 1
            kg = _numero(peso, "Peso")
        except ValueError as e:
            erros.append((n, str(e)))
            continue
        if q > 10000:
            erros.append((n, "Quantidade fora do esperado."))
            continue
        p = existentes.get(marca)
        if p is None:
            if len(existentes) >= MAX_PECAS_OS:
                erros.append((n, f"A OS já tem {MAX_PECAS_OS} marcas: o limite da lista."))
                break
            ordem += 1
            p = PecaOS(os_id=o.id, marca=marca, etapas=",".join(etapas), ordem=ordem)
            db.session.add(p)
            existentes[marca] = p
            novas += 1
        else:
            if q < max(feito(p).values(), default=0):
                erros.append((n, f"{marca}: já há mais peças feitas do que a quantidade nova ({q})."))
                continue
            atualizadas += 1
        p.descricao, p.quantidade, p.peso_kg = _txt(descricao, 200) or p.descricao or "", q, kg if kg is not None else p.peso_kg
        p.desenho = _txt(desenho, 40).upper() or p.desenho or ""
    if novas or atualizadas:
        from erp.services import almox
        almox.registrar(o, "anotacao", f"Lista de peças: {novas} nova(s), {atualizadas} atualizada(s)", autor)
    return novas, atualizadas, erros


def feito(p):
    """{etapa: quantas peças passaram}."""
    tot = {e: 0 for e in p.lista()}
    for a in p.avancos:
        if a.etapa in tot:
            tot[a.etapa] += a.quantidade
    return tot


def avancar(p, etapa, quantidade, colaborador_id=None, autor=""):
    if etapa not in p.lista():
        raise ErroProducao(f"A peça {p.marca} não passa por {ETAPAS.get(etapa, etapa).lower()}.")
    try:
        q = int(str(quantidade).strip())
    except ValueError:
        raise ErroProducao("Quantidade inválida.")
    if q == 0:
        raise ErroProducao("Informe quantas peças passaram pela etapa.")
    f = feito(p)
    etapas = p.lista()
    i = etapas.index(etapa)
    teto = f[etapas[i - 1]] if i else p.quantidade
    novo = f[etapa] + q
    if novo > teto:
        falta = teto - f[etapa]
        if i:
            raise ErroProducao(f"{p.marca}: só {teto} passaram por {ETAPAS[etapas[i - 1]].lower()}; "
                               f"dá para lançar até {max(falta, 0)} em {ETAPAS[etapa].lower()}.")
        raise ErroProducao(f"{p.marca}: são {p.quantidade} peças; faltam {max(falta, 0)} em {ETAPAS[etapa].lower()}.")
    if novo < 0:
        raise ErroProducao("A correção deixaria a etapa negativa.")
    if i + 1 < len(etapas) and novo < f[etapas[i + 1]]:
        raise ErroProducao(f"Já há {f[etapas[i + 1]]} em {ETAPAS[etapas[i + 1]].lower()}: corrija aquela etapa antes.")
    c = None
    if colaborador_id:
        c = Colaborador.query.filter_by(id=int(colaborador_id)).first()
        if c is None:
            raise ErroProducao("Colaborador não encontrado.")
    a = AvancoPeca(peca_id=p.id, etapa=etapa, quantidade=q, colaborador_id=c.id if c else None,
                   autor=(autor or "")[:120])
    db.session.add(a)
    p.avancos.append(a)
    return a


def remover_peca(p):
    if any(a.quantidade for a in p.avancos):
        raise ErroProducao(f"A peça {p.marca} já tem avanço lançado: corrija os avanços para zero antes.")
    db.session.delete(p)


def situacao(o):
    """Peças com o andamento, o % por etapa e o geral (pelo peso; sem peso, pela quantidade)."""
    pecas = (PecaOS.query.filter_by(os_id=o.id).options(db.selectinload(PecaOS.avancos))
             .order_by(PecaOS.ordem, PecaOS.id).all())
    vig = {d.codigo: d for d in DesenhoOS.query.filter_by(os_id=o.id, vigente=True).all()}
    linhas, total_peso, feito_peso = [], Decimal(0), Decimal(0)
    por_etapa = {e: [Decimal(0), Decimal(0)] for e in ETAPAS}
    usa_peso = pecas and all(p.peso_kg for p in pecas)
    for p in pecas:
        f = feito(p)
        etapas = p.lista()
        peso = Decimal(p.peso_kg or 0) * p.quantidade if usa_peso else Decimal(p.quantidade)
        frac = sum(Decimal(f[e]) / p.quantidade for e in etapas) / len(etapas) if etapas else Decimal(0)
        total_peso += peso
        feito_peso += peso * frac
        for e in etapas:
            por_etapa[e][0] += peso
            por_etapa[e][1] += peso * Decimal(f[e]) / p.quantidade
        proxima = next((e for e in etapas if f[e] < p.quantidade), None)
        d = vig.get(p.desenho) if p.desenho else None
        primeiro = min((a.quando for a in p.avancos), default=None)
        revisar = bool(d and primeiro and d.criado_em > primeiro and d.revisao and
                       DesenhoOS.query.filter_by(os_id=o.id, codigo=p.desenho).count() > 1)
        linhas.append({"p": p, "feito": f, "etapas": etapas, "proxima": proxima, "desenho": d,
                       "sem_desenho": bool(p.desenho and not d), "revisar": revisar,
                       "pronta": proxima is None})
    pct = int(feito_peso * 100 / total_peso) if total_peso else 0
    etapas_pct = {e: int(v[1] * 100 / v[0]) for e, v in por_etapa.items() if v[0]}
    return {"linhas": linhas, "pct": pct, "etapas": etapas_pct, "por_peso": bool(usa_peso),
            "prontas": sum(1 for l in linhas if l["pronta"]), "total": len(linhas),
            "peso_total": sum(Decimal(p.peso_kg or 0) * p.quantidade for p in pecas)}


# ---------- etiquetas com QR code ----------
def _qr_png(texto):
    import qrcode
    img = qrcode.make(texto, box_size=8, border=1)
    saida = io.BytesIO()
    img.save(saida, format="PNG")
    return saida.getvalue()


def etiquetas_pdf(o, pecas, url_de, por_unidade=True):
    """A4 com 3 x 8 etiquetas (63 x 34 mm): QR code que abre a peça no ERP, OS, marca, descrição e desenho.
    por_unidade: uma etiqueta para cada peça física (V1 1/4, 2/4...); senão, uma por marca."""
    from fpdf import FPDF
    from erp.util import qtd as fmt_qtd
    vig = {d.codigo: d.revisao for d in DesenhoOS.query.filter_by(os_id=o.id, vigente=True).all()}
    itens = []
    for p in pecas:
        n = p.quantidade if por_unidade else 1
        for i in range(1, n + 1):
            itens.append((p, f"{i}/{p.quantidade}" if por_unidade and p.quantidade > 1 else f"{p.quantidade} un"))
    if len(itens) > 600:
        raise ErroProducao(f"São {len(itens)} etiquetas: imprima por marca (uma por peça) ou em partes.")
    t = lambda s: str(s or "").encode("latin-1", "replace").decode("latin-1")
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(False)
    pdf.set_margins(7, 12)
    larg, alt, cols, linhas = 63.5, 34, 3, 8
    qrs = {}
    for n, (p, contagem) in enumerate(itens):
        if n % (cols * linhas) == 0:
            pdf.add_page()
        pos = n % (cols * linhas)
        x = 7 + (pos % cols) * (larg + 2.5)
        y = 12 + (pos // cols) * alt
        pdf.set_draw_color(200, 200, 200)
        pdf.rect(x, y, larg, alt - 1.5)
        if p.id not in qrs:
            qrs[p.id] = _qr_png(url_de(p))
        pdf.image(io.BytesIO(qrs[p.id]), x=x + 1.5, y=y + 1.5, w=28, h=28)
        tx = x + 31
        pdf.set_xy(tx, y + 2)
        pdf.set_font("Helvetica", "", 7)
        pdf.cell(larg - 32, 3.5, t(f"OS {o.numero}"))
        pdf.set_xy(tx, y + 6)
        pdf.set_font("Helvetica", "B", 15)
        pdf.cell(larg - 32, 7, t(p.marca))
        pdf.set_xy(tx, y + 13.5)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(larg - 32, 4, t(contagem))
        pdf.set_xy(tx, y + 18)
        pdf.set_font("Helvetica", "", 6.5)
        pdf.multi_cell(larg - 32, 2.8, t(p.descricao[:70]), max_line_height=2.8, align="L")
        rodape = " · ".join(v for v in (f"{p.desenho} rev. {vig[p.desenho]}" if p.desenho in vig else p.desenho,
                                         f"{fmt_qtd(p.peso_kg)} kg" if p.peso_kg else "") if v)
        pdf.set_xy(tx, y + 27.5)
        pdf.cell(larg - 32, 3, t(rodape[:40]))
    return bytes(pdf.output())


# ---------- romaneio de expedição ----------
def enviado(p):
    from erp.models import Romaneio, RomaneioItem
    return int(db.session.query(db.func.coalesce(db.func.sum(RomaneioItem.quantidade), 0))
               .join(Romaneio, Romaneio.id == RomaneioItem.romaneio_id)
               .filter(RomaneioItem.peca_id == p.id, Romaneio.status != "cancelado").scalar())


def disponivel(p):
    """Quantas peças podem ir num romaneio agora."""
    f, etapas = feito(p), p.lista()
    if "expedicao" in etapas:
        i = etapas.index("expedicao")
        return (f[etapas[i - 1]] if i else p.quantidade) - f["expedicao"]
    return (f[etapas[-1]] if etapas else 0) - enviado(p)


def criar_romaneio(o, quantidades, f, autor=""):
    """quantidades = {peca_id: q}. Peça que passa pela etapa expedição tem a etapa lançada junto."""
    from erp.models import Romaneio, RomaneioItem, proximo_numero
    from erp.services import almox
    from erp.util import data as ler_data, hoje
    if o.status != "aberta":
        raise ErroProducao("A OS não está aberta.")
    pecas = {p.id: p for p in PecaOS.query.filter_by(os_id=o.id).all()}
    itens = []
    for pid, q in quantidades.items():
        p = pecas.get(int(pid))
        if p is None:
            raise ErroProducao("Peça não encontrada nesta OS.")
        try:
            q = int(str(q or "0").strip() or 0)
        except ValueError:
            raise ErroProducao(f"{p.marca}: quantidade inválida.")
        if q < 0:
            raise ErroProducao(f"{p.marca}: quantidade negativa.")
        if q == 0:
            continue
        livre = disponivel(p)
        if q > livre:
            raise ErroProducao(f"{p.marca}: só {max(livre, 0)} pronta(s) para expedir.")
        itens.append((p, q))
    if not itens:
        raise ErroProducao("Informe quantas peças vão nesta carga.")
    try:
        d = ler_data(f.get("data")) or hoje()
    except ValueError:
        raise ErroProducao("Data inválida.")
    r = Romaneio(numero=proximo_numero("romaneio"), os_id=o.id, data=d, motorista=_txt(f.get("motorista"), 120),
                 veiculo=_txt(f.get("veiculo"), 60), obs=_txt(f.get("obs"), 300), autor=(autor or "")[:120])
    db.session.add(r)
    db.session.flush()
    for p, q in itens:
        db.session.add(RomaneioItem(romaneio_id=r.id, peca_id=p.id, quantidade=q))
        if "expedicao" in p.lista():
            avancar(p, "expedicao", q, None, autor)
    db.session.flush()
    almox.registrar(o, "entrega", f"Romaneio {r.numero}: {sum(q for _, q in itens)} peça(s), "
                                  f"{peso_romaneio(r):.0f} kg", autor)
    return r


def peso_romaneio(r):
    return sum((Decimal(i.peca.peso_kg or 0) * i.quantidade for i in r.itens), Decimal(0))


def cancelar_romaneio(r, autor=""):
    from erp.services import almox
    if r.status != "emitido":
        raise ErroProducao("Só dá para cancelar romaneio ainda não entregue.")
    for i in r.itens:
        if "expedicao" in i.peca.lista():
            avancar(i.peca, "expedicao", -i.quantidade, None, autor)
    r.status = "cancelado"
    almox.registrar(r.os, "entrega", f"Romaneio {r.numero} cancelado", autor)


def receber_romaneio(r, nome, assinatura):
    from erp.services import almox
    from erp.services.portal import ErroPortal, _png
    if r.status != "emitido":
        raise ErroProducao("Este romaneio não está aguardando entrega.")
    nome = " ".join((nome or "").split())[:120]
    if len(nome) < 3:
        raise ErroProducao("Escreva o nome de quem recebeu.")
    try:
        r.assinatura = _png(assinatura)
    except ErroPortal:
        raise ErroProducao("Assine no quadro antes de confirmar.")
    r.recebido_nome, r.recebido_em, r.status = nome, agora_utc(), "entregue"
    almox.registrar(r.os, "entrega", f"Romaneio {r.numero} recebido por {nome}", nome)


def romaneio_pdf(r):
    from datetime import timedelta

    from fpdf import FPDF

    from erp.models import Empresa
    from erp.util import qtd as fmt_qtd
    t = lambda s: str(s or "").encode("latin-1", "replace").decode("latin-1")
    e = db.session.get(Empresa, r.empresa_id)
    o = r.os
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, 20)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 7, t(e.nome), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, t(f"ROMANEIO DE EXPEDIÇÃO Nº {r.numero}"), new_x="LMARGIN", new_y="NEXT")
    if r.status == "cancelado":
        pdf.set_text_color(200, 20, 20)
        pdf.cell(0, 7, "CANCELADO", new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
    pdf.set_font("Helvetica", "", 10)
    for rot, v in (("OS", f"{o.numero} - {o.descricao}"), ("Cliente", o.cliente.nome if o.cliente else ""),
                   ("Local da obra", o.local_obra or ""), ("Data", f"{r.data:%d/%m/%Y}"),
                   ("Motorista", r.motorista), ("Veículo", r.veiculo), ("Observação", r.obs)):
        if v:
            pdf.set_font("Helvetica", "B", 10)
            pdf.cell(32, 6, t(rot))
            pdf.set_font("Helvetica", "", 10)
            pdf.multi_cell(0, 6, t(v), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    with pdf.table(col_widths=(25, 85, 20, 25, 25), text_align=("LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT"),
                   line_height=5.5) as tab:
        pdf.set_font("Helvetica", "", 9)
        cab = tab.row()
        for c in ("Marca", "Descrição", "Qtd.", "Peso un. (kg)", "Peso (kg)"):
            cab.cell(c)
        for i in r.itens:
            l = tab.row()
            l.cell(t(i.peca.marca))
            l.cell(t(i.peca.descricao))
            l.cell(str(i.quantidade))
            l.cell(t(fmt_qtd(i.peca.peso_kg)) if i.peca.peso_kg else "-")
            l.cell(t(fmt_qtd(Decimal(i.peca.peso_kg) * i.quantidade)) if i.peca.peso_kg else "-")
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 6, t(f"Total: {sum(i.quantidade for i in r.itens)} peça(s) · {fmt_qtd(peso_romaneio(r))} kg"),
             new_x="LMARGIN", new_y="NEXT")
    pdf.ln(10)
    pdf.set_font("Helvetica", "", 10)
    if r.status == "entregue" and r.assinatura:
        pdf.cell(0, 6, t(f"Recebido por {r.recebido_nome} em {(r.recebido_em - timedelta(hours=3)):%d/%m/%Y %H:%M}"),
                 new_x="LMARGIN", new_y="NEXT")
        try:
            pdf.image(io.BytesIO(r.assinatura), w=70)
        except Exception:
            pass
    else:
        for rot in ("Recebido por (nome legível)", "Data e hora", "Assinatura"):
            pdf.ln(8)
            pdf.cell(110, 0, "", border="T", new_x="LMARGIN", new_y="NEXT")
            pdf.cell(0, 5, t(rot), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def romaneios(o):
    from erp.models import Romaneio
    return (Romaneio.query.filter_by(os_id=o.id).options(db.selectinload(Romaneio.itens))
            .order_by(Romaneio.numero.desc()).all())
