"""Conta a pagar pela foto: o boleto, a nota ou o recibo (foto ou PDF) é lido pela IA (fornecedor, CNPJ, valor,
vencimento, parcelas, linha digitável, categoria). A linha digitável do boleto é conferida pelos dígitos
verificadores e manda no valor e no vencimento. Depois de conferido na tela, vira conta a pagar com o arquivo junto."""
import base64
import json
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from erp.models import DocumentoConta, Fornecedor, Lancamento, db
from erp.services import correspondencia
from erp.services.financeiro import CATEGORIAS

TIPOS = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
         ".webp": "image/webp"}
LIMITE = 15 * 1024 * 1024
BASE_ANTIGA = date(1997, 10, 7)  # fator de vencimento até 21/02/2025 (fator 9999)
BASE_NOVA = date(2025, 2, 22)  # depois disso o fator recomeçou em 1000


class ErroConta(Exception):
    pass


# ---------- linha digitável ----------
def _mod10(numeros):
    soma, peso = 0, 2
    for d in reversed(numeros):
        x = int(d) * peso
        soma += x // 10 + x % 10
        peso = 1 if peso == 2 else 2
    return (10 - soma % 10) % 10


def _mod11_boleto(numeros):
    soma, peso = 0, 2
    for d in reversed(numeros):
        soma += int(d) * peso
        peso = 2 if peso == 9 else peso + 1
    r = 11 - soma % 11
    return 1 if r in (0, 10, 11) else r


def _mod11_arrecadacao(numeros):
    soma, peso = 0, 2
    for d in reversed(numeros):
        soma += int(d) * peso
        peso = 2 if peso == 9 else peso + 1
    r = soma % 11
    return 0 if r in (0, 1) else 11 - r


def vencimento_do_fator(fator, hoje_=None):
    """O fator de vencimento recomeçou em 2025: escolhe o ciclo com a data mais perto de hoje."""
    if fator == 0:
        return None
    from erp.util import hoje
    ref = hoje_ or hoje()
    candidatos = [BASE_ANTIGA + timedelta(days=fator)]
    if fator >= 1000:
        candidatos.append(BASE_NOVA + timedelta(days=fator - 1000))
    return min(candidatos, key=lambda d: abs((d - ref).days))


def ler_linha(texto, hoje_=None):
    """Confere a linha digitável (boleto de banco, 47 dígitos; ou conta de consumo/tributo, 48 começando por 8).
    Devolve {"linha", "valor", "vencimento", "tipo"} ou None se não for uma linha válida."""
    d = re.sub(r"\D", "", texto or "")
    if len(d) == 47:
        c1, c2, c3, dv, c5 = d[0:10], d[10:21], d[21:32], d[32], d[33:47]
        if any(_mod10(c[:-1]) != int(c[-1]) for c in (c1, c2, c3)):
            return None
        barras = d[0:4] + dv + c5 + c1[4:9] + c2[0:10] + c3[0:10]
        if _mod11_boleto(barras[:4] + barras[5:]) != int(dv):
            return None
        valor = Decimal(c5[4:]) / 100
        return {"linha": d, "valor": valor if valor > 0 else None, "vencimento": vencimento_do_fator(int(c5[:4]), hoje_),
                "tipo": "boleto"}
    if len(d) == 48 and d[0] == "8":
        blocos = [d[i:i + 12] for i in range(0, 48, 12)]
        calc = _mod10 if d[2] in "67" else _mod11_arrecadacao
        if any(calc(b[:11]) != int(b[11]) for b in blocos):
            return None
        barras = "".join(b[:11] for b in blocos)
        valor = Decimal(barras[4:15]) / 100 if d[2] in "68" else None
        return {"linha": d, "valor": valor if valor else None, "vencimento": None, "tipo": "arrecadacao"}
    return None


