"""Correspondência entre a descrição do fornecedor ("BARRA L 1X1/8 A36", "CH A36 3/16") e o produto com a
descrição técnica padrão da empresa.

Ordem: código do fornecedor já ligado > código de barras > descrição já ligada > semelhança de texto (com
abreviações e medidas normalizadas). O que ficar em dúvida pode ir para a IA (Claude), se a chave da Anthropic
estiver configurada; a IA só sugere, e a pessoa confirma na conferência da nota."""
import difflib
import json
import re
import unicodedata

from flask import current_app

from erp.models import Produto, ProdutoApelido

# frases e abreviações comuns de aço e consumíveis (aplicadas em ordem, sobre o texto já em maiúsculas)
TROCAS = [
    (r"\b(BARRA|BR|PERFIL|PERF)\s*L\b", "CANTONEIRA"),
    (r"\bL\s+ABAS\s+IGUAIS\b", "CANTONEIRA"),
    (r"\bCANT(ON)?\b\.?", "CANTONEIRA"),
    (r"\bCH(P|AP)?\b\.?", "CHAPA"),
    (r"\bBR\b\.?", "BARRA"),
    (r"\bRED(ONDA|OND)?\b\.?", "REDONDO"),
    (r"\bQUAD(RADA|RAD)?\b\.?", "QUADRADO"),
    (r"\bRET(ANGULAR|ANG)?\b\.?", "RETANGULAR"),
    (r"\bCHATA\b", "CHATO"),
    (r"\bTB\b\.?|\bTUB\b\.?|\bMETALON\b", "TUBO"),
    (r"\bPERF\b\.?", "PERFIL"),
    (r"\bU\s*ENRIJ\w*", "PERFIL U ENRIJECIDO"),
    (r"\bGALV\w*", "GALVANIZADO"),
    (r"\bDISC(O)?\b\.?", "DISCO"),
    (r"\bELETR(ODO)?\b\.?", "ELETRODO"),
    (r"\bSAE\s*(\d{4})", r"SAE\1"),
    (r"\bASTM\s*A\s*(\d+)", r"A\1"),
]
# palavras que não ajudam a achar o material (acabamento, embalagem, conectivos); a medida é que decide
DESCARTE = {"L", "DE", "DA", "DO", "DAS", "DOS", "COM", "EM", "X", "P", "PARA", "E", "C", "MED", "MEDIDA", "PC",
            "UN", "UND", "KG", "BARRAS", "ACO", "ASTM", "NBR", "MT", "MTS", "ABAS", "IGUAIS", "TIPO", "REF",
            "LAMINADO", "LAMINADA", "LAM", "FINA", "GROSSA", "QUENTE", "FRIO", "FQ", "FF", "LQ", "LF", "CX", "LATA",
            "CARRETEL", "ROLO", "PCT", "PACOTE", "BOBINA", "POL", "MM", "INDUSTRIAL", "COMERCIAL", "PRETO", "PRETA"}
# bitola (#) usada em tubos, perfis e chapas finas -> espessura comercial em mm
BITOLAS = {"10": 3.35, "11": 3.0, "12": 2.65, "13": 2.25, "14": 2.0, "15": 1.75, "16": 1.5, "17": 1.35,
           "18": 1.2, "19": 1.05, "20": 0.9, "22": 0.75, "24": 0.6, "26": 0.45}
POLEGADA = 25.4
NUM = r"\d+(?:\.\d+)?"


def _num(v):
    return f"{round(v, 1):g}"


def _polegada(texto):
    """'1/8' -> 3.2 ; '1.1/2' ou '1+1/2' -> 38.1 ; '7' -> 177.8 (em mm)."""
    t = texto.replace("+", ".")
    if "/" in t:
        inteiro, _, frac = t.rpartition(".") if t.count(".") == 1 and t.index(".") < t.index("/") else ("", "", t)
        a, b = frac.split("/")
        valor = (float(inteiro) if inteiro else 0) + float(a) / float(b)
    else:
        valor = float(t)
    return valor * POLEGADA


