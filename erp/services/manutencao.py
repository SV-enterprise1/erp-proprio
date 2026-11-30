"""Máquinas e instrumentos: manutenção preventiva das máquinas e calibração dos instrumentos de medição, com
vencimento, histórico, custo (vira conta a pagar, se quiser) e aviso no celular do que vence."""
from datetime import timedelta
from decimal import Decimal

from erp.models import Equipamento, Lancamento, Manutencao, db
from erp.util import hoje

TIPOS = {"maquina": "Máquina", "instrumento": "Instrumento de medição"}
REGISTROS = {"preventiva": "Manutenção preventiva", "corretiva": "Manutenção corretiva", "calibracao": "Calibração"}
ANTECEDENCIA = 15
SUGESTOES = {"maquina": {"Máquina de solda MIG": 90, "Máquina de solda eletrodo": 180, "Serra de fita": 90,
                         "Policorte": 90, "Dobradeira": 180, "Guilhotina": 180, "Compressor": 90, "Furadeira de bancada": 180,
                         "Ponte rolante / talha": 365, "Lixadeira / esmerilhadeira": 90},
            "instrumento": {"Trena": 365, "Paquímetro": 365, "Esquadro": 365, "Nível": 365, "Medidor de camada": 365,
                            "Calibre de solda": 365, "Torquímetro": 365, "Micrômetro": 365}}


class ErroManutencao(Exception):
    pass


def _t(v, n):
    return " ".join((v or "").split())[:n]


def salvar_equipamento(e, f):
    tipo = f.get("tipo") if f.get("tipo") in TIPOS else (e.tipo if e else None)
    if not tipo:
        raise ErroManutencao("Escolha se é máquina ou instrumento.")
    nome = _t(f.get("nome"), 120)
    if not nome:
        raise ErroManutencao("Informe o nome.")
    per = (f.get("periodicidade_dias") or "").strip()
    try:
        per = int(per) if per else None
    except ValueError:
        raise ErroManutencao("Periodicidade: número de dias.")
    if per is not None and per < 1:
        raise ErroManutencao("Periodicidade: número de dias.")
    if e is None:
        e = Equipamento(tipo=tipo)
        db.session.add(e)
    e.tipo, e.nome, e.periodicidade_dias = tipo, nome, per
    for k, n in (("codigo", 40), ("modelo", 120), ("serie", 60), ("local", 60), ("faixa", 60)):
        setattr(e, k, _t(f.get(k), n))
    e.obs = (f.get("obs") or "").strip()[:2000]
    db.session.flush()
    return e


def registrar(e, tipo, data, descricao="", responsavel="", custo=None, resultado="", certificado_numero="",
              proxima=None, arquivo=None, lancar=False, autor=""):
    if tipo not in REGISTROS:
        raise ErroManutencao("Escolha o tipo do registro.")
    if tipo == "calibracao" and e.tipo != "instrumento":
        raise ErroManutencao("Calibração é para instrumento de medição.")
    if tipo == "calibracao" and resultado not in ("aprovado", "reprovado"):
        raise ErroManutencao("Informe se o instrumento foi aprovado ou reprovado na calibração.")
    data = data or hoje()
    if proxima is None and tipo != "corretiva" and e.periodicidade_dias:
        proxima = data + timedelta(days=e.periodicidade_dias)
    m = Manutencao(equipamento_id=e.id, tipo=tipo, data=data, descricao=(descricao or "").strip()[:4000],
                   responsavel=_t(responsavel, 120), custo=custo, resultado=resultado if tipo == "calibracao" else "",
                   certificado_numero=_t(certificado_numero, 60), proxima=proxima if tipo != "corretiva" else None,
                   autor=(autor or "")[:120])
    if arquivo and arquivo[1]:
        from erp.services.rastreio import LIMITE, TIPOS_ARQUIVO
        nome = arquivo[0].rsplit("/", 1)[-1][:160]
        ext = ("." + nome.rsplit(".", 1)[-1].lower()) if "." in nome else ""
        if ext not in TIPOS_ARQUIVO or len(arquivo[1]) > LIMITE:
            raise ErroManutencao("Arquivo: PDF ou foto (JPG, PNG) de até 10 MB.")
        m.arquivo_nome, m.arquivo_mime, m.arquivo = nome, TIPOS_ARQUIVO[ext], arquivo[1]
    db.session.add(m)
    if tipo == "corretiva":
        e.parado, e.parado_motivo = False, ""
    if tipo == "calibracao" and resultado == "reprovado":
        e.parado, e.parado_motivo = True, "Reprovado na calibração: não usar até ajustar ou trocar"
    if lancar and custo and Decimal(custo) > 0:
        l = Lancamento(tipo="pagar", descricao=f"{REGISTROS[tipo]}: {e.nome}"[:160], categoria="Manutenção",
                       valor=Decimal(custo), vencimento=data, observacao=_t(responsavel, 300))
        db.session.add(l)
        db.session.flush()
        m.lancamento_id = l.id
    db.session.flush()
    return m


