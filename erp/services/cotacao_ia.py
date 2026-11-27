"""IA de cotação: lê a lista de materiais do cliente (PDF, foto, planilha ou texto), traduz para a descrição técnica
do cadastro, monta a cotação da OS, calcula a prioridade de cada item, mostra onde cada item sai mais barato e
pesquisa preços de referência na internet (sob demanda).

A IA só sugere: o que ela não liga com segurança fica "pendente" para a pessoa escolher o produto, e preço da
internet é referência (não entra no pedido de compra sem passar pela matriz de preços).

Ler a lista e pesquisar preços pode levar alguns minutos, mais que o limite de uma página no servidor. Por isso o
trabalho roda em segundo plano: a cotação guarda a situação ("lendo a lista", "pesquisando preços", "erro: ...") e a
página se atualiza sozinha até terminar."""
import base64
import io
import json
import os
import threading
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from flask import current_app

from erp.models import Cotacao, CotacaoLinha, CotacaoReferencia, OSAnexo, Produto, agora_utc, db
from erp.services import almox, anexos, correspondencia
from erp.services import cotacao as svc
from erp.services.correspondencia import ErroIA
from erp.tenant import usar_empresa
from erp.util import CENTAVO, MILESIMO, ZERO, hoje

ETAPAS = {"estrutura": "Estrutura", "fixacao": "Fixação", "acabamento": "Acabamento", "consumivel": "Consumível",
          "outro": "Outro"}
PESO_ETAPA = {"estrutura": 3, "fixacao": 2}  # o resto vale 1
LIMITE_LINHAS = 300
LIMITE_PESQUISA = 15  # itens por pesquisa na internet (custo e tempo)
TEMPO_MAXIMO = timedelta(minutes=12)  # depois disso o trabalho em segundo plano é dado como perdido
LEITURA = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
           ".webp": "image/webp", ".xlsx": "xlsx", ".csv": "texto", ".txt": "texto"}


class ErroLista(Exception):
    pass


# ---------- trabalho em segundo plano ----------
def ocupada(c):
    """A IA está trabalhando nesta cotação agora?"""
    if not c.ia_situacao or c.ia_situacao.startswith("erro"):
        return False
    return bool(c.ia_inicio) and agora_utc() - c.ia_inicio < TEMPO_MAXIMO


def situacao(c):
    """Texto para a tela: trabalho em andamento, erro do último trabalho ou nada."""
    if not c.ia_situacao:
        return None
    if c.ia_situacao.startswith("erro") or ocupada(c):
        return c.ia_situacao
    return "erro: a IA não terminou o trabalho (o servidor pode ter reiniciado). Tente de novo."


def _iniciar(c, texto):
    if ocupada(c):
        raise ErroIA(f"A IA ainda está {c.ia_situacao} nesta cotação; aguarde terminar.")
    c.ia_situacao, c.ia_inicio = texto, agora_utc()


def _rodar(cid, funcao, *args):
    """Roda `funcao(cotacao, *args)` fora da requisição (numa thread), com a empresa da cotação. Nos testes
    (IA_SINCRONO) roda na hora."""
    app = current_app._get_current_object()
    eid = db.session.get(Cotacao, cid).empresa_id
    db.session.commit()

    def trabalho():
        c = db.session.get(Cotacao, cid)
        try:
            funcao(c, *args)
            c.ia_situacao = ""
            db.session.commit()
        except Exception as e:  # o erro fica na cotação, para a pessoa ver
            db.session.rollback()
            conhecido = isinstance(e, (ErroIA, ErroLista, svc.ErroCotacao, almox.ErroAlmox, anexos.ErroAnexo))
            if not conhecido:
                app.logger.exception("IA de cotação")
            c = db.session.get(Cotacao, cid)
            c.ia_situacao = ("erro: " + (str(e) if conhecido else "falha inesperada; tente de novo"))[:300]
            db.session.commit()

    def em_thread():
        with app.app_context(), usar_empresa(eid):
            try:
                trabalho()
            finally:
                db.session.remove()

    if app.config.get("IA_SINCRONO"):
        with usar_empresa(eid):
            trabalho()
    else:
        threading.Thread(target=em_thread, daemon=True, name=f"ia-cotacao-{cid}").start()


