"""Documentos da empresa com validade (alvará, AVCB, certidões negativas, seguros, licenças) e as ferramentas
entregues aos técnicos (cautela), com assinatura na retirada e o estado na devolução."""
import io
from datetime import timedelta

from erp.models import CautelaFerramenta, DocumentoEmpresa, Ferramenta, OrdemServico, agora_utc, db
from erp.util import hoje

TIPOS = {"alvara": "Alvará de funcionamento", "avcb": "AVCB (Corpo de Bombeiros)",
         "cnd_federal": "CND Federal (Receita e PGFN)", "cnd_estadual": "CND Estadual",
         "cnd_municipal": "CND Municipal", "crf_fgts": "CRF do FGTS (Caixa)", "cndt": "CNDT (Justiça do Trabalho)",
         "crea": "Registro no CREA", "licenca": "Licença ambiental", "seguro": "Seguro", "contrato": "Contrato",
         "outro": "Outro"}
VALIDADE_DIAS = {"cnd_federal": 180, "crf_fgts": 30, "cndt": 180}  # sugestão quando não vem a data
AVISAR = 30
ESTADOS = {"ok": "Em bom estado", "danificada": "Danificada (vai para manutenção)", "perdida": "Perdida / não voltou"}
SITUACOES = {"disponivel": "Disponível", "emprestada": "Com técnico", "manutencao": "Em manutenção",
             "baixada": "Baixada"}


class ErroDocumento(Exception):
    pass


def _txt(v, n):
    return " ".join((v or "").split())[:n]


# ---------- documentos da empresa ----------
def salvar(f, emitido_em=None, vence_em=None, arquivo=None, autor=""):
    """Novo documento; o anterior com o mesmo nome sai da lista (renovado) e fica no histórico."""
    from erp.services.pessoas import ErroPessoas, _arquivo
    tipo = f.get("tipo")
    if tipo not in TIPOS:
        raise ErroDocumento("Escolha o tipo do documento.")
    nome = _txt(f.get("nome"), 120) or TIPOS[tipo]
    if vence_em is None and emitido_em and tipo in VALIDADE_DIAS:
        vence_em = emitido_em + timedelta(days=VALIDADE_DIAS[tipo])
    if emitido_em and vence_em and vence_em < emitido_em:
        raise ErroDocumento("O vencimento está antes da emissão.")
    x = DocumentoEmpresa(tipo=tipo, nome=nome, numero=_txt(f.get("numero"), 60), orgao=_txt(f.get("orgao"), 120),
                         emitido_em=emitido_em, vence_em=vence_em, obs=_txt(f.get("obs"), 300), autor=(autor or "")[:120])
    try:
        _arquivo(x, arquivo)
    except ErroPessoas as e:
        raise ErroDocumento(str(e))
    for antigo in DocumentoEmpresa.query.filter(DocumentoEmpresa.ativo.is_(True),
                                                db.func.lower(DocumentoEmpresa.nome) == nome.lower()).all():
        antigo.ativo = False
    db.session.add(x)
    db.session.flush()
    return x


def situacao(x, d=None):
    d = d or hoje()
    if not x.vence_em:
        return "sem_validade"
    if x.vence_em < d:
        return "vencido"
    return "vencendo" if (x.vence_em - d).days <= AVISAR else "ok"


def painel(d=None):
    d = d or hoje()
    ativos = DocumentoEmpresa.query.filter_by(ativo=True).order_by(DocumentoEmpresa.vence_em.is_(None),
                                                                   DocumentoEmpresa.vence_em).all()
    linhas = [{"x": x, "situacao": situacao(x, d)} for x in ativos]
    faltam = [nome for t, nome in TIPOS.items() if t in ("alvara", "avcb", "cnd_federal", "crf_fgts", "cndt")
              and not any(x.tipo == t for x in ativos)]
    return {"linhas": linhas, "alertas": [l for l in linhas if l["situacao"] in ("vencido", "vencendo")],
            "faltam": faltam}


def texto_aviso(d=None):
    a = painel(d)["alertas"]
    if not a:
        return "", ""
    venc = [l for l in a if l["situacao"] == "vencido"]
    titulo = f"Documentos: {len(venc)} vencido(s)" if venc else f"Documentos: {len(a)} vencendo"
    return titulo, "; ".join(f"{l['x'].nome} {'venceu' if l['situacao'] == 'vencido' else 'vence'} "
                             f"{l['x'].vence_em:%d/%m}" for l in a[:6])


# ---------- ferramentas ----------
def cadastrar_ferramenta(f):
    from erp.util import CENTAVO, numero
    nome = _txt(f.get("nome"), 120)
    if not nome:
        raise ErroDocumento("Informe o nome da ferramenta.")
    try:
        valor = numero(f.get("valor"), CENTAVO) if (f.get("valor") or "").strip() else None
    except ValueError:
        raise ErroDocumento("Valor inválido.")
    codigo = _txt(f.get("codigo"), 40)
    if codigo and Ferramenta.query.filter(db.func.lower(Ferramenta.codigo) == codigo.lower()).first():
        raise ErroDocumento(f"Já existe ferramenta com o código {codigo}.")
    x = Ferramenta(nome=nome, codigo=codigo, categoria=_txt(f.get("categoria"), 60), valor=valor,
                   obs=_txt(f.get("obs"), 300))
    db.session.add(x)
    db.session.flush()
    return x


