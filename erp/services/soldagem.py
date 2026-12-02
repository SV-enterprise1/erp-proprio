"""Qualificação de soldagem: EPS (procedimento), RQS de cada soldador com validade e o registro de quem soldou cada
junta/peça da OS, que vai para o data book.

A qualificação vale enquanto o soldador usa o processo: sem soldar nele por `continuidade_meses` (6, como na
ASME IX e na AWS D1.1), perde. Cada solda registrada numa OS renova essa continuidade. Se o certificado tiver data
limite, vale até ela também."""
import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from erp.models import (CertificadoMaterial, Colaborador, ConsumivelSolda, ProcedimentoSolda, Produto,
                        QualificacaoSoldador, RegistroEstufa, SoldaOS, agora_utc, db)
from erp.util import hoje

PROCESSOS = {"SMAW": "Eletrodo revestido (SMAW)", "GMAW": "MIG/MAG (GMAW)", "FCAW": "Arame tubular (FCAW)",
             "GTAW": "TIG (GTAW)", "SAW": "Arco submerso (SAW)", "OFW": "Oxigás (OFW)"}
NORMAS = ["AWS D1.1", "ASME IX", "Petrobras N-2301", "NBR 16719", "ISO 9606-1"]
ANTECEDENCIA = 30
MAX_ARQUIVO = 8 * 1024 * 1024


class ErroSoldagem(Exception):
    pass


def _txt(v, n):
    return " ".join((v or "").split())[:n]


def _mais_meses(d, meses):
    m = d.month - 1 + meses
    ano, mes = d.year + m // 12, m % 12 + 1
    return date(ano, mes, min(d.day, calendar.monthrange(ano, mes)[1]))


def _int(v, nome):
    if v in (None, ""):
        return None
    try:
        n = int(str(v).strip())
    except ValueError:
        raise ErroSoldagem(f"{nome}: use um número inteiro.")
    if n < 1:
        raise ErroSoldagem(f"{nome}: número inválido.")
    return n


def _arquivo(obj, arquivo):
    if not arquivo or not arquivo[1]:
        return
    from erp.services.anexos import TIPOS
    nome = arquivo[0].rsplit("/", 1)[-1][:160]
    ext = ("." + nome.rsplit(".", 1)[-1].lower()) if "." in nome else ""
    if ext not in (".pdf", ".jpg", ".jpeg", ".png"):
        raise ErroSoldagem("Documento: envie PDF ou foto (JPG, PNG).")
    if len(arquivo[1]) > MAX_ARQUIVO:
        raise ErroSoldagem("Documento passa de 8 MB.")
    obj.arquivo_nome, obj.arquivo_mime, obj.arquivo = nome, TIPOS[ext], arquivo[1]


def _processo(p):
    p = (p or "").strip().upper()
    if p not in PROCESSOS:
        raise ErroSoldagem("Escolha o processo de soldagem.")
    return p


# ---------- cadastro ----------
def salvar_eps(f, arquivo=None, eps=None):
    codigo = _txt(f.get("codigo"), 40)
    if not codigo:
        raise ErroSoldagem("Informe o código da EPS (ex.: EPS-001).")
    outra = ProcedimentoSolda.query.filter(db.func.lower(ProcedimentoSolda.codigo) == codigo.lower()).first()
    if outra and outra is not eps:
        raise ErroSoldagem(f"Já existe a EPS {outra.codigo}.")
    eps = eps or ProcedimentoSolda()
    eps.codigo, eps.processo = codigo, _processo(f.get("processo"))
    eps.norma, eps.material = _txt(f.get("norma"), 60), _txt(f.get("material"), 120)
    eps.posicoes, eps.espessura = _txt(f.get("posicoes"), 60), _txt(f.get("espessura"), 60)
    eps.consumivel = _txt(f.get("consumivel"), 120)
    _arquivo(eps, arquivo)
    db.session.add(eps)
    db.session.flush()
    return eps