def normalizar(texto):
    """Descrição em forma comparável: palavras padronizadas, medidas em mm ("D3.2") e comprimentos em metros
    ("C6"). Assim "CANTONEIRA 25,40 X 3,17 MM 6000MM" e 'CANT 1" X 1/8" 6M' ficam iguais."""
    t = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().upper()
    t = re.sub(r"(\d)\s*,\s*(\d)", r"\1.\2", t)  # 3,17 -> 3.17
    t = re.sub(r'(\d)\s*(?:"|\'\'|POLEGADAS?\b|POL\b)', r"\1POL ", t)  # 7" ou 7POL -> 7POL
    t = t.replace('"', " ").replace("'", " ")
    for padrao, troca in TROCAS:
        t = re.sub(padrao, troca, t)
    t = re.sub(r"#\s*(\d{1,2})\b", lambda m: f" D{_num(BITOLAS[m.group(1)])} " if m.group(1) in BITOLAS else " ", t)
    t = re.sub(r"\bC\s*/\s*\d+\b", " ", t)  # embalagem "C/25" (usada no fator, não no nome)
    t = re.sub(rf"\b(\d+(?:\.\d+)?)\s*(?:KG|KGS)\b", " ", t)  # peso da embalagem (lata 5KG, carretel 15KG)
    t = re.sub(r"\b([A-Z]+\w*)-(\w+)", r"\1\2", t)  # códigos: ER70S-6 -> ER70S6, E-6013 -> E6013
    # tamanho de chapa: 1200X3000 (mm) ou 1,20X3,00 (m); depois o comprimento: 6M, 6MTS, 6000MM
    t = re.sub(r"\b(\d{3,4})\s*X\s*(\d{3,4})(?:\s*MM)?\b",
               lambda m: (f" C{_num(int(m.group(1)) / 1000)} C{_num(int(m.group(2)) / 1000)} "
                          if min(int(m.group(1)), int(m.group(2))) >= 500 else m.group(0)), t)
    t = re.sub(r"\b(\d\.\d{1,3})\s*X\s*(\d(?:\.\d{1,3})?)\s*(?:M|MT|MTS)?\b(?!\s*(?:MM|POL)\b)",
               lambda m: (f" C{_num(float(m.group(1)))} C{_num(float(m.group(2)))} "
                          if 0.5 <= float(m.group(1)) <= 4 and 0.5 <= float(m.group(2)) <= 6 else m.group(0)), t)
    t = re.sub(rf"\b({NUM})\s*(?:M|MT|MTS|METROS?)\b", lambda m: f" C{_num(float(m.group(1)))} ", t)
    t = re.sub(r"\b(\d{3,5})\s*MM\b", lambda m: f" C{_num(int(m.group(1)) / 1000)} " if int(m.group(1)) >= 500
               else m.group(0), t)
    # medidas: frações e números viram mm
    t = re.sub(r"(?<![\d./A-Z])(\d+)\s*[- ]\s*(\d+/\d+)", r"\1+\2", t)  # 1 1/2 -> 1+1/2
    t = re.sub(r"(?<![\d./A-Z])(\d+)\.(\d+/\d+)", r"\1+\2", t)  # 1.1/2 -> 1+1/2
    t = re.sub(r"(\d)\s*X\s*(?=\d)", r"\1 ", t)
    tem_fracao = bool(re.search(r"\d/\d", t))
    saida = []
    for tok in re.sub(r"[^A-Z0-9./+ ]", " ", t).split():
        m = re.fullmatch(r"(\d+(?:\+\d+/\d+)?|\d+/\d+|\d+(?:\.\d+)?)(POL|MM)?", tok)
        if m:
            valor, unidade = m.group(1), m.group(2)
            inteiro_pequeno = re.fullmatch(r"\d+", valor) and int(valor) <= 12
            if unidade == "POL" or "/" in valor or (tem_fracao and inteiro_pequeno and unidade != "MM"):
                saida.append("D" + _num(_polegada(valor)))
            else:
                saida.append("D" + _num(float(valor)))
        elif tok not in DESCARTE and not tok.endswith("POL"):
            saida.append(tok)
    return " ".join(saida)


def _separar(texto):
    palavras, numeros = set(), []
    for tok in normalizar(texto).split():
        m = re.fullmatch(r"([DC])(\d+(?:\.\d+)?)", tok)
        if m:
            numeros.append((m.group(1), float(m.group(2))))
        else:
            palavras.add(tok)
    return palavras, numeros


def _iguais(x, y):
    return x[0] == y[0] and abs(x[1] - y[1]) <= max(0.15, 0.025 * max(x[1], y[1]))


