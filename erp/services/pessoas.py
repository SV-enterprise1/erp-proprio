"""Pessoas (RH): férias pelo período aquisitivo, exames ocupacionais (ASO) e os documentos de cada colaborador
(holerites, recibos de férias), que ele vê no Meu espaço.

Férias (CLT): a cada 12 meses de trabalho (período aquisitivo) o colaborador ganha 30 dias, que a empresa tem de dar
nos 12 meses seguintes (período concessivo); passou disso, paga em dobro. Pode dividir em até 3 partes, uma com pelo
menos 14 dias e as outras com pelo menos 5; não pode começar nos 2 dias antes do descanso semanal (sexta e sábado);
pode vender até 10 dias (abono); e o aviso ao colaborador é com 30 dias de antecedência."""
import calendar
import io
import re
import unicodedata
from datetime import timedelta

from erp.models import (Colaborador, DocumentoColaborador, ExameOcupacional, Ferias, db)
from erp.util import hoje

DIAS_DIREITO = 30
AVISAR_FERIAS = 60  # dias antes do fim do período concessivo
AVISAR_ASO = 30
TIPOS_ASO = {"admissional": "Admissional", "periodico": "Periódico", "retorno": "Retorno ao trabalho",
             "mudanca": "Mudança de função", "demissional": "Demissional"}
TIPOS_DOC = {"holerite": "Holerite", "ferias": "Recibo de férias", "decimo": "13º salário",
             "informe": "Informe de rendimentos", "contrato": "Contrato / aditivo", "outro": "Outro"}
MAX_ARQUIVO = 8 * 1024 * 1024


class ErroPessoas(Exception):
    pass


def _txt(v, n):
    return " ".join((v or "").split())[:n]


def _mais_meses(d, meses):
    m = d.month - 1 + meses
    ano, mes = d.year + m // 12, m % 12 + 1
    return d.replace(year=ano, month=mes, day=min(d.day, calendar.monthrange(ano, mes)[1]))


def _int(v, nome, minimo=0, maximo=10000):
    if v in (None, ""):
        return None
    try:
        n = int(str(v).strip())
    except ValueError:
        raise ErroPessoas(f"{nome}: use um número inteiro.")
    if not minimo <= n <= maximo:
        raise ErroPessoas(f"{nome}: número fora do esperado.")
    return n


def _arquivo(obj, arquivo, obrigatorio=False):
    if not arquivo or not arquivo[1]:
        if obrigatorio:
            raise ErroPessoas("Escolha o arquivo.")
        return
    from erp.services.anexos import TIPOS
    nome = arquivo[0].rsplit("/", 1)[-1][:160]
    ext = ("." + nome.rsplit(".", 1)[-1].lower()) if "." in nome else ""
    if ext not in (".pdf", ".jpg", ".jpeg", ".png"):
        raise ErroPessoas("Envie PDF ou foto (JPG, PNG).")
    if len(arquivo[1]) > MAX_ARQUIVO:
        raise ErroPessoas("Arquivo passa de 8 MB.")
    obj.arquivo_nome, obj.arquivo_mime, obj.arquivo = nome, TIPOS[ext], arquivo[1]


# ---------- férias ----------
def periodos(c, d=None):
    """Períodos aquisitivos desde a admissão, com o que foi tirado e a situação de cada um."""
    d = d or hoje()
    if not c.admitido_em:
        return []
    gozos = {}
    for f in Ferias.query.filter_by(colaborador_id=c.id).order_by(Ferias.inicio).all():
        gozos.setdefault(f.aquisitivo_inicio, []).append(f)
    saida, n = [], 0
    while True:
        ini = _mais_meses(c.admitido_em, 12 * n)
        if ini > d:
            break
        fim = _mais_meses(c.admitido_em, 12 * (n + 1)) - timedelta(days=1)
        limite = _mais_meses(c.admitido_em, 12 * (n + 2)) - timedelta(days=1)  # fim do concessivo
        lista = gozos.get(ini, [])
        usados = sum(f.dias + f.abono_dias for f in lista)
        saldo = max(DIAS_DIREITO - usados, 0)
        if fim >= d:
            sit = "aquisicao"
        elif saldo == 0:
            sit = "quitado"
        elif d > limite:
            sit = "vencida"
        elif (limite - d).days <= AVISAR_FERIAS:
            sit = "vencendo"
        else:
            sit = "a_tirar"
        saida.append({"inicio": ini, "fim": fim, "limite": limite, "ferias": lista, "usados": usados, "saldo": saldo,
                      "situacao": sit, "n": n + 1})
        n += 1
    return saida