def registrar_qualificacao(c, f, realizado_em, valido_ate=None, arquivo=None):
    if not realizado_em:
        raise ErroSoldagem("Informe a data do teste de qualificação.")
    if realizado_em > hoje():
        raise ErroSoldagem("A data do teste está no futuro.")
    if valido_ate and valido_ate < realizado_em:
        raise ErroSoldagem("A data limite está antes do teste.")
    eps = None
    if f.get("procedimento"):
        eps = ProcedimentoSolda.query.filter_by(id=int(f.get("procedimento"))).first()
        if eps is None:
            raise ErroSoldagem("EPS não encontrada.")
    processo = _processo(f.get("processo") or (eps.processo if eps else ""))
    cont = f.get("continuidade_meses")
    q = QualificacaoSoldador(colaborador_id=c.id, procedimento_id=eps.id if eps else None, processo=processo,
                             numero=_txt(f.get("numero"), 40), norma=_txt(f.get("norma") or (eps.norma if eps else ""), 60),
                             posicoes=_txt(f.get("posicoes"), 60), espessura=_txt(f.get("espessura"), 60),
                             realizado_em=realizado_em,
                             continuidade_meses=6 if cont is None else _int(cont, "Continuidade (meses)"),
                             valido_ate=valido_ate, entidade=_txt(f.get("entidade"), 120))
    _arquivo(q, arquivo)
    db.session.add(q)
    db.session.flush()
    return q


# ---------- validade ----------
def ultimo_uso(colaborador_id, processo, ate=None):
    q = db.session.query(db.func.max(SoldaOS.data)).filter(SoldaOS.colaborador_id == colaborador_id,
                                                          SoldaOS.processo == processo)
    if ate:
        q = q.filter(SoldaOS.data <= ate)
    return q.scalar()


def vence_em(q, uso=None):
    """Até quando vale (None = não vence)."""
    datas = []
    if q.continuidade_meses:
        base = max(q.realizado_em, uso) if uso else q.realizado_em
        datas.append(_mais_meses(base, q.continuidade_meses))
    if q.valido_ate:
        datas.append(q.valido_ate)
    return min(datas) if datas else None


def situacao(q, d=None, uso=None):
    d = d or hoje()
    if uso is None:
        uso = ultimo_uso(q.colaborador_id, q.processo)
    v = vence_em(q, uso)
    if not q.ativa:
        sit = "inativa"
    elif v is None or v > d + timedelta(days=ANTECEDENCIA):
        sit = "ok"
    else:
        sit = "vencendo" if v >= d else "vencida"
    return {"q": q, "vence": v, "uso": uso, "situacao": sit}


def valida_em(colaborador_id, processo, d):
    """A qualificação ativa do soldador no processo que vale na data `d` (a de validade mais longa), ou None."""
    uso = ultimo_uso(colaborador_id, processo, d)
    melhor = None
    for q in QualificacaoSoldador.query.filter_by(colaborador_id=colaborador_id, processo=processo, ativa=True).all():
        if q.realizado_em > d:
            continue
        v = vence_em(q, uso)
        if v is None or v >= d:
            if melhor is None or (melhor[1] is not None and (v is None or v > melhor[1])):
                melhor = (q, v)
    return melhor[0] if melhor else None


def soldadores(d=None):
    """Colaboradores com qualificação, e a situação de cada uma (a mais recente por processo primeiro)."""
    d = d or hoje()
    usos = {(c, p): u for c, p, u in db.session.query(SoldaOS.colaborador_id, SoldaOS.processo,
                                                      db.func.max(SoldaOS.data))
            .group_by(SoldaOS.colaborador_id, SoldaOS.processo).all()}
    por = {}
    for q in (QualificacaoSoldador.query.options(db.selectinload(QualificacaoSoldador.colaborador),
                                                 db.selectinload(QualificacaoSoldador.procedimento))
              .order_by(QualificacaoSoldador.realizado_em.desc()).all()):
        por.setdefault(q.colaborador, []).append(situacao(q, d, usos.get((q.colaborador_id, q.processo))))
    linhas = []
    for c, quals in sorted(por.items(), key=lambda x: x[0].nome):
        validos = sorted({x["q"].processo for x in quals if x["situacao"] in ("ok", "vencendo")})
        linhas.append({"c": c, "quals": quals, "processos": validos})
    return linhas