def semelhanca(a, b):
    """0 a 1 entre a descrição do fornecedor (a) e uma do cadastro (b). Medidas pesam o dobro e são comparadas
    em mm com tolerância (3,17 mm = 1/8"); medida que não bate derruba a nota."""
    wa, na = _separar(a)
    wb, nb = _separar(b)
    if not (wa or na) or not (wb or nb):
        return 0.0
    unicas = []  # a mesma medida escrita duas vezes (180 MM e 7") conta uma vez só
    for x in na:
        if not any(_iguais(x, y) and x[1] != y[1] for y in unicas):  # 30 X 30 continua sendo duas medidas
            unicas.append(x)
    na = unicas
    livres = list(nb)
    casadas = 0
    for x in na:
        par = next((y for y in livres if _iguais(x, y)), None)
        if par:
            livres.remove(par)
            casadas += 1
    inter = len(wa & wb) + 2 * casadas
    uniao = len(wa | wb) + 2 * (len(na) + len(nb) - casadas)
    jac = inter / uniao if uniao else 0
    contido = inter / (len(wa) + 2 * len(na)) if (wa or na) else 0
    seq = difflib.SequenceMatcher(None, " ".join(sorted(wa)), " ".join(sorted(wb))).ratio()
    nota = 0.45 * jac + 0.35 * contido + 0.2 * seq
    sobra_a, sobra_b = len(na) - casadas, len(nb) - casadas
    if sobra_a and sobra_b:
        nota *= 0.6 if casadas else 0.35  # medida diferente: provavelmente outro material
    elif sobra_a or sobra_b:
        nota *= 0.9  # uma descrição só tem menos detalhe (ex.: sem o comprimento)
    return round(nota, 3)


def candidatos(descricao, fornecedor_id=None, codigo="", ean="", limite=5, produtos=None):
    """[(produto, nota 0-1, motivo)] do mais provável para o menos."""
    codigo, ean = (codigo or "").strip(), (ean or "").strip()
    if codigo and fornecedor_id:
        a = ProdutoApelido.query.filter_by(fornecedor_id=fornecedor_id, codigo=codigo).first()
        if a and a.produto.ativo:
            return [(a.produto, 1.0, "código do fornecedor já ligado")]
    if ean and ean.isdigit() and len(ean) in (8, 12, 13, 14):
        p = Produto.query.filter_by(ean=ean, ativo=True).first()
        if p:
            return [(p, 1.0, "código de barras")]
    texto = normalizar(descricao)
    if texto:
        a = (ProdutoApelido.query.filter_by(texto=texto)
             .order_by((ProdutoApelido.fornecedor_id == fornecedor_id).desc()).first())
        if a and a.produto.ativo:
            return [(a.produto, 0.97, "descrição já ligada antes")]
    produtos = produtos if produtos is not None else Produto.query.filter(Produto.ativo.is_(True)).all()
    notas = []
    for p in produtos:
        textos = [p.nome] + ([p.descricao_tecnica] if p.descricao_tecnica else []) + [a.descricao for a in p.apelidos]
        nota = max(semelhanca(descricao, t) for t in textos if t)
        if nota > 0.15:
            notas.append((p, nota, "semelhança do texto"))
    notas.sort(key=lambda x: -x[1])
    return notas[:limite]


def automatico(lista):
    """O primeiro candidato é seguro o bastante para entrar sem conferência?"""
    if not lista:
        return None
    p, nota, _ = lista[0]
    segunda = lista[1][1] if len(lista) > 1 else 0
    if nota >= 0.97 or (nota >= 0.85 and nota - segunda >= 0.15) or (nota >= 0.75 and nota - segunda >= 0.3):
        return p
    return None


def aprender(p, fornecedor_id, codigo, descricao, unidade, fator, origem="xml"):
    """Guarda como o fornecedor chama o produto (na próxima nota entra sozinho)."""
    codigo = (codigo or "").strip()[:60]
    a = None
    if codigo and fornecedor_id:
        a = ProdutoApelido.query.filter_by(fornecedor_id=fornecedor_id, codigo=codigo).first()
    if a is None:
        a = ProdutoApelido.query.filter_by(fornecedor_id=fornecedor_id, texto=normalizar(descricao)[:200]).first()
    if a is None:
        a = ProdutoApelido(fornecedor_id=fornecedor_id, codigo=codigo)
        p.apelidos.append(a)
    a.produto = p
    a.descricao = (descricao or "")[:200]
    a.texto = normalizar(descricao)[:200]
    a.unidade = (unidade or "")[:6]
    a.fator = fator
    a.origem = origem
    return a


# ---------- IA (opcional) ----------
class ErroIA(Exception):
    pass


def ia_ligada():
    return bool(current_app.config.get("IA_LIGADA"))


def _cliente(timeout=90.0):
    import anthropic
    return anthropic.Anthropic(max_retries=2, timeout=timeout)