# ---------- leitura da lista ----------
SISTEMA_LISTA = """Você é o comprador técnico de uma metalúrgica (estruturas, caldeiraria, serralheria). Recebe a \
lista de materiais que o cliente mandou para uma obra (PDF, foto de papel, planilha ou texto) e transcreve CADA \
material, em português do Brasil, para que o sistema cote tudo o que a obra vai precisar.

Para cada item:
- descricao: o material com a nomenclatura técnica padrão de almoxarifado: tipo + medidas + especificação. Exemplos: \
"CANTONEIRA ABAS IGUAIS 1 X 1/8 ASTM A36", "CHAPA 3/16 1200X3000 A36", "TUBO QUADRADO 40X40 #18", "BARRA CHATA \
1.1/2 X 1/4", "PERFIL U ENRIJECIDO 100X50X17 #14", "PARAFUSO SEXTAVADO 1/2 X 1.1/2 GALVANIZADO", "ELETRODO E6013 \
3,25MM", "DISCO DE CORTE 7 POL". Traduza apelidos do cliente ("L 1x1/8" = cantoneira; "metalon" = tubo; "ferro \
chato" = barra chata; "ferro redondo" = barra redonda). Não invente medida que não está na lista.
- quantidade e unidade: como estão na lista (ex.: 12 BR, 72 M, 350 KG, 4 PC, 2 CX). Barras: unidade "BR". Se a lista \
der peças com comprimento (ex.: 8 peças de 2,5 m), some em metros (20 M). Sem quantidade, use null.
- especificacao: norma/qualidade/acabamento se houver (ASTM A36, SAE 1020, galvanizado a fogo, inox 304), senão "".
- etapa: "estrutura" (perfis, cantoneiras, tubos, chapas, vigas, barras), "fixacao" (parafusos, porcas, arruelas, \
chumbadores, eletrodos e arames de solda), "acabamento" (tintas, primer, galvanização, thinner), "consumivel" \
(discos, lixas, brocas, gás) ou "outro".
- urgente: true só se a lista marcar o item como urgente/prioritário/"para ontem".
- observacao: o que importa para a compra (onde vai na obra, "cliente fornece", alternativa aceita), senão "".

Junte linhas repetidas do mesmo material somando a quantidade. Ignore cabeçalho, totais, preços e itens de mão de \
obra ou serviço (montagem, frete, pintura feita por terceiro). Em observacoes, escreva em até 3 linhas o que for \
geral da lista (obra, prazo, local de entrega, exigências do cliente) ou "" se não houver."""

FORMATO_LISTA = {
    "type": "object",
    "properties": {
        "itens": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "descricao": {"type": "string"},
                "quantidade": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                "unidade": {"type": "string"},
                "especificacao": {"type": "string"},
                "etapa": {"type": "string", "enum": list(ETAPAS)},
                "urgente": {"type": "boolean"},
                "observacao": {"type": "string"}},
            "required": ["descricao", "quantidade", "unidade", "especificacao", "etapa", "urgente", "observacao"],
            "additionalProperties": False}},
        "observacoes": {"type": "string"}},
    "required": ["itens", "observacoes"], "additionalProperties": False}


def _texto_planilha(conteudo):
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True)
    except Exception:
        raise ErroLista("Não consegui abrir a planilha (use .xlsx).")
    linhas = []
    for ws in wb.worksheets[:5]:
        linhas.append(f"# aba {ws.title}")
        for row in ws.iter_rows(values_only=True):
            valores = ["" if v is None else str(v).strip() for v in row]
            if any(valores):
                linhas.append("\t".join(valores).rstrip())
            if len(linhas) > 1500:
                break
    return "\n".join(linhas)


def _texto(conteudo):
    for cod in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return conteudo.decode(cod)
        except UnicodeDecodeError:
            continue
    return conteudo.decode("utf-8", "replace")