def entregar(ferramenta, colaborador, assinatura, previsao=None, os_id=None, obs="", autor=""):
    from erp.services.portal import ErroPortal, _png
    if ferramenta.situacao != "disponivel":
        raise ErroDocumento(f"{ferramenta.nome} não está disponível ({SITUACOES[ferramenta.situacao].lower()}).")
    if not colaborador.ativo:
        raise ErroDocumento("Colaborador inativo.")
    if previsao and previsao < hoje():
        raise ErroDocumento("A previsão de devolução já passou.")
    o = OrdemServico.query.filter_by(id=os_id).first() if os_id else None
    if os_id and o is None:
        raise ErroDocumento("OS não encontrada.")
    try:
        png = _png(assinatura)
    except ErroPortal:
        raise ErroDocumento(f"{colaborador.nome} precisa assinar a retirada no quadro.")
    c = CautelaFerramenta(ferramenta_id=ferramenta.id, colaborador_id=colaborador.id, os_id=o.id if o else None,
                          previsao=previsao, assinatura=png, obs=_txt(obs, 300), autor=(autor or "")[:120])
    ferramenta.situacao = "emprestada"
    db.session.add(c)
    db.session.flush()
    return c


def devolver(c, estado, obs="", recebido_por=""):
    if c.devolvida_em:
        raise ErroDocumento("Esta ferramenta já foi devolvida.")
    if estado not in ESTADOS:
        raise ErroDocumento("Escolha o estado da ferramenta na devolução.")
    c.devolvida_em, c.estado, c.recebido_por = agora_utc(), estado, (recebido_por or "")[:120]
    if obs:
        c.obs = _txt(((c.obs + " · ") if c.obs else "") + obs, 300)
    c.ferramenta.situacao = {"ok": "disponivel", "danificada": "manutencao", "perdida": "baixada"}[estado]


def em_uso(colaborador_id=None):
    q = (CautelaFerramenta.query.filter(CautelaFerramenta.devolvida_em.is_(None))
         .options(db.selectinload(CautelaFerramenta.ferramenta), db.selectinload(CautelaFerramenta.colaborador),
                  db.selectinload(CautelaFerramenta.os)))
    if colaborador_id:
        q = q.filter(CautelaFerramenta.colaborador_id == colaborador_id)
    return q.order_by(CautelaFerramenta.retirada_em).all()


def atrasadas(d=None):
    d = d or hoje()
    return [c for c in em_uso() if c.previsao and c.previsao < d]


def termo_pdf(colaborador, empresa):
    """Termo de responsabilidade (cautela) com as ferramentas que estão com o colaborador e as assinaturas."""
    from fpdf import FPDF

    from erp.services.proposta import _empresa, _txt as t
    nome_empresa, linhas_empresa = _empresa(empresa)
    pdf = FPDF(format="A4")
    pdf.set_margins(14, 14, 14)
    pdf.set_auto_page_break(True, 14)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 7, t(nome_empresa), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8.5)
    for l in linhas_empresa:
        pdf.cell(0, 4, t(l), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 8, t("TERMO DE RESPONSABILIDADE - FERRAMENTAS (CAUTELA)"), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 6, t(f"Colaborador: {colaborador.nome}"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8)
    pdf.multi_cell(0, 4, t("Declaro ter recebido as ferramentas abaixo, em bom estado, comprometendo-me a usá-las "
                           "somente no serviço, a zelar por sua conservação e a devolvê-las quando pedido ou no "
                           "desligamento, comunicando de imediato qualquer dano ou perda."),
                   new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    with pdf.table(col_widths=(55, 22, 25, 22, 58), line_height=4.5,
                   text_align=("LEFT", "CENTER", "CENTER", "CENTER", "CENTER")) as tab:
        pdf.set_font("Helvetica", "", 8)
        cab = tab.row()
        for x in ("Ferramenta", "Código", "Retirada", "Devolver até", "Assinatura"):
            cab.cell(x)
        for c in em_uso(colaborador.id):
            r = tab.row()
            r.cell(t(c.ferramenta.nome + (f" (OS {c.os.numero})" if c.os else "")))
            r.cell(t(c.ferramenta.codigo))
            r.cell(f"{(c.retirada_em - timedelta(hours=3)):%d/%m/%Y}")
            r.cell(f"{c.previsao:%d/%m/%Y}" if c.previsao else "")
            if c.assinatura:
                r.cell(img=io.BytesIO(c.assinatura), img_fill_width=True)
            else:
                r.cell("")
    return bytes(pdf.output())