def _melhor(quals, processo):
    """Das qualificações ativas no processo, a que vale por mais tempo."""
    ativas = [x for x in quals if x["q"].processo == processo and x["situacao"] != "inativa"]
    return max(ativas, key=lambda x: x["vence"] or date.max) if ativas else None


def alertas(d=None):
    d = d or hoje()
    saida = []
    for l in soldadores(d):
        for p in sorted({x["q"].processo for x in l["quals"]}):
            x = _melhor(l["quals"], p)
            if x is None or x["situacao"] == "ok":
                continue
            pela_continuidade = bool(x["q"].continuidade_meses) and x["vence"] != x["q"].valido_ate
            saida.append({"c": l["c"], "grave": x["situacao"] == "vencida",
                          "texto": f"{p}: " + ("venceu" if x["situacao"] == "vencida" else "vence")
                                   + f" em {x['vence']:%d/%m/%Y}" + (" (sem soldar no processo)" if pela_continuidade
                                                                      else "")})
    saida.sort(key=lambda a: (not a["grave"], a["c"].nome))
    return saida


def texto_aviso(d=None):
    a = [x for x in alertas(d) if x["c"].ativo]
    if not a:
        return "", ""
    graves = [x for x in a if x["grave"]]
    titulo = f"Soldadores: {len(graves)} qualificação(ões) vencida(s)" if graves else f"Soldadores: {len(a)} vencendo"
    return titulo, "; ".join(f"{x['c'].nome} - {x['texto']}" for x in a[:6]) + ("…" if len(a) > 6 else "")


# ---------- soldas da OS ----------
# ---------- consumíveis e estufa ----------
TIPOS_CONSUMIVEL = {"eletrodo": "Eletrodo revestido", "arame": "Arame (MIG/MAG ou tubular)", "vareta": "Vareta (TIG)",
                    "fluxo": "Fluxo (arco submerso)"}
# sugestões comuns (confira sempre a recomendação do fabricante na embalagem)
SUGESTOES = {"Eletrodo básico (E7018, E7016)": "secagem 300 a 400 °C por 1 h; manutenção a 100–150 °C",
             "Fluxo de arco submerso": "secagem 250 a 350 °C por 1 h",
             "Eletrodo rutílico (E6013) e arames": "sem secagem: guardar em local seco"}


def _num(v, nome, inteiro=False):
    if v in (None, ""):
        return None
    try:
        n = Decimal(str(v).strip().replace(",", "."))
    except InvalidOperation:
        raise ErroSoldagem(f"{nome}: número inválido.")
    if n < 0 or n > 1000:
        raise ErroSoldagem(f"{nome}: número fora do esperado.")
    return int(n) if inteiro else n.quantize(Decimal("0.1"))


def salvar_consumivel(f, c=None):
    p = Produto.query.filter_by(id=int(f.get("produto") or 0)).first() if not c else c.produto
    if p is None:
        raise ErroSoldagem("Escolha o material do estoque (cadastre o eletrodo ou arame em Produtos antes).")
    if not c:
        if ConsumivelSolda.query.filter_by(produto_id=p.id).first():
            raise ErroSoldagem(f"{p.nome} já é um consumível.")
        c = ConsumivelSolda(produto_id=p.id)
    tipo = f.get("tipo")
    if tipo not in TIPOS_CONSUMIVEL:
        raise ErroSoldagem("Escolha o tipo do consumível.")
    c.tipo, c.classe = tipo, _txt(f.get("classe"), 40)
    c.processo = _processo(f.get("processo")) if f.get("processo") else ""
    c.secagem = bool(f.get("secagem"))
    c.secagem_min, c.secagem_max = _num(f.get("secagem_min"), "Secagem mínima", True), _num(f.get("secagem_max"), "Secagem máxima", True)
    c.secagem_horas = _num(f.get("secagem_horas"), "Tempo de secagem")
    c.validade_dias = _num(f.get("validade_dias"), "Validade da secagem", True) or 7
    if c.secagem:
        if not c.secagem_min or not c.secagem_max or not c.secagem_horas:
            raise ErroSoldagem("Com secagem: informe a faixa de temperatura e o tempo (veja a embalagem).")
        if c.secagem_min > c.secagem_max:
            raise ErroSoldagem("A temperatura mínima está acima da máxima.")
    db.session.add(c)
    db.session.flush()
    return c


