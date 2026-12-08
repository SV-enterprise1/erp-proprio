"""Despesas de campo dos técnicos (combustível, alimentação, hospedagem, pedágio...): o técnico manda a foto do recibo
pelo celular (a IA lê valor, data e estabelecimento), o financeiro aprova e vira conta a pagar (o reembolso) e custo
da OS, quando ligada a uma.

O reembolso de despesa de OS entra no contas a pagar com a categoria CAT_OBRA, que o DRE mensal não soma nas
despesas da empresa: o valor já está no custo da OS (senão contaria duas vezes)."""
import base64
import json
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from erp.models import Colaborador, Despesa, Lancamento, OrdemServico, OSCusto, agora_utc, db
from erp.util import CENTAVO, hoje

CATEGORIAS = {"combustivel": "Combustível", "alimentacao": "Alimentação", "hospedagem": "Hospedagem",
              "pedagio": "Pedágio e estacionamento", "transporte": "Transporte (ônibus, app)",
              "material": "Material comprado na obra", "outro": "Outro"}
CAT_OBRA = "Despesas de obra (reembolso)"
CAT_GERAL = "Despesas de viagem (reembolso)"
LIMITE = 10 * 1024 * 1024
POR_DIA = 30  # recibos por colaborador em 24 h (cada um pode chamar a IA, que custa)
SISTEMA = """Você lê recibos e cupons fiscais de despesas de técnicos de uma metalúrgica brasileira em serviço externo \
(posto de combustível, restaurante, hotel, pedágio, loja de material). Extraia exatamente o que está no documento, \
sem inventar: o valor total pago (em reais, ponto decimal), a data (AAAA-MM-DD), o nome do estabelecimento e a \
categoria mais adequada. Se não conseguir ler um campo, devolva vazio (ou 0 no valor)."""


class ErroDespesa(Exception):
    pass


def _formato():
    return {"type": "object", "additionalProperties": False,
            "required": ["valor", "data", "estabelecimento", "categoria", "descricao"],
            "properties": {"valor": {"type": "number"}, "data": {"type": "string"},
                           "estabelecimento": {"type": "string"},
                           "categoria": {"type": "string", "enum": list(CATEGORIAS)},
                           "descricao": {"type": "string"}}}