def conteudo_para_ia(nome, conteudo, texto=""):
    """Blocos de conteúdo para a IA a partir do arquivo (PDF, foto, planilha, texto) e/ou do texto colado."""
    blocos = []
    if conteudo:
        ext = os.path.splitext(nome or "")[1].lower()
        tipo = LEITURA.get(ext)
        if not tipo:
            raise ErroLista("Envie a lista em PDF, foto (JPG, PNG), planilha (.xlsx), CSV ou texto. "
                            "Documento do Word: salve como PDF.")
        if tipo == "application/pdf":
            if len(conteudo) > 30 * 1024 * 1024:
                raise ErroLista("PDF muito grande (máx. 30 MB).")
            blocos.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                           "data": base64.b64encode(conteudo).decode()}})
        elif tipo.startswith("image/"):
            conteudo, tipo, _ = anexos._reduzir_foto(conteudo, tipo)
            if len(conteudo) > 4 * 1024 * 1024:
                raise ErroLista("Foto muito grande; tire outra com menos resolução.")
            blocos.append({"type": "image", "source": {"type": "base64", "media_type": tipo,
                                                        "data": base64.b64encode(conteudo).decode()}})
        elif tipo == "xlsx":
            blocos.append({"type": "text", "text": "Planilha do cliente (uma linha por linha da planilha, colunas "
                                                   "separadas por tabulação):\n" + _texto_planilha(conteudo)})
        else:
            blocos.append({"type": "text", "text": "Lista do cliente:\n" + _texto(conteudo)[:60000]})
    if (texto or "").strip():
        blocos.append({"type": "text", "text": "Lista/observações digitadas:\n" + texto.strip()[:20000]})
    if not blocos:
        raise ErroLista("Envie o arquivo da lista ou cole o texto.")
    blocos.append({"type": "text", "text": "Transcreva todos os materiais desta lista."})
    return blocos


def ler_lista(blocos):
    """Chama a IA. Devolve (itens, observações)."""
    r = correspondencia.chamar(SISTEMA_LISTA, [{"role": "user", "content": blocos}], max_tokens=16000,
                               timeout=600.0,
                               output_config={"format": {"type": "json_schema", "schema": FORMATO_LISTA}})
    texto = "".join(b.text for b in r.content if b.type == "text")
    if r.stop_reason == "max_tokens":
        raise ErroIA("A lista é grande demais para uma leitura só; divida o arquivo em partes.")
    try:
        dados = json.loads(texto)
    except ValueError:
        raise ErroIA("A IA devolveu a lista em formato inesperado; tente de novo.")
    itens = [i for i in dados.get("itens", []) if (i.get("descricao") or "").strip()][:LIMITE_LINHAS]
    if not itens:
        raise ErroLista("A IA não achou materiais nesta lista.")
    return itens, (dados.get("observacoes") or "").strip()


def _quantidade(valor):
    if valor is None:
        return None
    try:
        q = Decimal(str(valor)).quantize(MILESIMO, ROUND_HALF_UP)
    except ArithmeticError:
        return None
    return q if 0 < q < 10_000_000 else None


def converter(p, quantidade, unidade, descricao=""):
    """Quantidade da lista (na unidade do cliente) → unidade do nosso estoque. Devolve (qtd, aviso)."""
    if quantidade is None:
        return None, "lista sem quantidade"
    if not (unidade or "").strip():
        return quantidade, ""
    fator, explicacao = almox.fator_sugerido(p, unidade, descricao)
    if fator is None:
        return None, f"converter {unidade} para {p.unidade}: {explicacao}"
    return (quantidade * fator).quantize(MILESIMO, ROUND_HALF_UP), ("" if fator == 1 else explicacao)


def _incluir_linha(c, linha, p, q, como):
    item = svc.incluir(c, p, q)
    db.session.flush()
    if linha.etapa and (not item.etapa or PESO_ETAPA.get(linha.etapa, 1) > PESO_ETAPA.get(item.etapa, 1)):
        item.etapa = linha.etapa
    item.urgente = item.urgente or linha.urgente
    linha.produto, linha.item_id, linha.status, linha.como = p, item.id, "incluido", como
    return item


