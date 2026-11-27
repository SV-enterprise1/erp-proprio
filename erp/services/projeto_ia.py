"""Leitura do projeto do cliente com IA: o desenho (PDF ou foto) vira a lista de materiais da obra.

A IA lê a lista de materiais do desenho (ou, sem ela, levanta as peças pelas vistas e marcas), com posição, peças,
comprimento, largura e peso. O sistema liga cada material ao cadastro (regras + IA nos casos em dúvida), calcula a
quantidade na unidade do estoque (peças × comprimento = metros; chapa = m² ou kg) e o peso. Dali saem, com um botão:
as linhas de material do orçamento da OS, o plano de corte de cada perfil e a cotação de compra.

A IA só sugere: o que não for seguro fica pendente para a pessoa escolher o produto, e as dúvidas de leitura são
mostradas. DWG não é lido (exporte o desenho em PDF)."""
import json
import os
from decimal import ROUND_HALF_UP, Decimal

from erp.models import CotacaoLinha, OSAnexo, OSOrcamentoItem, OSProjeto, OSProjetoItem, Produto, agora_utc, db
from erp.services import almox, anexos, correspondencia, segundo_plano
from erp.services import cotacao as svc_cotacao
from erp.services import cotacao_ia
from erp.services.correspondencia import ErroIA
from erp.util import CENTAVO, MILESIMO, QUATRO, ZERO

TIPOS = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
         ".webp": "image/webp"}
MILIMETRO = Decimal(1000)
EXEMPLO = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "exemplos", "projeto-exemplo-mezanino.pdf")


class ErroProjeto(Exception):
    pass


SISTEMA = """Você é o orçamentista técnico de uma metalúrgica (estruturas metálicas, mezaninos, coberturas, \
escadas, guarda-corpos, caldeiraria). Recebe o projeto que o cliente mandou (desenho em PDF ou foto) e faz o \
levantamento de TODO o material que a obra vai consumir, em português do Brasil.

Como ler:
1. Se o desenho tiver lista de materiais / romaneio / tabela de peças, use a tabela como fonte principal e confira \
com as vistas.
2. Sem tabela, levante pelas vistas, cortes e marcas (P1, V1, C1, CH1...): conte as peças iguais, use as cotas \
para o comprimento e a escala só se não houver cota.
3. Inclua chapas de ligação, de base e enrijecedores, parafusos, porcas, arruelas e chumbadores, se aparecerem. Não \
invente consumíveis (eletrodo, disco, tinta) que o desenho não pede; tinta/galvanização só se a nota do desenho \
pedir.

Para cada linha:
- posicao: a marca do desenho (ex.: "V1", "P2", "CH-3") ou "".
- descricao: o material na nomenclatura técnica de almoxarifado: tipo + medidas + especificação. Ex.: "PERFIL W \
200 X 15", "PERFIL U ENRIJECIDO 100X50X17 #14", "TUBO QUADRADO 50X50 #14", "CANTONEIRA ABAS IGUAIS 2 X 3/16", \
"CHAPA 1/4", "BARRA CHATA 2 X 1/4", "PARAFUSO SEXTAVADO 5/8 X 2 A325", "CHUMBADOR 1/2 X 6", "PISO CHAPA XADREZ \
1/8". Mesma descrição para o mesmo material em posições diferentes.
- especificacao: aço/norma/acabamento (ASTM A36, A572 GR50, galvanizado a fogo) ou "".
- quantidade: número de peças (para perfil, tubo, barra e chapa recortada) ou a quantidade na unidade (parafusos \
em UN, tela em M2). null se não der para saber.
- unidade: "PC" para peças com medida; senão UN, M, M2, KG.
- comprimento_mm: comprimento de cada peça em milímetros (perfil, tubo, barra; o maior lado da chapa) ou null.
- largura_mm: largura de cada peça de chapa em milímetros ou null.
- peso_kg: o peso TOTAL da linha se o desenho informar; senão a sua estimativa pelo peso nominal do perfil × \
comprimento; null se não souber.
- etapa: "estrutura", "fixacao", "acabamento", "consumivel" ou "outro".
- observacao: onde vai (ex.: "vigas principais do piso"), "furação conforme detalhe", ou "".

Peças iguais na mesma posição ficam numa linha só (quantidade = total de peças). Em resumo, descreva em até 5 \
linhas a obra: o que é, dimensões gerais, cargas/acabamento citados. Em duvidas, liste o que não deu para ler com \
certeza (cota ilegível, quantidade presumida, material não especificado), uma frase por item; [] se não houver."""

