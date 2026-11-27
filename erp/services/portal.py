"""Acompanhamento da obra pelo cliente: link sem login com a etapa, a previsão, as fotos e documentos que a equipe
marcou como "visível ao cliente" e as anotações do diário para o cliente. Na entrega, o cliente assina na tela do
celular e sai o termo de entrega em PDF (guardado nos anexos da OS e visível para ele).

Custos, valores, materiais e o restante do diário nunca aparecem no link."""
import base64
import io
import secrets
from datetime import timedelta

from erp.models import OSAnexo, OSEvento, agora_utc, db
from erp.services import almox, anexos

ETAPAS = [("projeto", "Projeto e detalhamento"), ("material", "Compra de material"), ("fabricacao", "Fabricação"),
          ("pintura", "Pintura / acabamento"), ("montagem", "Montagem na obra"), ("pronto", "Pronto para entrega"),
          ("entregue", "Entregue")]
NOMES = dict(ETAPAS)
LIMITE_ASSINATURA = 400 * 1024


class ErroPortal(Exception):
    pass


def gerar_link(o, autor=""):
    if o.interna or not o.cliente:
        raise ErroPortal("Acompanhamento é para OS de cliente: escolha o cliente na OS.")
    if o.status == "cancelada":
        raise ErroPortal("OS cancelada.")
    if not o.acomp_token:
        o.acomp_token = secrets.token_urlsafe(32)
        o.acomp_etapa = o.acomp_etapa or "projeto"
        almox.registrar(o, "cliente", "Link de acompanhamento criado para o cliente", autor)
    return o.acomp_token


def mudar_etapa(o, etapa, autor=""):
    if etapa not in NOMES:
        raise ErroPortal("Etapa inválida.")
    if etapa == "entregue" and not o.entrega_em:
        raise ErroPortal("A etapa \"Entregue\" vem com a assinatura do cliente no link (ou registre a entrega).")
    if o.acomp_etapa != etapa:
        o.acomp_etapa = etapa
        ev = almox.registrar(o, "etapa", f"Etapa: {NOMES[etapa]}", autor)
        ev.visivel_cliente = True


def anotar_para_cliente(o, texto, autor=""):
    texto = " ".join((texto or "").split())
    if not texto:
        raise ErroPortal("Escreva a anotação.")
    ev = almox.registrar(o, "anotacao", texto, autor)
    ev.visivel_cliente = True
    return ev


def achar(token):
    from erp.models import OrdemServico
    from erp.tenant import definir_empresa
    if not token or len(token) < 20:
        return None
    o = db.session.execute(db.select(OrdemServico).filter_by(acomp_token=token),
                           execution_options={"todas_empresas": True}).scalar_one_or_none()
    if o is not None:
        definir_empresa(o.empresa_id)
    return o


def publico(o):
    """O que o cliente vê."""
    feitos = [k for k, _ in ETAPAS]
    atual = o.acomp_etapa or "projeto"
    pos = feitos.index(atual) if atual in feitos else 0
    visiveis = OSAnexo.query.filter_by(os_id=o.id, visivel_cliente=True).order_by(OSAnexo.id.desc()).all()
    diario = (OSEvento.query.filter_by(os_id=o.id, visivel_cliente=True).order_by(OSEvento.quando.desc())
              .limit(50).all())
    return {"etapas": [{"chave": k, "nome": n, "feita": i < pos, "atual": i == pos} for i, (k, n) in enumerate(ETAPAS)],
            "atual": NOMES.get(atual, ""), "pct": int(pos * 100 / (len(ETAPAS) - 1)),
            "fotos": [a for a in visiveis if a.imagem], "documentos": [a for a in visiveis if not a.imagem],
            "diario": diario, "atrasada": bool(o.previsao and o.status == "aberta" and not o.entrega_em
                                              and o.previsao < (agora_utc() - timedelta(hours=3)).date())}


def _png(dataurl):
    prefixo = "data:image/png;base64,"
    if not (dataurl or "").startswith(prefixo):
        raise ErroPortal("Assine no quadro antes de confirmar.")
    try:
        bruto = base64.b64decode(dataurl[len(prefixo):], validate=True)
    except ValueError:
        raise ErroPortal("Assinatura inválida; tente de novo.")
    if len(bruto) > LIMITE_ASSINATURA or not bruto.startswith(b"\x89PNG"):
        raise ErroPortal("Assinatura inválida; tente de novo.")
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(bruto))
        img.load()
    except Exception:
        raise ErroPortal("Assinatura inválida; tente de novo.")
    fundo = Image.new("RGBA", img.size, (255, 255, 255, 255))
    img = Image.alpha_composite(fundo, img.convert("RGBA")).convert("L")
    tinta = img.point(lambda v: 255 if v < 160 else 0).getbbox()
    if not tinta or (tinta[2] - tinta[0]) < 30:
        raise ErroPortal("A assinatura ficou em branco; assine no quadro.")
    saida = io.BytesIO()
    img.crop(tinta).save(saida, "PNG", optimize=True)
    return saida.getvalue()