def montar(c, itens, observacoes="", descontar_estoque=False):
    """Grava as linhas lidas na cotação e liga cada uma a um produto do cadastro: primeiro pelas regras de
    correspondência (as mesmas da nota fiscal), o que ficar em dúvida vai para a IA escolher entre os candidatos.
    Linha sem produto seguro ou sem conversão de unidade fica pendente."""
    produtos = Produto.query.filter(Produto.ativo.is_(True)).all()
    base = len(c.linhas)
    linhas = []
    for n, it in enumerate(itens):
        desc = " ".join(it["descricao"].split())[:300]
        esp = " ".join((it.get("especificacao") or "").split())[:200]
        linha = CotacaoLinha(ordem=base + n + 1, descricao=desc, quantidade=_quantidade(it.get("quantidade")),
                             unidade=(it.get("unidade") or "").strip().upper()[:12], especificacao=esp,
                             etapa=it.get("etapa") if it.get("etapa") in ETAPAS else "outro",
                             urgente=bool(it.get("urgente")), observacao=(it.get("observacao") or "")[:300],
                             status="pendente")
        c.linhas.append(linha)
        linhas.append(linha)
    if observacoes:
        c.lista_obs = ((c.lista_obs + "\n") if c.lista_obs else "") + observacoes[:2000]
    escolhas, duvida = {}, []
    for k, linha in enumerate(linhas):
        busca = linha.descricao if linha.especificacao.upper() in linha.descricao.upper() \
            else f"{linha.descricao} {linha.especificacao}"
        cands = correspondencia.candidatos(busca, produtos=produtos)
        p = correspondencia.automatico(cands)
        if p:
            escolhas[k] = (p, "regra")
        elif cands:
            duvida.append({"indice": k, "descricao": busca, "unidade": linha.unidade, "codigo": ""})
    if duvida and correspondencia.ia_ligada():
        try:
            for k, (p, confianca, _) in correspondencia.sugerir_com_ia(duvida, produtos).items():
                if confianca in ("alta", "media"):
                    escolhas[k] = (p, "ia")
        except ErroIA:
            pass  # sem a ajuda, as linhas em dúvida ficam pendentes
    for k, linha in enumerate(linhas):
        if k not in escolhas:
            linha.observacao = _juntar(linha.observacao, "sem produto no cadastro: escolha ou cadastre")
            continue
        p, como = escolhas[k]
        q, aviso = converter(p, linha.quantidade, linha.unidade, linha.descricao)
        linha.produto = p
        if q is None:
            linha.como = como
            linha.observacao = _juntar(linha.observacao, aviso)
            continue
        _incluir_linha(c, linha, p, q, como)
        if aviso:
            linha.observacao = _juntar(linha.observacao, aviso)
    if descontar_estoque:
        _descontar_estoque(c)
    svc_link_precos(c)
    return linhas


def _juntar(a, b):
    return ((a + " · ") if a else "")[:150] + b[:150]


def _descontar_estoque(c):
    """Compra só o que falta: tira de cada item o que está disponível no estoque para esta OS."""
    for item in list(c.itens):
        livre = max(almox.disponivel(item.produto, c.os), ZERO)
        if not livre:
            continue
        resta = Decimal(item.quantidade) - livre
        for linha in c.linhas:
            if linha.item_id == item.id:
                linha.observacao = _juntar(linha.observacao, f"estoque livre: {livre.normalize():f} "
                                                              f"{item.produto.unidade}")
        if resta <= 0:
            for linha in c.linhas:
                if linha.item_id == item.id:
                    linha.item_id, linha.status = None, "ignorado"
                    linha.observacao = _juntar(linha.observacao, "o estoque cobre")
            c.itens.remove(item)
        else:
            item.quantidade = resta