def lotes(c):
    """Lotes (certificados) do material do consumível, os mais novos primeiro."""
    return (CertificadoMaterial.query.filter_by(produto_id=c.produto_id)
            .order_by(CertificadoMaterial.id.desc()).limit(30).all())


def _lote(c, lote_id):
    if not lote_id:
        return None
    lt = CertificadoMaterial.query.filter_by(id=int(lote_id)).first()
    if lt is None or lt.produto_id != c.produto_id:
        raise ErroSoldagem(f"Esse lote não é de {c.produto.nome}.")
    return lt


def registrar_estufa(f, quando=None, autor=""):
    c = ConsumivelSolda.query.filter_by(id=int(f.get("consumivel") or 0)).first()
    if c is None:
        raise ErroSoldagem("Escolha o consumível.")
    tipo = f.get("tipo") if f.get("tipo") in ("secagem", "manutencao") else None
    if tipo is None:
        raise ErroSoldagem("Escolha: secagem ou conferência da estufa de manutenção.")
    t = _num(f.get("temperatura"), "Temperatura", True)
    if t is None:
        raise ErroSoldagem("Informe a temperatura lida na estufa (°C).")
    horas = _num(f.get("horas"), "Tempo (horas)")
    quando = quando or agora_utc()
    if quando > agora_utc() + timedelta(minutes=5):
        raise ErroSoldagem("A data do registro está no futuro.")
    if tipo == "secagem":
        if not horas:
            raise ErroSoldagem("Na secagem, informe quanto tempo o consumível ficou na estufa.")
        ok = (not c.secagem) or (c.secagem_min <= t <= c.secagem_max and horas >= c.secagem_horas)
    else:
        ok = t >= 100 if c.secagem else True
    lt = _lote(c, f.get("lote"))
    r = RegistroEstufa(quando=quando, tipo=tipo, consumivel_id=c.id, lote_id=lt.id if lt else None,
                       estufa=_txt(f.get("estufa"), 60), temperatura=t, horas=horas,
                       dentro_faixa=ok, responsavel=_txt(f.get("responsavel") or autor, 120), obs=_txt(f.get("obs"), 300))
    db.session.add(r)
    db.session.flush()
    return r


def faixa(c):
    if not c.secagem:
        return "sem secagem"
    return f"{c.secagem_min}–{c.secagem_max} °C por {c.secagem_horas:f} h, vale {c.validade_dias} dia(s)"


def secagem_valida(c, lote, d):
    """A secagem dentro da faixa que libera o consumível (o lote, se informado) para soldar no dia `d`."""
    fim = datetime.combine(d + timedelta(days=1), datetime.min.time()) + timedelta(hours=3)  # fim do dia em Brasília
    ini = fim - timedelta(days=(c.validade_dias or 7) + 1)
    q = RegistroEstufa.query.filter(RegistroEstufa.consumivel_id == c.id, RegistroEstufa.tipo == "secagem",
                                    RegistroEstufa.dentro_faixa.is_(True), RegistroEstufa.quando >= ini,
                                    RegistroEstufa.quando < fim)
    if lote is not None:
        q = q.filter(RegistroEstufa.lote_id == lote.id)
    return q.order_by(RegistroEstufa.quando.desc()).first()


def estufa_recente(limite=40):
    return (RegistroEstufa.query.options(db.selectinload(RegistroEstufa.consumivel).selectinload(ConsumivelSolda.produto),
                                         db.selectinload(RegistroEstufa.lote))
            .order_by(RegistroEstufa.quando.desc()).limit(limite).all())