def ler_recibo(conteudo, mime):
    """A IA lê o recibo. Devolve {"valor", "data", "estabelecimento", "categoria", "descricao"} ou levanta ErroIA."""
    from erp.services import correspondencia
    dados64 = base64.b64encode(conteudo).decode()
    bloco = ({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": dados64}}
             if mime == "application/pdf" else
             {"type": "image", "source": {"type": "base64", "media_type": mime, "data": dados64}})
    r = correspondencia.chamar(SISTEMA, [{"role": "user", "content": [bloco, {"type": "text", "text": "Leia este recibo."}]}],
                               max_tokens=800, timeout=60.0,
                               output_config={"format": {"type": "json_schema", "schema": _formato()}})
    try:
        return json.loads("".join(b.text for b in r.content if b.type == "text"))
    except ValueError:
        raise correspondencia.ErroIA("A IA devolveu a leitura em formato inesperado.")


def _valor(v):
    from erp.util import numero
    if v in (None, ""):
        return None
    try:
        n = numero(v, CENTAVO)
    except (ValueError, InvalidOperation):
        raise ErroDespesa("Valor inválido.")
    if n <= 0 or n > 100000:
        raise ErroDespesa("Valor fora do esperado.")
    return n


def _data(v):
    try:
        return date.fromisoformat((v or "")[:10])
    except ValueError:
        return None


def lancar(c, f, arquivo, autor=""):
    """Nova despesa (pendente). arquivo = (nome, bytes) da foto ou PDF do recibo. Campos vazios: a IA preenche."""
    from erp.services import correspondencia
    from erp.services.anexos import TIPOS, _reduzir_foto
    if not arquivo or not arquivo[1]:
        raise ErroDespesa("Tire a foto do recibo (ou mande o PDF).")
    ontem = agora_utc() - timedelta(days=1)
    if Despesa.query.filter(Despesa.colaborador_id == c.id, Despesa.criado_em >= ontem).count() >= POR_DIA:
        raise ErroDespesa(f"Limite de {POR_DIA} recibos em 24 horas para {c.nome}. Se for mesmo preciso, fale com o "
                          "financeiro.")
    nome = arquivo[0].rsplit("/", 1)[-1][:160]
    ext = ("." + nome.rsplit(".", 1)[-1].lower()) if "." in nome else ""
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".pdf"):
        raise ErroDespesa("Recibo: envie foto (JPG, PNG) ou PDF.")
    conteudo, mime = arquivo[1], TIPOS[ext]
    if len(conteudo) > LIMITE:
        raise ErroDespesa("Arquivo passa de 10 MB.")
    if mime.startswith("image/"):
        conteudo, mime, _ = _reduzir_foto(conteudo, mime)
    o = None
    if f.get("os"):
        o = OrdemServico.query.filter_by(id=int(f.get("os"))).first()
        if o is None:
            raise ErroDespesa("OS não encontrada.")
    valor, d = _valor(f.get("valor")), _data(f.get("data"))
    categoria = f.get("categoria") if f.get("categoria") in CATEGORIAS else ""
    estab, descricao, lido = (f.get("estabelecimento") or "").strip()[:120], (f.get("descricao") or "").strip()[:300], False
    if (valor is None or not categoria or not estab) and correspondencia.ia_ligada():
        try:
            ia = ler_recibo(conteudo, mime)
            lido = True
            if valor is None and ia.get("valor"):
                valor = _valor(ia["valor"])
            d = d or _data(ia.get("data"))
            categoria = categoria or (ia.get("categoria") if ia.get("categoria") in CATEGORIAS else "")
            estab = estab or (ia.get("estabelecimento") or "")[:120]
            descricao = descricao or (ia.get("descricao") or "")[:300]
        except (correspondencia.ErroIA, ErroDespesa):
            pass  # sem a leitura, valem os campos digitados
    if valor is None:
        raise ErroDespesa("Informe o valor (a leitura automática do recibo não conseguiu).")
    d = d or hoje()
    if d > hoje() or d < hoje() - timedelta(days=120):
        raise ErroDespesa("A data do recibo está fora do esperado (no futuro ou há mais de 4 meses).")
    repetida = (Despesa.query.filter(Despesa.colaborador_id == c.id, Despesa.data == d, Despesa.valor == valor,
                                     Despesa.status != "recusada").first())
    if repetida:
        raise ErroDespesa(f"Já há uma despesa de {c.nome} de R$ {valor} em {d:%d/%m/%Y}: parece repetida.")
    x = Despesa(colaborador_id=c.id, os_id=o.id if o else None, data=d, categoria=categoria or "outro", valor=valor,
                estabelecimento=estab, descricao=descricao, arquivo_nome=nome, arquivo_mime=mime, arquivo=conteudo,
                lido_ia=lido, autor=(autor or "")[:120])
    db.session.add(x)
    db.session.flush()
    from erp.services import avisos
    avisos.avisar("despesa", f"Despesa para aprovar: {c.nome}",
                  f"{CATEGORIAS[x.categoria]} R$ {x.valor}" + (f" · OS {o.numero}" if o else ""), "/despesas",
                  f"despesa-{x.id}")
    return x


def editar(x, f):
    if x.status != "pendente":
        raise ErroDespesa("Só dá para corrigir despesa ainda não decidida.")
    v = _valor(f.get("valor"))
    if v is not None:
        x.valor = v
    d = _data(f.get("data"))
    if d:
        x.data = d
    if f.get("categoria") in CATEGORIAS:
        x.categoria = f["categoria"]
    if "estabelecimento" in f:
        x.estabelecimento = (f.get("estabelecimento") or "").strip()[:120]