def svc_link_precos(c):
    """Itens novos recebem o último preço conhecido dos fornecedores que já estão na cotação."""
    from erp.models import CotacaoPreco
    db.session.flush()
    for x in c.fornecedores:
        for i in c.itens:
            if any(pr.fornecedor_id == x.fornecedor_id for pr in i.precos):
                continue
            link = next((l for l in i.produto.custos if l.fornecedor_id == x.fornecedor_id), None)
            if link:
                i.precos.append(CotacaoPreco(fornecedor_id=x.fornecedor_id, preco=link.preco_compra,
                                             ipi_pct=link.ipi_pct))


def _ler_e_montar(c, anexo_id, texto, descontar):
    conteudo, nome = None, ""
    if anexo_id:
        a = db.session.get(OSAnexo, anexo_id)
        conteudo, nome = a.conteudo, a.nome
    itens, obs = ler_lista(conteudo_para_ia(nome, conteudo, texto))
    montar(c, itens, obs, descontar)
    n = sum(1 for l in c.linhas if l.status == "incluido")
    pend = sum(1 for l in c.linhas if l.status == "pendente")
    almox.registrar(c.os, "cotacao", f"Cotação #{c.numero}: IA leu a lista {c.lista_nome or ''} "
                                     f"({n} incluído(s), {pend} pendente(s))".replace("  ", " "), "IA")


def importar(o, nome, conteudo, texto="", autor="", descontar_estoque=False, c=None):
    """Cria (ou usa) a cotação da OS, guarda o arquivo como anexo da OS e põe a IA para ler a lista em segundo
    plano. Devolve a cotação."""
    if not correspondencia.ia_ligada():
        raise ErroIA("IA desligada: configure ANTHROPIC_API_KEY.")
    if conteudo:
        ext = os.path.splitext(nome or "")[1].lower()
        if ext not in LEITURA:
            raise ErroLista("Envie a lista em PDF, foto (JPG, PNG), planilha (.xlsx), CSV ou texto.")
    elif not (texto or "").strip():
        raise ErroLista("Envie o arquivo da lista ou cole o texto.")
    if c is None:
        c = svc.nova(o, autor)
    elif c.status != "aberta":
        raise svc.ErroCotacao("Esta cotação já foi fechada.")
    _iniciar(c, "lendo a lista")
    anexo_id = None
    if conteudo:
        a = anexos.anexar(o, nome, conteudo, f"Lista do cliente (cotação #{c.numero})", autor)
        db.session.flush()
        anexo_id = a.id
        c.lista_nome = a.nome[:160]
    else:
        c.lista_nome = c.lista_nome or "texto colado"
    _rodar(c.id, _ler_e_montar, anexo_id, texto, descontar_estoque)
    return c


def ligar_linha(c, linha, p, quantidade, autor=""):
    """A pessoa escolhe o produto de uma linha pendente e a quantidade na unidade do estoque."""
    if linha.cotacao_id != c.id or c.status != "aberta":
        raise svc.ErroCotacao("Linha inválida.")
    if quantidade is None or quantidade <= 0:
        raise svc.ErroCotacao(f"Informe a quantidade em {p.unidade}.")
    if linha.item_id:
        desfazer_linha(c, linha)
    _incluir_linha(c, linha, p, quantidade, "manual")
    svc_link_precos(c)


def desfazer_linha(c, linha):
    """Tira a quantidade da linha do item da cotação (o item some se ficar zerado)."""
    item = next((i for i in c.itens if i.id == linha.item_id), None)
    if item:
        q = _qtd_da_linha(linha, item)
        if q is not None and Decimal(item.quantidade) - q > 0 and \
                sum(1 for l in c.linhas if l.item_id == item.id) > 1:
            item.quantidade = Decimal(item.quantidade) - q
        else:
            for outra in c.linhas:
                if outra.item_id == item.id and outra is not linha:
                    outra.item_id, outra.status = None, "pendente"
            c.itens.remove(item)
    linha.item_id, linha.status = None, "pendente"


def _qtd_da_linha(linha, item):
    q, _ = converter(item.produto, linha.quantidade, linha.unidade, linha.descricao) if linha.quantidade else (None, "")
    return q