# ---------- leitura pela IA ----------
SISTEMA = """Você lê documentos de contas a pagar de uma metalúrgica brasileira: boletos, notas fiscais (DANFE), \
recibos, faturas de energia/água/telefone, guias de impostos. Extraia exatamente o que está no documento; não \
invente. Datas no formato AAAA-MM-DD; valores em reais com ponto decimal (ex.: 1234.56). A linha digitável é a \
sequência de 47 ou 48 números que fica em cima do código de barras (copie todos os dígitos). Numa nota fiscal com \
duplicatas, liste cada parcela (vencimento e valor). Escolha a categoria mais adequada da lista."""


def formato():
    return {"type": "object", "additionalProperties": False,
            "required": ["tipo", "fornecedor_nome", "fornecedor_cnpj", "descricao", "numero_documento", "emissao",
                         "linha_digitavel", "parcelas", "valor_total", "categoria", "observacao"],
            "properties": {
                "tipo": {"type": "string", "enum": ["boleto", "nota_fiscal", "recibo", "fatura_consumo", "imposto", "outro"]},
                "fornecedor_nome": {"type": "string"}, "fornecedor_cnpj": {"type": "string"},
                "descricao": {"type": "string"}, "numero_documento": {"type": "string"},
                "emissao": {"type": "string"}, "linha_digitavel": {"type": "string"},
                "parcelas": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                        "required": ["vencimento", "valor"],
                                                        "properties": {"vencimento": {"type": "string"},
                                                                       "valor": {"type": "number"}}}},
                "valor_total": {"type": "number"},
                "categoria": {"type": "string", "enum": CATEGORIAS["pagar"]},
                "observacao": {"type": "string"}}}


def receber_arquivo(nome, conteudo, autor=""):
    nome = (nome or "documento").rsplit("/", 1)[-1][:160]
    ext = ("." + nome.rsplit(".", 1)[-1].lower()) if "." in nome else ""
    if ext not in TIPOS:
        raise ErroConta(f"{nome}: envie foto (JPG, PNG) ou PDF.")
    if not conteudo or len(conteudo) > LIMITE:
        raise ErroConta(f"{nome}: arquivo vazio ou maior que 15 MB.")
    mime = TIPOS[ext]
    if mime.startswith("image/"):
        from erp.services.anexos import _reduzir_foto
        conteudo, mime, _ = _reduzir_foto(conteudo, mime)
    doc = DocumentoConta(nome=nome, mime=mime, conteudo=conteudo, autor=(autor or "")[:120])
    db.session.add(doc)
    db.session.flush()
    return doc