FORMATO = {
    "type": "object",
    "properties": {
        "resumo": {"type": "string"},
        "itens": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "posicao": {"type": "string"},
                "descricao": {"type": "string"},
                "especificacao": {"type": "string"},
                "quantidade": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                "unidade": {"type": "string"},
                "comprimento_mm": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                "largura_mm": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                "peso_kg": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                "etapa": {"type": "string", "enum": list(cotacao_ia.ETAPAS)},
                "observacao": {"type": "string"}},
            "required": ["posicao", "descricao", "especificacao", "quantidade", "unidade", "comprimento_mm",
                         "largura_mm", "peso_kg", "etapa", "observacao"],
            "additionalProperties": False}},
        "duvidas": {"type": "array", "items": {"type": "string"}}},
    "required": ["resumo", "itens", "duvidas"], "additionalProperties": False}


# ---------- envio e leitura ----------
def validar_arquivo(nome):
    ext = os.path.splitext(nome or "")[1].lower()
    if ext in (".dwg", ".dxf"):
        raise ErroProjeto("A IA não lê DWG/DXF: no AutoCAD, exporte o desenho em PDF (Plotar → DWG To PDF) e envie o "
                          "PDF.")
    if ext not in TIPOS:
        raise ErroProjeto("Envie o projeto em PDF ou foto (JPG, PNG).")
    return ext


def enviar(o, nome, conteudo, autor="", anexo=None):
    """Guarda o arquivo nos anexos da OS (ou usa um anexo que já está lá) e põe a IA para ler em segundo plano."""
    almox.exigir_aberta(o)
    if not correspondencia.ia_ligada():
        raise ErroIA("IA desligada: configure ANTHROPIC_API_KEY.")
    if anexo is None:
        validar_arquivo(nome)
        anexo = anexos.anexar(o, nome, conteudo, "Projeto do cliente (lido pela IA)", autor)
        db.session.flush()
    else:
        if anexo.os_id != o.id:
            raise ErroProjeto("Anexo de outra OS.")
        validar_arquivo(anexo.nome)
    p = OSProjeto(os_id=o.id, anexo_id=anexo.id, nome=anexo.nome[:160], autor=(autor or "")[:120])
    db.session.add(p)
    segundo_plano.iniciar(p, "lendo o projeto", ErroIA)
    db.session.flush()
    almox.registrar(o, "projeto", f"Projeto {anexo.nome} enviado para a IA ler", autor)
    segundo_plano.rodar(OSProjeto, p.id, _ler, (), (ErroIA, ErroProjeto, almox.ErroAlmox))
    return p


def enviar_exemplo(o, autor=""):
    with open(EXEMPLO, "rb") as f:
        return enviar(o, "projeto-exemplo-mezanino.pdf", f.read(), autor)


def _blocos(anexo):
    import base64
    mime = anexo.mime
    conteudo = anexo.conteudo
    if mime == "application/pdf":
        if len(conteudo) > 30 * 1024 * 1024:
            raise ErroProjeto("PDF muito grande para a IA (máx. 30 MB): envie só as folhas da estrutura.")
        bloco = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.b64encode(conteudo).decode()}}
    elif mime in ("image/jpeg", "image/png", "image/webp"):
        bloco = {"type": "image", "source": {"type": "base64", "media_type": mime,
                                             "data": base64.b64encode(conteudo).decode()}}
    else:
        raise ErroProjeto("Envie o projeto em PDF ou foto (JPG, PNG).")
    return [bloco, {"type": "text", "text": "Faça o levantamento de material deste projeto."}]