# ---------- prioridade ----------
def prioridade(item, o, livre=None, d=None):
    """Nota de prioridade de compra do item (regras simples, todas visíveis): etapa da obra (estrutura 3, fixação 2,
    outras 1), +2 sem estoque livre para a OS, +1 entrega da OS em até 14 dias (+2 se atrasada), +1 marcado urgente
    na lista. Alta ≥ 5, Média 3–4, Baixa ≤ 2. Devolve (nota, nível, motivos)."""
    d = d or hoje()
    nota = PESO_ETAPA.get(item.etapa, 1)
    motivos = [ETAPAS.get(item.etapa, "sem etapa") if item.etapa else "sem etapa"]
    livre = max(almox.disponivel(item.produto, o), ZERO) if livre is None else livre
    if livre <= 0:
        nota += 2
        motivos.append("sem estoque livre")
    elif livre < Decimal(item.quantidade):
        nota += 1
        motivos.append("estoque cobre só parte")
    if o.previsao:
        dias = (o.previsao - d).days
        if dias < 0:
            nota += 2
            motivos.append(f"OS atrasada {-dias} dia(s)")
        elif dias <= 14:
            nota += 1
            motivos.append(f"entrega em {dias} dia(s)")
    if item.urgente:
        nota += 1
        motivos.append("urgente na lista")
    nivel = "alta" if nota >= 5 else ("media" if nota >= 3 else "baixa")
    return nota, nivel, motivos


def prioridades(c):
    """{item_id: (nota, nível, motivos)}"""
    d = hoje()
    return {i.id: prioridade(i, c.os, d=d) for i in c.itens}


# ---------- onde cada item sai mais barato ----------
def mais_baratos(c, m=None):
    """Para cada item, o menor preço entre os fornecedores da matriz (com IPI) e as referências da internet.
    Devolve {"linhas": [...] da maior economia para a menor, "total": soma dos menores, "economia": total}."""
    m = m or svc.matriz(c)
    nomes = {f.id: f.nome for f in m["fornecedores"]}
    linhas = []
    for l in m["linhas"]:
        i = l["i"]
        q = Decimal(i.quantidade)
        ofertas = []
        for fid, v in l["precos"].items():
            if fid in nomes:
                ofertas.append({"onde": nomes[fid], "tipo": "fornecedor", "unitario": v["total"] / q if q else ZERO,
                                "total": v["total"], "url": ""})
        for r in i.referencias:
            ofertas.append({"onde": r.loja, "tipo": "internet", "unitario": Decimal(r.preco),
                            "total": (Decimal(r.preco) * q).quantize(CENTAVO, ROUND_HALF_UP), "url": r.url or ""})
        if not ofertas:
            linhas.append({"i": i, "melhor": None, "ofertas": [], "economia": ZERO, "pior": None})
            continue
        ofertas.sort(key=lambda x: x["total"])
        melhor, pior = ofertas[0], ofertas[-1]
        linhas.append({"i": i, "melhor": melhor, "ofertas": ofertas, "pior": pior,
                       "economia": pior["total"] - melhor["total"]})
    com = [x for x in linhas if x["melhor"]]
    com.sort(key=lambda x: -x["economia"])
    return {"linhas": com, "sem_preco": [x for x in linhas if not x["melhor"]],
            "total": sum((x["melhor"]["total"] for x in com), ZERO),
            "economia": sum((x["economia"] for x in com), ZERO),
            "internet": sum(1 for x in com if x["melhor"]["tipo"] == "internet")}