def ler(doc):
    """Chama a IA e guarda o que leu (com a conferência da linha digitável)."""
    dados64 = base64.b64encode(doc.conteudo).decode()
    bloco = ({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": dados64}}
             if doc.mime == "application/pdf" else
             {"type": "image", "source": {"type": "base64", "media_type": doc.mime, "data": dados64}})
    r = correspondencia.chamar(SISTEMA, [{"role": "user", "content": [bloco, {"type": "text", "text": "Leia esta conta."}]}],
                               max_tokens=3000, timeout=90.0,
                               output_config={"format": {"type": "json_schema", "schema": formato()}})
    try:
        d = json.loads("".join(b.text for b in r.content if b.type == "text"))
    except ValueError:
        raise correspondencia.ErroIA("A IA devolveu a leitura em formato inesperado; tente de novo.")
    linha = ler_linha(d.get("linha_digitavel"))
    d["linha_conferida"] = bool(linha)
    if linha:
        d["linha_digitavel"] = linha["linha"]
        unica = len(d.get("parcelas") or []) <= 1
        if unica and (linha["valor"] or linha["vencimento"]):
            p = (d.get("parcelas") or [{}])[0]
            d["parcelas"] = [{"vencimento": (linha["vencimento"] or _data(p.get("vencimento")) or date.today()).isoformat(),
                              "valor": float(linha["valor"] or p.get("valor") or 0)}]
    elif d.get("linha_digitavel"):
        d["linha_digitavel"] = re.sub(r"\D", "", d["linha_digitavel"])
    doc.dados = json.dumps(d, ensure_ascii=False)
    doc.status = "lido"
    return d


def dados(doc):
    try:
        return json.loads(doc.dados or "{}")
    except ValueError:
        return {}


def _data(texto):
    try:
        return date.fromisoformat((texto or "")[:10])
    except ValueError:
        return None


def fornecedor_para(nome, cnpj):
    doc = re.sub(r"\D", "", cnpj or "")
    f = Fornecedor.query.filter_by(documento=doc).first() if len(doc) in (11, 14) else None
    if f is None and nome:
        f = Fornecedor.query.filter(db.func.lower(Fornecedor.nome) == nome.strip().lower()).first()
    return f


def duplicadas(fornecedor_id, linha, parcelas):
    """Contas já lançadas com a mesma linha digitável ou mesmo fornecedor, valor e vencimento."""
    achadas = []
    if linha:
        achadas += Lancamento.query.filter(Lancamento.documento == linha[:60]).all()
    for p in parcelas:
        if fornecedor_id and p["vencimento"] and p["valor"]:
            achadas += Lancamento.query.filter_by(tipo="pagar", fornecedor_id=fornecedor_id, vencimento=p["vencimento"],
                                                  valor=p["valor"]).all()
    return list({l.id: l for l in achadas}.values())


def lancar(doc, f, autor=""):
    """Cria as contas a pagar a partir do formulário conferido. Devolve a lista de lançamentos."""
    from erp.util import numero
    if doc.status == "lancado":
        raise ErroConta("Este documento já foi lançado.")
    descricao = " ".join((f.get("descricao") or "").split())[:160]
    if not descricao:
        raise ErroConta("Descreva a conta.")
    categoria = f.get("categoria") if f.get("categoria") in CATEGORIAS["pagar"] else "Outros"
    parcelas = []
    for i in range(1, 25):
        v, venc = (f.get(f"valor_{i}") or "").strip(), (f.get(f"vencimento_{i}") or "").strip()
        if not v and not venc:
            continue
        try:
            valor = numero(v)
            vencimento = date.fromisoformat(venc)
        except (ValueError, InvalidOperation):
            raise ErroConta(f"Parcela {i}: confira o valor e o vencimento.")
        if valor <= 0:
            raise ErroConta(f"Parcela {i}: valor precisa ser maior que zero.")
        parcelas.append({"valor": valor, "vencimento": vencimento})
    if not parcelas:
        raise ErroConta("Informe ao menos um vencimento e valor.")
    nome, cnpj = " ".join((f.get("fornecedor_nome") or "").split())[:160], re.sub(r"\D", "", f.get("fornecedor_cnpj") or "")
    forn = fornecedor_para(nome, cnpj)
    if forn is None and nome:
        forn = Fornecedor(nome=nome, documento=cnpj if len(cnpj) in (11, 14) else "")
        db.session.add(forn)
        db.session.flush()
    linha = re.sub(r"\D", "", f.get("linha_digitavel") or "")
    if linha and not ler_linha(linha):
        raise ErroConta("A linha digitável não confere (dígitos verificadores). Corrija ou deixe em branco.")
    if not f.get("confirmar_duplicada") and duplicadas(forn.id if forn else None, linha, parcelas):
        raise ErroConta("Parece que esta conta já foi lançada (mesma linha digitável ou mesmo fornecedor, valor e "
                        "vencimento). Marque \"lançar mesmo assim\" se for outra.")
    criados = []
    for n, p in enumerate(parcelas, 1):
        l = Lancamento(tipo="pagar", descricao=descricao, categoria=categoria, valor=p["valor"], vencimento=p["vencimento"],
                       fornecedor_id=forn.id if forn else None,
                       parcela=f"{n}/{len(parcelas)}" if len(parcelas) > 1 else "",
                       documento=(linha if len(parcelas) == 1 and linha else (f.get("numero_documento") or ""))[:60],
                       observacao=f"Lido de {doc.nome}"[:300], documento_conta_id=doc.id,
                       data_emissao=_data(f.get("emissao")))
        db.session.add(l)
        criados.append(l)
    doc.status = "lancado"
    db.session.flush()
    return criados