def _ler(p):
    a = db.session.get(OSAnexo, p.anexo_id) if p.anexo_id else None
    if a is None:
        raise ErroProjeto("O arquivo do projeto foi apagado dos anexos.")
    r = correspondencia.chamar(SISTEMA, [{"role": "user", "content": _blocos(a)}], max_tokens=32000, timeout=900.0, transmitir=True,
                               output_config={"format": {"type": "json_schema", "schema": FORMATO}})
    if r.stop_reason == "max_tokens":
        raise ErroIA("O projeto é grande demais para uma leitura só; envie as folhas em partes.")
    try:
        dados = json.loads("".join(b.text for b in r.content if b.type == "text"))
    except ValueError:
        raise ErroIA("A IA devolveu o levantamento em formato inesperado; tente de novo.")
    itens = [i for i in dados.get("itens", []) if (i.get("descricao") or "").strip()][:400]
    if not itens:
        raise ErroProjeto("A IA não achou materiais neste projeto. Confira se é o desenho da estrutura.")
    p.resumo = (dados.get("resumo") or "").strip()[:3000]
    p.duvidas = "\n".join(" ".join(d.split()) for d in dados.get("duvidas", []) if d.strip())[:3000]
    montar(p, itens)
    p.lido_em = agora_utc()
    n = sum(1 for i in p.itens if i.status == "ligado")
    almox.registrar(p.os, "projeto", f"IA leu o projeto {p.nome}: {len(p.itens)} material(is), {n} ligado(s) ao "
                                     f"cadastro, {len(p.itens) - n} pendente(s)", "IA")
    from erp.services import avisos
    avisos.avisar("ia_pronta", f"Projeto lido: OS {p.os.numero}", f"{p.nome}: {len(p.itens)} material(is), "
                  f"{len(p.itens) - n} pendente(s) para conferir.", f"/os/{p.os_id}/projeto?p={p.id}", f"projeto-{p.id}")


def _dec(v, casas):
    if v is None:
        return None
    try:
        x = Decimal(str(v)).quantize(casas, ROUND_HALF_UP)
    except ArithmeticError:
        return None
    return x if 0 < x < 100_000_000 else None


def montar(p, itens):
    """Grava os itens lidos e liga cada um a um produto do cadastro (regras; o que ficar em dúvida, a IA escolhe
    entre os candidatos)."""
    produtos = Produto.query.filter(Produto.ativo.is_(True)).all()
    novos = []
    for n, it in enumerate(itens, start=1):
        desc = " ".join(it["descricao"].split())[:300]
        esp = " ".join((it.get("especificacao") or "").split())[:200]
        x = OSProjetoItem(ordem=n, posicao=(it.get("posicao") or "").strip()[:30], descricao=desc, especificacao=esp,
                          quantidade=_dec(it.get("quantidade"), MILESIMO),
                          unidade=(it.get("unidade") or "").strip().upper()[:12],
                          comprimento_mm=_dec(it.get("comprimento_mm"), Decimal("0.1")),
                          largura_mm=_dec(it.get("largura_mm"), Decimal("0.1")),
                          peso_kg=_dec(it.get("peso_kg"), MILESIMO),
                          etapa=it.get("etapa") if it.get("etapa") in cotacao_ia.ETAPAS else "outro",
                          observacao=(it.get("observacao") or "")[:300], status="pendente")
        p.itens.append(x)
        novos.append(x)
    duvida = []
    for k, x in enumerate(novos):
        busca = x.descricao if not x.especificacao or x.especificacao.upper() in x.descricao.upper() \
            else f"{x.descricao} {x.especificacao}"
        cands = correspondencia.candidatos(busca, produtos=produtos)
        escolhido = correspondencia.automatico(cands)
        if escolhido:
            x.produto, x.como, x.status = escolhido, "regra", "ligado"
        elif cands:
            duvida.append({"indice": k, "descricao": busca, "unidade": x.unidade, "codigo": ""})
    if duvida and correspondencia.ia_ligada():
        try:
            for k, (prod, confianca, _) in correspondencia.sugerir_com_ia(duvida, produtos).items():
                if confianca in ("alta", "media"):
                    novos[k].produto, novos[k].como, novos[k].status = prod, "ia", "ligado"
        except ErroIA:
            pass
    for x in novos:
        if x.status != "ligado":
            continue
        q, aviso = quantidade_estoque(x)
        if q is None:
            x.status = "pendente"
            x.observacao = cotacao_ia._juntar(x.observacao, aviso)