def assinar(o, nome, doc, obs, assinatura, ip=""):
    """O cliente recebeu a obra e assinou: guarda a assinatura, gera o termo de entrega e avisa a equipe."""
    from erp.services import avisos
    if o.entrega_em:
        raise ErroPortal("A entrega desta obra já foi assinada.")
    if o.status == "cancelada":
        raise ErroPortal("Esta OS não está mais disponível.")
    nome = " ".join((nome or "").split())[:120]
    if len(nome) < 3:
        raise ErroPortal("Informe o nome de quem está recebendo.")
    png = _png(assinatura)
    o.entrega_em, o.entrega_nome = agora_utc(), nome
    o.entrega_doc = " ".join((doc or "").split())[:40]
    o.entrega_obs = (obs or "").strip()[:2000]
    o.entrega_ip = (ip or "")[:45]
    o.entrega_assinatura = png
    o.acomp_etapa = "entregue"
    ev = almox.registrar(o, "entrega", f"Entrega assinada pelo cliente: {nome}"
                         + (f" ({o.entrega_doc})" if o.entrega_doc else "")
                         + (f". Obs.: {o.entrega_obs[:200]}" if o.entrega_obs else ""), nome)
    ev.visivel_cliente = True
    a = anexos.anexar(o, f"termo_entrega_os_{o.numero}.pdf", termo_pdf(o, png), "Termo de entrega assinado", nome)
    a.visivel_cliente = True
    avisos.avisar("entrega_assinada", f"Entrega assinada: OS {o.numero}",
                  f"{o.cliente.nome if o.cliente else ''}: recebido por {nome}."
                  + (f" Obs.: {o.entrega_obs[:120]}" if o.entrega_obs else ""), f"/os/{o.id}#acompanhamento",
                  f"entrega-{o.id}")
    return a


def termo_pdf(o, png):
    from fpdf import FPDF

    from erp.models import Empresa
    from erp.services.proposta import _cliente, _empresa, _txt
    e = db.session.get(Empresa, o.empresa_id)
    nome_empresa, linhas_empresa = _empresa(e)
    pdf = FPDF(format="A4")
    pdf.set_margins(18, 16, 18)
    pdf.add_page()
    largura = pdf.w - pdf.l_margin - pdf.r_margin
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 8, _txt(nome_empresa), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    for l in linhas_empresa:
        pdf.cell(0, 4.5, _txt(l), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 9, _txt(f"TERMO DE ENTREGA - OS {o.numero}"), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    pdf.set_font("Helvetica", "", 10)
    if o.cliente:
        linhas_cliente = _cliente(o.cliente)
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(0, 5, _txt(f"Cliente: {linhas_cliente[0]}"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 9)
        for l in linhas_cliente[1:]:
            pdf.cell(0, 4.5, _txt(l), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font("Helvetica", "", 10)
    quando = o.entrega_em - timedelta(hours=3)
    pdf.multi_cell(largura, 5.5, _txt(
        f"Declaro que recebi o serviço/fornecimento \"{o.descricao}\", referente à OS {o.numero}"
        + (f", no endereço {o.local_obra}" if o.local_obra else "")
        + f", em {quando:%d/%m/%Y} às {quando:%H:%M} (horário de Brasília)."))
    if o.entrega_obs:
        pdf.ln(2)
        pdf.multi_cell(largura, 5.5, _txt(f"Observações do cliente: {o.entrega_obs}"))
    pdf.ln(8)
    img = io.BytesIO(png)
    pdf.image(img, x=pdf.l_margin, w=70)
    pdf.set_draw_color(120)
    pdf.line(pdf.l_margin, pdf.get_y() + 1, pdf.l_margin + 90, pdf.get_y() + 1)
    pdf.ln(3)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 5, _txt(o.entrega_nome + (f" - {o.entrega_doc}" if o.entrega_doc else "")),
             new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(110)
    pdf.ln(6)
    pdf.multi_cell(largura, 4, _txt(
        f"Assinado na tela pelo link de acompanhamento em {quando:%d/%m/%Y %H:%M} (Brasília). "
        f"Endereço de internet: {o.entrega_ip or 'não informado'}."))
    return bytes(pdf.output())
