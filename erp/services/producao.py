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