# ---------- contas ----------
def quantidade_estoque(x, p=None):
    """Quanto o item consome na unidade do estoque do produto. Devolve (qtd, aviso)."""
    p = p or x.produto
    if p is None:
        return None, "sem produto"
    if x.quantidade is None:
        return None, "sem quantidade"
    q = Decimal(x.quantidade)
    comp = Decimal(x.comprimento_mm) / MILIMETRO if x.comprimento_mm else None
    larg = Decimal(x.largura_mm) / MILIMETRO if x.largura_mm else None
    if x.unidade in ("PC", "PÇ", "PCS", "") and p.formato in ("longo", "plano") and comp:
        if p.formato == "plano" and not larg:
            return None, "informe a largura da chapa"
        try:
            return (almox.quantidade_da_medida(p, comp, larg) * q).quantize(MILESIMO, ROUND_HALF_UP), ""
        except almox.ErroAlmox as e:
            return None, str(e)
    return cotacao_ia.converter(p, q, x.unidade or p.unidade, x.descricao)


def peso(x):
    """Peso da linha em kg: pelo cadastro (peso por metro/m²) se der, senão o que o desenho/IA informou."""
    p = x.produto
    if p is not None and p.peso_unitario and x.quantidade and x.comprimento_mm and p.formato in ("longo", "plano"):
        area = Decimal(x.comprimento_mm) / MILIMETRO
        if p.formato == "plano":
            if not x.largura_mm:
                return Decimal(x.peso_kg) if x.peso_kg else None
            area *= Decimal(x.largura_mm) / MILIMETRO
        return (area * Decimal(p.peso_unitario) * Decimal(x.quantidade)).quantize(MILESIMO, ROUND_HALF_UP)
    return Decimal(x.peso_kg) if x.peso_kg else None


def resumo(p):
    """Totais por produto (unidade do estoque), peso e as listas de peças para o plano de corte."""
    por_produto, linhas = {}, []
    peso_total, sem_peso = ZERO, 0
    for x in p.itens:
        if x.status == "ignorado":
            continue
        q, aviso = quantidade_estoque(x) if x.status == "ligado" else (None, "")
        kg = peso(x)
        if kg is None:
            sem_peso += 1
        else:
            peso_total += kg
        linhas.append({"x": x, "qtd": q, "aviso": aviso, "kg": kg})
        if x.status == "ligado" and q is not None:
            t = por_produto.setdefault(x.produto.id, {"p": x.produto, "qtd": ZERO, "kg": ZERO, "pecas": [],
                                                      "posicoes": []})
            t["qtd"] += q
            t["kg"] += kg or ZERO
            if x.posicao:
                t["posicoes"].append(x.posicao)
            if x.produto.formato == "longo" and x.comprimento_mm and x.quantidade:
                t["pecas"].append((int(Decimal(x.comprimento_mm)), int(Decimal(x.quantidade))))
    for t in por_produto.values():
        t["texto_corte"] = "\n".join(f"{mm}mm x {n}" for mm, n in t["pecas"])
        custo = Decimal(t["p"].custo_medio) if t["p"].custo_medio else None
        t["custo"] = (custo * t["qtd"]).quantize(CENTAVO, ROUND_HALF_UP) if custo else None
    return {"linhas": linhas, "produtos": sorted(por_produto.values(), key=lambda t: t["p"].nome_tecnico),
            "peso": peso_total, "sem_peso": sem_peso,
            "pendentes": sum(1 for x in p.itens if x.status == "pendente"),
            "custo": sum((t["custo"] for t in por_produto.values() if t["custo"]), ZERO)}


# ---------- ajustes da pessoa ----------
def ligar(p, x, produto):
    if x.projeto_id != p.id:
        raise ErroProjeto("Item inválido.")
    x.produto, x.como, x.status = produto, "manual", "ligado"
    q, aviso = quantidade_estoque(x)
    if q is None:
        x.status = "pendente"
        raise ErroProjeto(f"{x.descricao}: {aviso}. Corrija a quantidade/medida do item.")


def editar(p, x, f):
    """Corrige peças, unidade e medidas lidas (a IA pode errar uma cota)."""
    from erp.util import dinheiro
    try:
        for campo, casas in (("quantidade", MILESIMO), ("comprimento_mm", Decimal("0.1")),
                             ("largura_mm", Decimal("0.1"))):
            texto = (f.get(f"{campo}_{x.id}") or "").strip()
            if f"{campo}_{x.id}" in f:
                v = dinheiro(texto, casas) if texto else None
                if v is not None and v <= 0:
                    raise ValueError
                setattr(x, campo, v)
    except (ValueError, ArithmeticError):
        raise ErroProjeto(f"{x.descricao}: confira peças e medidas (números maiores que zero).")
    if f"unidade_{x.id}" in f:
        x.unidade = (f.get(f"unidade_{x.id}") or "").strip().upper()[:12]