def registrar_ferias(c, aquisitivo_inicio, inicio, dias, abono=0, obs="", autor="", d=None):
    """Registra as férias, confere as regras da CLT e marca a ausência na agenda (sai da capacidade).
    Devolve (férias, avisos) — avisos que não impedem (ex.: menos de 30 dias de antecedência)."""
    from erp.services import agenda_equipe
    d = d or hoje()
    if not c.admitido_em:
        raise ErroPessoas("Informe a data de admissão do colaborador antes.")
    p = next((x for x in periodos(c, max(d, inicio or d)) if x["inicio"] == aquisitivo_inicio), None)
    if p is None:
        raise ErroPessoas("Escolha o período aquisitivo.")
    if inicio is None:
        raise ErroPessoas("Informe o primeiro dia das férias.")
    dias = _int(dias, "Dias de férias", 1, 30)
    abono = _int(abono, "Dias vendidos", 0, 10) or 0
    if not dias:
        raise ErroPessoas("Informe quantos dias de férias.")
    if inicio <= p["fim"]:
        raise ErroPessoas(f"Este período só completa em {p['fim']:%d/%m/%Y}: as férias começam depois disso.")
    if inicio.weekday() in (4, 5):
        raise ErroPessoas("Pela CLT, as férias não podem começar nos 2 dias antes do descanso semanal (sexta ou sábado).")
    if dias < 5:
        raise ErroPessoas("Cada parte das férias tem de ter pelo menos 5 dias.")
    if dias + abono > p["saldo"]:
        raise ErroPessoas(f"Sobram {p['saldo']} dia(s) neste período.")
    if abono and any(f.abono_dias for f in p["ferias"]):
        raise ErroPessoas("Os dias vendidos (abono) deste período já foram registrados.")
    partes = [f.dias for f in p["ferias"]] + [dias]
    resto = p["saldo"] - dias - abono
    if len(partes) + (1 if resto else 0) > 3:
        raise ErroPessoas("As férias podem ser divididas em no máximo 3 partes.")
    if max(partes) < 14 and resto < 14:
        raise ErroPessoas("Uma das partes das férias tem de ter pelo menos 14 dias.")
    fim = inicio + timedelta(days=dias - 1)
    for outra in Ferias.query.filter_by(colaborador_id=c.id).all():
        if inicio <= outra.inicio + timedelta(days=outra.dias - 1) and outra.inicio <= fim:
            raise ErroPessoas(f"Já há férias de {outra.inicio:%d/%m/%Y} nesses dias.")
    f = Ferias(colaborador_id=c.id, aquisitivo_inicio=aquisitivo_inicio, inicio=inicio, dias=dias, abono_dias=abono,
               obs=_txt(obs, 300), autor=(autor or "")[:120])
    db.session.add(f)
    db.session.flush()
    agenda_equipe.alocar([c.id], inicio, fim, turno="dia", local="Férias", autor=autor)
    avisos = []
    if (inicio - d).days < 30:
        avisos.append("A CLT pede o aviso de férias ao colaborador com 30 dias de antecedência.")
    if p["situacao"] == "vencida" or inicio > p["limite"]:
        avisos.append("Férias depois do fim do período concessivo: são pagas em dobro.")
    return f, avisos