# ---------- pesquisa de preços na internet ----------
SISTEMA_PRECOS = """Você é o comprador de uma metalúrgica no Brasil e pesquisa na internet preços ATUAIS de \
materiais em lojas brasileiras (distribuidores de aço, lojas de ferragens, materiais de construção, lojas online \
com entrega na região informada). Para cada item, procure 1 a 3 ofertas do MESMO material (mesmo tipo, medidas e \
especificação). Converta o preço para a unidade do estoque informada no item (ex.: barra de 6 m a R$ 90,00 = \
R$ 15,00 por M; chapa vendida por kg: use o peso informado; caixa com 100 parafusos a R$ 50 = R$ 0,50 por UN). \
Se não tiver certeza da conversão ou do material, não registre a oferta. Nunca invente preço, loja ou link: só o \
que você viu na pesquisa. Ao terminar, chame a ferramenta registrar_precos uma única vez com todas as ofertas \
encontradas (itens sem oferta confiável ficam de fora)."""

FERRAMENTA_PRECOS = {
    "name": "registrar_precos",
    "description": "Registra as ofertas encontradas na internet, com o preço já convertido para a unidade do "
                   "estoque de cada item. Chame uma vez, no final, com todas as ofertas.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"ofertas": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "item_id": {"type": "integer", "description": "id do item informado na lista"},
                "loja": {"type": "string"},
                "url": {"type": "string", "description": "link da página da oferta"},
                "preco_unidade_estoque": {"type": "number", "description": "R$ por unidade do estoque do item"},
                "como_anunciado": {"type": "string", "description": "ex.: R$ 89,90 a barra de 6 m"},
                "observacao": {"type": "string", "description": "frete, pedido mínimo, cidade da loja, ou \"\""}},
            "required": ["item_id", "loja", "url", "preco_unidade_estoque", "como_anunciado", "observacao"],
            "additionalProperties": False}}},
        "required": ["ofertas"], "additionalProperties": False}}


def _descrever_item(i):
    p = i.produto
    partes = [f"item_id {i.id}: {p.nome_tecnico}"]
    if p.norma and p.norma not in p.nome_tecnico:
        partes.append(f"norma {p.norma}")
    partes.append(f"quantidade {Decimal(i.quantidade).normalize():f} {p.unidade} (unidade do estoque: {p.unidade})")
    if p.comprimento_padrao:
        partes.append(f"barra/chapa inteira {Decimal(p.comprimento_padrao).normalize():f} m"
                      + (f" x {Decimal(p.largura_padrao).normalize():f} m" if p.largura_padrao else ""))
    if p.peso_unitario:
        partes.append(f"peso {Decimal(p.peso_unitario).normalize():f} kg/{'m²' if p.formato == 'plano' else 'm'}")
    return "- " + "; ".join(partes)


def itens_para_pesquisa(c, ids=None):
    """Os itens a pesquisar: os escolhidos, ou (sem escolha) os de maior prioridade, até LIMITE_PESQUISA."""
    itens = [i for i in c.itens if not ids or i.id in ids]
    if not ids:
        notas = prioridades(c)
        itens.sort(key=lambda i: -notas[i.id][0])
    return itens[:LIMITE_PESQUISA]


def _regiao(c):
    from erp.models import Empresa
    e = db.session.get(Empresa, c.empresa_id)
    uf = (e.uf if e else "") or ""
    cidade = ""
    if e and e.endereco:
        partes = [x.strip() for x in e.endereco.replace(" - ", ",").split(",") if x.strip()]
        cidade = next((x for x in reversed(partes) if not any(ch.isdigit() for ch in x) and len(x) > 2
                       and x.upper() != uf.upper()), "")
    return cidade, uf