def registrar_solda(o, colaborador_id, processo, junta, d=None, procedimento_id=None, obs="", autor="",
                    consumivel_id=None, lote_id=None):
    from erp.services import almox
    junta = _txt(junta, 200)
    if not junta:
        raise ErroSoldagem("Informe a junta ou a peça soldada (ex.: J-01, viga V3, base da coluna).")
    d = d or hoje()
    if d > hoje():
        raise ErroSoldagem("A data da solda está no futuro.")
    c = Colaborador.query.filter_by(id=colaborador_id).first() if colaborador_id else None
    if c is None:
        raise ErroSoldagem("Escolha o soldador.")
    eps = ProcedimentoSolda.query.filter_by(id=procedimento_id).first() if procedimento_id else None
    if procedimento_id and eps is None:
        raise ErroSoldagem("EPS não encontrada.")
    processo = _processo(processo or (eps.processo if eps else ""))
    if eps and eps.processo != processo:
        raise ErroSoldagem(f"A EPS {eps.codigo} é de {eps.processo}, não de {processo}.")
    q = valida_em(c.id, processo, d)
    if q is None:
        raise ErroSoldagem(f"{c.nome} não tem qualificação válida em {processo} em {d:%d/%m/%Y}. "
                           "Registre a qualificação (RQS) em Soldagem ou escolha outro soldador.")
    cons = lt = sec = None
    if consumivel_id:
        cons = ConsumivelSolda.query.filter_by(id=consumivel_id, ativo=True).first()
        if cons is None:
            raise ErroSoldagem("Consumível não encontrado.")
        if cons.processo and cons.processo != processo:
            raise ErroSoldagem(f"{cons.produto.nome} é para {cons.processo}, não para {processo}.")
        lt = _lote(cons, lote_id)
        if cons.secagem:
            sec = secagem_valida(cons, lt, d)
            if sec is None:
                raise ErroSoldagem(
                    f"{cons.produto.nome}" + (f" lote {lt.corrida}" if lt else "") + " não tem secagem dentro da "
                    f"faixa ({faixa(cons)}) registrada na estufa até {d:%d/%m/%Y}. Registre a secagem em Soldagem.")
    elif lote_id:
        raise ErroSoldagem("Escolha o consumível do lote.")
    s = SoldaOS(os_id=o.id, colaborador_id=c.id, qualificacao_id=q.id, procedimento_id=eps.id if eps else None,
                processo=processo, data=d, junta=junta, obs=_txt(obs, 300), autor=(autor or "")[:120],
                consumivel_id=cons.id if cons else None, lote_id=lt.id if lt else None, secagem_id=sec.id if sec else None)
    db.session.add(s)
    db.session.flush()
    almox.registrar(o, "qualidade", f"Solda {junta}: {c.nome}" + (f" ({c.sinete})" if c.sinete else "")
                    + f", {processo}" + (f", {eps.codigo}" if eps else "")
                    + (f", {cons.produto.nome}" + (f" lote {lt.corrida}" if lt else "") if cons else ""), autor)
    return s


def da_os(o):
    return (SoldaOS.query.filter_by(os_id=o.id)
            .options(db.selectinload(SoldaOS.colaborador), db.selectinload(SoldaOS.qualificacao),
                     db.selectinload(SoldaOS.procedimento), db.selectinload(SoldaOS.lote),
                     db.selectinload(SoldaOS.secagem),
                     db.selectinload(SoldaOS.consumivel).selectinload(ConsumivelSolda.produto))
            .order_by(SoldaOS.data, SoldaOS.id).all())


def opcoes_os(d=None):
    """Para o formulário da OS: soldadores com algum processo válido hoje."""
    return [l for l in soldadores(d) if l["processos"] and l["c"].ativo]


def consumiveis(ativos=True):
    q = ConsumivelSolda.query.options(db.selectinload(ConsumivelSolda.produto))
    if ativos:
        q = q.filter(ConsumivelSolda.ativo.is_(True))
    return sorted(q.all(), key=lambda c: c.produto.nome)