# ---------- levar para o orçamento e para a cotação ----------
def para_orcamento(p, autor=""):
    """Linhas de material do orçamento da OS a partir do projeto: um por produto (quantidade do projeto, custo atual
    do cadastro); itens pendentes entram só com a descrição para você completar o valor. Linha do mesmo produto que
    já estava no orçamento tem a quantidade trocada pela do projeto. Devolve (novas, atualizadas)."""
    from erp.services import estoque
    o = p.os
    almox.exigir_aberta(o)
    r = resumo(p)
    novas = atualizadas = 0
    for t in r["produtos"]:
        linha = next((i for i in o.orcamento if i.grupo == "material" and i.produto_id == t["p"].id), None)
        if linha:
            linha.quantidade = t["qtd"]
            atualizadas += 1
            continue
        o.orcamento.append(OSOrcamentoItem(os_id=o.id, grupo="material", descricao=t["p"].nome_tecnico[:200],
                                           unidade=t["p"].unidade, quantidade=t["qtd"], produto=t["p"],
                                           valor_unitario=(estoque.custo_atual(t["p"]) or ZERO).quantize(QUATRO)))
        novas += 1
    for l in r["linhas"]:
        x = l["x"]
        if x.status != "pendente":
            continue
        desc = (f"{x.posicao} · " if x.posicao else "") + x.descricao
        if any(i.descricao == desc[:200] for i in o.orcamento):
            continue
        q = Decimal(x.quantidade) if x.quantidade else Decimal(1)
        if x.comprimento_mm and x.unidade in ("PC", ""):
            desc = f"{desc} ({Decimal(x.comprimento_mm).normalize():f} mm)"
        o.orcamento.append(OSOrcamentoItem(os_id=o.id, grupo="material", descricao=desc[:200],
                                           unidade=(x.unidade or "UN")[:6], quantidade=q, valor_unitario=ZERO))
        novas += 1
    almox.registrar(o, "orcamento", f"Orçamento preenchido pelo projeto {p.nome}: {novas} linha(s) nova(s), "
                                    f"{atualizadas} atualizada(s)", autor)
    return novas, atualizadas


def para_cotacao(p, autor="", descontar_estoque=True):
    """Cotação de compra com os materiais do projeto (os pendentes vão como linhas pendentes da cotação)."""
    from erp.services.cotacao_ia import _descontar_estoque, _incluir_linha, svc_link_precos
    o = p.os
    c = svc_cotacao.nova(o, autor)
    c.lista_nome = f"projeto {p.nome}"[:160]
    c.lista_obs = p.resumo or ""
    for n, x in enumerate([x for x in p.itens if x.status != "ignorado"], start=1):
        medida = ""
        if x.comprimento_mm:
            medida = f" × {Decimal(x.comprimento_mm).normalize():f} mm" + (
                f" × {Decimal(x.largura_mm).normalize():f} mm" if x.largura_mm else "")
        linha = CotacaoLinha(ordem=n, descricao=((f"{x.posicao} · " if x.posicao else "") + x.descricao)[:300],
                             quantidade=x.quantidade, unidade=x.unidade,
                             especificacao=x.especificacao, etapa=x.etapa, urgente=False,
                             observacao=((x.observacao + " · " if x.observacao else "") + medida.strip(" ×"))[:300],
                             status="pendente", produto=x.produto)
        c.linhas.append(linha)
        q, aviso = quantidade_estoque(x) if x.status == "ligado" else (None, "escolha o produto")
        if q is not None:
            _incluir_linha(c, linha, x.produto, q, x.como or "projeto")
        else:
            linha.observacao = cotacao_ia._juntar(linha.observacao, aviso)
    if descontar_estoque:
        _descontar_estoque(c)
    svc_link_precos(c)
    almox.registrar(o, "cotacao", f"Cotação #{c.numero} gerada do projeto {p.nome}", autor)
    return c