def _pesquisar(c, ids):
    itens = itens_para_pesquisa(c, ids)
    if not itens:
        raise svc.ErroCotacao("Inclua itens na cotação antes de pesquisar preços.")
    cidade, uf = _regiao(c)
    local = ", ".join(x for x in (cidade, uf) if x) or "Brasil"
    texto = (f"Pesquise preços para estes itens (região da empresa: {local}; prefira lojas da região ou que "
             f"entreguem lá):\n" + "\n".join(_descrever_item(i) for i in itens))
    busca = {"type": "web_search_20260209", "name": "web_search", "max_uses": max(5, 2 * len(itens))}
    localizacao = {"type": "approximate", "country": "BR", "timezone": "America/Sao_Paulo"}
    if cidade:
        localizacao["city"] = cidade[:60]
    if uf:
        localizacao["region"] = uf
    busca["user_location"] = localizacao
    mensagens = [{"role": "user", "content": texto}]
    ofertas = None
    for _ in range(6):  # a busca pode pausar o turno; reenviar continua de onde parou
        r = correspondencia.chamar(SISTEMA_PRECOS, mensagens, max_tokens=16000, timeout=600.0,
                                   tools=[busca, FERRAMENTA_PRECOS])
        uso = next((b for b in r.content if b.type == "tool_use" and b.name == "registrar_precos"), None)
        if uso:
            ofertas = (uso.input or {}).get("ofertas", [])
            break
        if r.stop_reason != "pause_turn":
            break
        mensagens = [mensagens[0], {"role": "assistant", "content": r.content}]
    if ofertas is None:
        raise ErroIA("A IA não conseguiu concluir a pesquisa de preços; tente de novo com menos itens.")
    registrar_ofertas(c, itens, ofertas)


def registrar_ofertas(c, itens, ofertas):
    """Troca as referências da internet dos itens pesquisados pelas ofertas novas (só de itens enviados e com
    preço positivo e link http)."""
    por_id = {i.id: i for i in itens}
    for i in itens:
        i.referencias.clear()
    quando = agora_utc()
    n = 0
    for o in ofertas:
        i = por_id.get(o.get("item_id"))
        try:
            preco = Decimal(str(o.get("preco_unidade_estoque"))).quantize(Decimal("0.0001"), ROUND_HALF_UP)
        except (ArithmeticError, ValueError):
            continue
        url = (o.get("url") or "").strip()
        if not i or not (0 < preco < 10_000_000) or not (o.get("loja") or "").strip():
            continue
        if url and not url.startswith(("https://", "http://")):
            url = ""
        if len([r for r in i.referencias]) >= 3:
            continue
        i.referencias.append(CotacaoReferencia(loja=o["loja"].strip()[:120], url=url[:500], preco=preco,
                                               original=(o.get("como_anunciado") or "")[:200],
                                               observacao=(o.get("observacao") or "")[:300], pesquisado_em=quando))
        n += 1
    c.precos_web_em = quando
    almox.registrar(c.os, "cotacao", f"Cotação #{c.numero}: pesquisa na internet, {n} preço(s) de referência "
                                     f"para {len(itens)} item(ns)", "IA")
    return n


def pesquisar_precos(c, ids=None, autor=""):
    if not correspondencia.ia_ligada():
        raise ErroIA("IA desligada: configure ANTHROPIC_API_KEY.")
    if c.status != "aberta":
        raise svc.ErroCotacao("Esta cotação já foi fechada.")
    if not c.itens:
        raise svc.ErroCotacao("Inclua itens na cotação antes de pesquisar preços.")
    _iniciar(c, "pesquisando preços na internet")
    _rodar(c.id, _pesquisar, list(ids or []))


def usar_referencia(c, r, autor=""):
    """Leva o preço da internet para a matriz, como cotação de um fornecedor (cadastrado na hora se preciso)."""
    from erp.models import CotacaoPreco, Fornecedor
    item = next((i for i in c.itens if i.id == r.item_id), None)
    if not item or c.status != "aberta":
        raise svc.ErroCotacao("Referência inválida.")
    f = Fornecedor.query.filter(db.func.lower(Fornecedor.nome) == r.loja.lower()).first()
    if f is None:
        f = Fornecedor(nome=r.loja[:160], site=(r.url or "")[:200],
                       observacoes="Cadastrado da pesquisa de preços na internet.")
        db.session.add(f)
        db.session.flush()
    if not any(x.fornecedor_id == f.id for x in c.fornecedores):
        svc.adicionar_fornecedor(c, f)
    atual = next((pr for pr in item.precos if pr.fornecedor_id == f.id), None)
    if atual:
        atual.preco = r.preco
    else:
        item.precos.append(CotacaoPreco(fornecedor_id=f.id, preco=r.preco, ipi_pct=ZERO))
    return f