def cancelar_ferias(f):
    from erp.models import AlocacaoEquipe
    fim = f.inicio + timedelta(days=f.dias - 1)
    for a in AlocacaoEquipe.query.filter(AlocacaoEquipe.colaborador_id == f.colaborador_id,
                                         AlocacaoEquipe.data >= f.inicio, AlocacaoEquipe.data <= fim,
                                         AlocacaoEquipe.os_id.is_(None), AlocacaoEquipe.local == "Férias").all():
        db.session.delete(a)
    db.session.delete(f)


def de_ferias(c, d=None):
    d = d or hoje()
    for f in Ferias.query.filter_by(colaborador_id=c.id).all():
        if f.inicio <= d <= f.inicio + timedelta(days=f.dias - 1):
            return f
    return None


# ---------- ASO ----------
def registrar_aso(c, f, data, arquivo=None):
    tipo = f.get("tipo")
    if tipo not in TIPOS_ASO:
        raise ErroPessoas("Escolha o tipo do exame.")
    if not data:
        raise ErroPessoas("Informe a data do exame.")
    if data > hoje():
        raise ErroPessoas("A data do exame está no futuro.")
    validade = _int(f.get("validade_meses"), "Próximo periódico (meses)", 1, 60)
    if tipo != "demissional" and not validade:
        validade = 12
    x = ExameOcupacional(colaborador_id=c.id, tipo=tipo, data=data, validade_meses=None if tipo == "demissional"
                         else validade, apto=f.get("apto") != "0", restricoes=_txt(f.get("restricoes"), 300),
                         clinica=_txt(f.get("clinica"), 120))
    _arquivo(x, arquivo)
    db.session.add(x)
    db.session.flush()
    return x


def situacao_aso(c, d=None):
    d = d or hoje()
    ultimo = (ExameOcupacional.query.filter(ExameOcupacional.colaborador_id == c.id,
                                            ExameOcupacional.tipo != "demissional")
              .order_by(ExameOcupacional.data.desc(), ExameOcupacional.id.desc()).first())
    if ultimo is None:
        return {"ultimo": None, "proximo": None, "situacao": "sem"}
    prox = _mais_meses(ultimo.data, ultimo.validade_meses) if ultimo.validade_meses else None
    if not ultimo.apto:
        sit = "inapto"
    elif prox is None or (prox - d).days > AVISAR_ASO:
        sit = "ok"
    else:
        sit = "vencendo" if prox >= d else "vencido"
    return {"ultimo": ultimo, "proximo": prox, "situacao": sit}


# ---------- painel e avisos ----------
def painel(d=None):
    d = d or hoje()
    linhas, alertas = [], []
    for c in Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all():
        ps = periodos(c, d)
        aso = situacao_aso(c, d)
        linhas.append({"c": c, "periodos": ps, "aso": aso, "ferias_agora": de_ferias(c, d),
                       "saldo": sum(p["saldo"] for p in ps if p["situacao"] not in ("aquisicao",))})
        for p in ps:
            if p["situacao"] in ("vencida", "vencendo"):
                alertas.append({"c": c, "grave": p["situacao"] == "vencida",
                                "texto": f"férias de {p['inicio']:%m/%Y} ({p['saldo']} dias) "
                                         + ("venceram em" if p["situacao"] == "vencida" else "vencem em")
                                         + f" {p['limite']:%d/%m/%Y}" + (" - pagar em dobro" if p["situacao"] == "vencida"
                                                                         else "")})
        if aso["situacao"] in ("vencido", "vencendo"):
            alertas.append({"c": c, "grave": aso["situacao"] == "vencido",
                            "texto": f"ASO periódico {'venceu' if aso['situacao'] == 'vencido' else 'vence'} em "
                                     f"{aso['proximo']:%d/%m/%Y}"})
        elif aso["situacao"] == "inapto":
            alertas.append({"c": c, "grave": True, "texto": "último ASO: inapto"})
        elif aso["situacao"] == "sem" and c.admitido_em:
            alertas.append({"c": c, "grave": False, "texto": "sem ASO registrado"})
    alertas.sort(key=lambda a: (not a["grave"], a["c"].nome))
    return {"linhas": linhas, "alertas": alertas}