def situacao(e, d=None):
    """{"proxima", "situacao": ok | vencendo | vencido | sem_prazo | parado, "ultima"}"""
    d = d or hoje()
    regs = (Manutencao.query.filter(Manutencao.equipamento_id == e.id, Manutencao.tipo != "corretiva")
            .order_by(Manutencao.data.desc(), Manutencao.id.desc()).all())
    ultima = regs[0] if regs else None
    proxima = ultima.proxima if ultima else None
    if e.parado:
        sit = "parado"
    elif proxima is None:
        sit = "sem_prazo" if not e.periodicidade_dias or ultima else "vencido"  # periodicidade sem registro: pendente
    elif proxima < d:
        sit = "vencido"
    elif proxima <= d + timedelta(days=ANTECEDENCIA):
        sit = "vencendo"
    else:
        sit = "ok"
    return {"proxima": proxima, "situacao": sit, "ultima": ultima}


def painel(d=None):
    d = d or hoje()
    linhas = [{"e": e, **situacao(e, d)} for e in Equipamento.query.filter_by(ativo=True)
              .order_by(Equipamento.tipo, Equipamento.nome).all()]
    alertas = [l for l in linhas if l["situacao"] in ("vencido", "vencendo", "parado")]
    alertas.sort(key=lambda l: ({"parado": 0, "vencido": 1, "vencendo": 2}[l["situacao"]], l["e"].nome))
    return {"linhas": linhas, "alertas": alertas}


def texto_aviso(d=None):
    a = painel(d)["alertas"]
    if not a:
        return "", ""
    graves = [x for x in a if x["situacao"] in ("vencido", "parado")]
    titulo = f"Máquinas e calibração: {len(graves)} vencido(s)/parado(s)" if graves else f"Máquinas e calibração: {len(a)} vencendo"
    partes = []
    for x in a[:6]:
        if x["situacao"] == "parado":
            partes.append(f"{x['e'].nome} parado")
        elif x["proxima"]:
            partes.append(f"{x['e'].nome} {'venceu' if x['situacao'] == 'vencido' else 'vence'} {x['proxima']:%d/%m}")
        else:
            partes.append(f"{x['e'].nome} sem registro")
    return titulo, "; ".join(partes) + ("…" if len(a) > 6 else "")


def instrumentos_validos(d=None):
    """Instrumentos com calibração aprovada e em dia (para o data book)."""
    d = d or hoje()
    saida = []
    for e in Equipamento.query.filter_by(ativo=True, tipo="instrumento").order_by(Equipamento.nome).all():
        cal = (Manutencao.query.filter_by(equipamento_id=e.id, tipo="calibracao")
               .order_by(Manutencao.data.desc(), Manutencao.id.desc()).first())
        if cal and cal.resultado == "aprovado" and (cal.proxima is None or cal.proxima >= d) and not e.parado:
            saida.append({"e": e, "cal": cal})
    return saida