def aprovar(x, quem, vencimento=None):
    """Vira conta a pagar (o reembolso ao colaborador) e custo da OS."""
    if x.status != "pendente":
        raise ErroDespesa("Esta despesa já foi decidida.")
    rotulo = f"{CATEGORIAS[x.categoria]}{(' · ' + x.estabelecimento) if x.estabelecimento else ''}"
    l = Lancamento(tipo="pagar", descricao=f"Reembolso {x.colaborador.nome}: {rotulo}"[:200], valor=x.valor,
                   vencimento=vencimento or hoje(), categoria=CAT_OBRA if x.os_id else CAT_GERAL)
    db.session.add(l)
    db.session.flush()
    x.lancamento_id = l.id
    if x.os_id:
        custo = OSCusto(os_id=x.os_id, grupo="outros", data=x.data, descricao=f"Despesa de campo: {rotulo}"[:200],
                        colaborador=x.colaborador.nome[:120], quantidade=1, valor_unitario=x.valor, autor=quem[:120])
        db.session.add(custo)
        db.session.flush()
        x.custo_id = custo.id
    x.status, x.decidido_por, x.decidido_em = "aprovada", (quem or "")[:120], agora_utc()
    _avisar_colaborador(x, f"Despesa aprovada: R$ {x.valor}", f"{rotulo}. O reembolso está no financeiro.")


def recusar(x, motivo, quem):
    if x.status != "pendente":
        raise ErroDespesa("Esta despesa já foi decidida.")
    motivo = " ".join((motivo or "").split())[:300]
    if len(motivo) < 3:
        raise ErroDespesa("Diga o motivo da recusa (o técnico recebe).")
    x.status, x.motivo, x.decidido_por, x.decidido_em = "recusada", motivo, (quem or "")[:120], agora_utc()
    _avisar_colaborador(x, f"Despesa recusada: R$ {x.valor}", motivo)


def desfazer(x):
    """Volta para pendente (apaga a conta e o custo), se o reembolso ainda não foi pago."""
    if x.status == "pendente":
        raise ErroDespesa("A despesa já está pendente.")
    if x.status == "aprovada":
        l = db.session.get(Lancamento, x.lancamento_id) if x.lancamento_id else None
        if l is not None and l.pago_em:
            raise ErroDespesa("O reembolso já foi pago: estorne no financeiro antes.")
        if l is not None:
            db.session.delete(l)
        c = db.session.get(OSCusto, x.custo_id) if x.custo_id else None
        if c is not None:
            db.session.delete(c)
    x.status, x.motivo, x.lancamento_id, x.custo_id, x.decidido_por, x.decidido_em = "pendente", "", None, None, "", None


def _avisar_colaborador(x, titulo, texto):
    from erp.services.pessoas import _avisar_colaborador
    _avisar_colaborador(x.colaborador, titulo, texto)


def pendentes():
    return (Despesa.query.filter_by(status="pendente")
            .options(db.selectinload(Despesa.colaborador), db.selectinload(Despesa.os))
            .order_by(Despesa.data).all())


def do_colaborador(c, limite=30):
    return (Despesa.query.filter_by(colaborador_id=c.id).options(db.selectinload(Despesa.os))
            .order_by(Despesa.id.desc()).limit(limite).all())


def resumo_mes(d=None):
    d = d or hoje()
    ini = d.replace(day=1)
    linhas = (db.session.query(Colaborador.nome, db.func.sum(Despesa.valor))
              .join(Colaborador, Colaborador.id == Despesa.colaborador_id)
              .filter(Despesa.status == "aprovada", Despesa.data >= ini).group_by(Colaborador.nome).all())
    return sorted(((n, Decimal(v)) for n, v in linhas), key=lambda x: -x[1])