def texto_aviso(d=None):
    a = [x for x in painel(d)["alertas"] if "sem ASO" not in x["texto"]]
    if not a:
        return "", ""
    graves = [x for x in a if x["grave"]]
    titulo = f"Pessoas: {len(graves)} vencido(s)" if graves else f"Pessoas: {len(a)} vencendo"
    return titulo, "; ".join(f"{x['c'].nome} - {x['texto']}" for x in a[:6]) + ("…" if len(a) > 6 else "")


# ---------- documentos do colaborador ----------
def _avisar_colaborador(c, titulo, texto):
    from erp.models import Usuario
    from erp.services import avisos
    if not c.usuario_id:
        return 0
    u = db.session.get(Usuario, c.usuario_id)
    if u is None or not u.ativo:
        return 0
    return avisos.para_usuarios([u], titulo, texto, "/eu", f"meus-documentos-{c.id}")


def enviar_documento(c, tipo, competencia, descricao, arquivo, autor=""):
    if tipo not in TIPOS_DOC:
        raise ErroPessoas("Escolha o tipo do documento.")
    competencia = (competencia or "").strip()[:7]
    if competencia and not re.fullmatch(r"\d{4}-\d{2}", competencia):
        raise ErroPessoas("Competência: use o mês (ex.: 2026-11).")
    x = DocumentoColaborador(colaborador_id=c.id, tipo=tipo, competencia=competencia,
                             descricao=_txt(descricao, 160), autor=(autor or "")[:120])
    _arquivo(x, arquivo, obrigatorio=True)
    db.session.add(x)
    db.session.flush()
    rotulo = TIPOS_DOC[tipo] + (f" de {competencia[5:]}/{competencia[:4]}" if competencia else "")
    _avisar_colaborador(c, f"{rotulo} disponível", "Veja no Meu espaço.")
    return x


def _chave(texto):
    t = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z]+", t))


def separar_holerites(pdf_bytes, competencia, tipo="holerite", autor=""):
    """Um PDF com os holerites de todos (como o contador costuma mandar): cada página vai para o colaborador cujo
    nome aparece nela. Devolve {"enviados": {nome: páginas}, "sem_dono": [nº das páginas]}."""
    from pypdf import PdfReader, PdfWriter
    if tipo not in TIPOS_DOC:
        raise ErroPessoas("Escolha o tipo do documento.")
    if not pdf_bytes or len(pdf_bytes) > 30 * 1024 * 1024:
        raise ErroPessoas("Envie o PDF (até 30 MB).")
    try:
        leitor = PdfReader(io.BytesIO(pdf_bytes))
        textos = [_chave(p.extract_text() or "") for p in leitor.pages]
    except Exception:
        raise ErroPessoas("Não consegui ler o PDF.")
    colabs = [(c, _chave(c.nome)) for c in Colaborador.query.filter_by(ativo=True).all() if len(_chave(c.nome)) >= 5]
    colabs.sort(key=lambda x: -len(x[1]))  # nome mais completo primeiro ("Ana Paula Souza" antes de "Ana Paula")
    por, sem_dono = {}, []
    for i, t in enumerate(textos):
        dono = next((c for c, k in colabs if re.search(rf"\b{re.escape(k)}\b", t)), None)
        if dono is None:
            sem_dono.append(i + 1)
        else:
            por.setdefault(dono, []).append(i)
    enviados = {}
    for c, paginas in por.items():
        w = PdfWriter()
        for i in paginas:
            w.add_page(leitor.pages[i])
        b = io.BytesIO()
        w.write(b)
        enviar_documento(c, tipo, competencia, "", (f"{tipo}_{competencia or 'documento'}.pdf", b.getvalue()), autor)
        enviados[c.nome] = len(paginas)
    return {"enviados": enviados, "sem_dono": sem_dono}


def colaborador_do_usuario(u):
    return Colaborador.query.filter_by(usuario_id=u.id).first()