def cota():
    """Limite diário de chamadas à IA (custo): por empresa e por usuário. Conta numa conexão própria, para valer mesmo
    se a tela der erro depois. Levanta ErroIA ao passar do limite."""
    from flask import g, has_request_context
    from sqlalchemy.exc import IntegrityError
    from erp.models import UsoIA, db
    from erp.tenant import empresa_atual_id
    from erp.util import hoje
    eid = empresa_atual_id()
    if not eid:
        return
    uid = g.usuario.id if has_request_context() and g.get("usuario") else 0
    lim_emp = int(current_app.config.get("IA_LIMITE_EMPRESA") or 300)
    lim_usu = int(current_app.config.get("IA_LIMITE_USUARIO") or 80)
    t, d = UsoIA.__table__, hoje()
    with db.engine.begin() as con:
        total = con.execute(db.select(db.func.coalesce(db.func.sum(t.c.chamadas), 0))
                            .where(t.c.empresa_id == eid, t.c.dia == d)).scalar()
        meu = con.execute(db.select(t.c.chamadas).where(t.c.empresa_id == eid, t.c.dia == d,
                                                         t.c.usuario_id == uid)).scalar() or 0
        if total >= lim_emp:
            raise ErroIA(f"Limite diário de uso da IA da empresa atingido ({lim_emp} pedidos). Volta amanhã.")
        if uid and meu >= lim_usu:
            raise ErroIA(f"Seu limite diário de uso da IA foi atingido ({lim_usu} pedidos). Volta amanhã.")
        filtro = (t.c.empresa_id == eid) & (t.c.dia == d) & (t.c.usuario_id == uid)
        if not con.execute(t.update().where(filtro).values(chamadas=t.c.chamadas + 1)).rowcount:
            try:
                with con.begin_nested():
                    con.execute(t.insert().values(empresa_id=eid, dia=d, usuario_id=uid, chamadas=1))
            except IntegrityError:
                con.execute(t.update().where(filtro).values(chamadas=t.c.chamadas + 1))


def chamar(sistema, mensagens, max_tokens=16000, timeout=90.0, transmitir=False, **extra):
    """Uma chamada ao Claude com o conteúdo que for (texto, PDF, imagem, ferramentas). Devolve a resposta inteira.
    Levanta ErroIA com uma mensagem para o usuário."""
    import anthropic
    if not ia_ligada():
        raise ErroIA("IA desligada: configure ANTHROPIC_API_KEY no .env.")
    cota()
    pedido = {"model": current_app.config["IA_MODELO"], "max_tokens": max_tokens, "system": sistema,
              "messages": mensagens,
              # se o modelo principal recusar, a própria API tenta outro modelo na mesma chamada
              "betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default", **extra}
    try:
        if transmitir:  # resposta longa (projeto grande): recebe aos poucos, sem estourar o tempo da conexão
            with _cliente(timeout).beta.messages.stream(**pedido) as fluxo:
                r = fluxo.get_final_message()
        else:
            r = _cliente(timeout).beta.messages.create(**pedido)
    except anthropic.AuthenticationError:
        raise ErroIA("Chave da Anthropic recusada: confira ANTHROPIC_API_KEY.")
    except anthropic.RateLimitError:
        raise ErroIA("Limite de uso da IA atingido agora; tente de novo em alguns minutos.")
    except anthropic.BadRequestError as e:
        raise ErroIA(f"A IA não aceitou o pedido ({e.message[:160]}).")
    except anthropic.APIStatusError as e:
        raise ErroIA(f"A IA respondeu com erro {e.status_code}; tente de novo.")
    except anthropic.APIConnectionError:
        raise ErroIA("Sem conexão com a IA.")
    if r.stop_reason == "refusal":
        raise ErroIA("A IA não respondeu este pedido.")
    return r


def _pedir(sistema, texto, formato=None, max_tokens=16000):
    """Uma chamada ao Claude. Devolve o texto da resposta. Levanta ErroIA."""
    import anthropic
    if not ia_ligada():
        raise ErroIA("IA desligada: configure ANTHROPIC_API_KEY no .env.")
    cota()
    pedido = {"model": current_app.config["IA_MODELO"], "max_tokens": max_tokens, "system": sistema,
              "messages": [{"role": "user", "content": texto}],
              # se o modelo principal recusar, a própria API tenta outro modelo na mesma chamada
              "betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    if formato:
        pedido["output_config"] = {"format": {"type": "json_schema", "schema": formato}}
    try:
        r = _cliente().beta.messages.create(**pedido)
    except anthropic.AuthenticationError:
        raise ErroIA("Chave da Anthropic recusada: confira ANTHROPIC_API_KEY.")
    except anthropic.RateLimitError:
        raise ErroIA("Limite de uso da IA atingido agora; tente de novo em alguns minutos.")
    except anthropic.APIStatusError as e:
        raise ErroIA(f"A IA respondeu com erro {e.status_code}; tente de novo.")
    except anthropic.APIConnectionError:
        raise ErroIA("Sem conexão com a IA.")
    if r.stop_reason == "refusal":
        raise ErroIA("A IA não respondeu este pedido.")
    texto = "".join(b.text for b in r.content if b.type == "text")
    if not texto:
        raise ErroIA("A IA não devolveu resposta.")
    return texto


SISTEMA_CORRESPONDENCIA = """Você ajuda o almoxarifado de uma metalúrgica a ligar os itens da nota fiscal do \
fornecedor ao cadastro interno de materiais, que usa uma descrição técnica padrão.
Para cada item da nota, escolha entre os candidatos o produto que é EXATAMENTE o mesmo material: mesmo tipo de \
peça (cantoneira, chapa, barra chata, tubo, perfil U, disco de corte, eletrodo...), mesmas medidas (polegadas ou mm; \
1/8" = 3,17 mm; 3/16" = 4,76 mm; 1/4" = 6,35 mm) e mesma especificação (ASTM A36, SAE 1020, galvanizado...), quando \
informada. Fornecedores abreviam: "BARRA L" e "L ABAS IGUAIS" são cantoneira; "CH" é chapa; "FQ" é fina a quente.
Se nenhum candidato for o mesmo material, ou se faltar informação para ter certeza, responda produto_id null. \
Errar a medida é pior que não ligar: na dúvida, null."""

FORMATO_CORRESPONDENCIA = {
    "type": "object",
    "properties": {"itens": {"type": "array", "items": {
        "type": "object",
        "properties": {"indice": {"type": "integer"},
                       "produto_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                       "confianca": {"type": "string", "enum": ["alta", "media", "baixa"]},
                       "motivo": {"type": "string"}},
        "required": ["indice", "produto_id", "confianca", "motivo"], "additionalProperties": False}}},
    "required": ["itens"], "additionalProperties": False}


def sugerir_com_ia(itens, produtos=None):
    """itens = [{"indice", "descricao", "unidade", "codigo"}]. Devolve {indice: (produto, confianca, motivo)} só
    com as sugestões cujo produto_id está entre os candidatos enviados."""
    produtos = produtos if produtos is not None else Produto.query.filter(Produto.ativo.is_(True)).all()
    por_id = {p.id: p for p in produtos}
    blocos, permitidos = [], {}
    for it in itens:
        cands = candidatos(it["descricao"], limite=15, produtos=produtos)
        if len(cands) < 15:  # completa com o resto do cadastro, se for pequeno
            ids = {p.id for p, _, _ in cands}
            cands += [(p, 0, "") for p in produtos if p.id not in ids][:15 - len(cands)]
        permitidos[it["indice"]] = {p.id for p, _, _ in cands}
        linhas = "\n".join(f"  - id {p.id}: {p.nome_tecnico} (unidade {p.unidade}"
                           + (f"; também chamado {p.nome}" if p.descricao_tecnica and p.nome != p.descricao_tecnica else "")
                           + ")" for p, _, _ in cands)
        blocos.append(f"Item {it['indice']}: \"{it['descricao']}\" (unidade na nota: {it.get('unidade') or '?'}"
                      f"; código do fornecedor: {it.get('codigo') or '?'})\nCandidatos:\n{linhas}")
    if not blocos:
        return {}
    resposta = _pedir(SISTEMA_CORRESPONDENCIA, "\n\n".join(blocos), FORMATO_CORRESPONDENCIA)
    try:
        dados = json.loads(resposta)
    except ValueError:
        raise ErroIA("Resposta da IA em formato inesperado.")
    saida = {}
    for r in dados.get("itens", []):
        pid, idx = r.get("produto_id"), r.get("indice")
        if pid and idx in permitidos and pid in permitidos[idx] and pid in por_id:
            saida[idx] = (por_id[pid], r.get("confianca", "baixa"), (r.get("motivo") or "")[:200])
    return saida


SISTEMA_COTACAO = """Você é o assistente de compras de uma metalúrgica. Recebe a matriz de uma cotação (itens × \
fornecedores, preço por unidade do estoque, IPI, frete e prazos) e escreve uma análise curta em português do \
Brasil, para o comprador decidir: onde comprar cada grupo de itens, se vale juntar tudo num fornecedor (frete, \
prazo, pedido mínimo) ou dividir, preços muito fora da média (possível erro de unidade: kg × metro × barra) e \
itens sem cotação. No máximo 10 linhas, com valores em R$. Não invente preços que não estão na matriz."""


def analisar_cotacao(texto_matriz):
    return _pedir(SISTEMA_COTACAO, texto_matriz, max_tokens=4000).strip()
