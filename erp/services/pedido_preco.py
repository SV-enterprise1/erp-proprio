"""Pedido de preço automático: cada fornecedor da cotação recebe um link próprio (por WhatsApp ou e-mail).

No link, sem login, o fornecedor vê só os itens da cotação (sem cliente, sem OS, sem o preço dos outros) e digita
preço, IPI, frete, prazo e condição, ou envia o orçamento dele (PDF, foto, planilha) e a IA lê. Os preços caem
direto na matriz da cotação, marcados com a origem (fornecedor pelo link, ou IA). A resposta que chega por fora
(WhatsApp, e-mail) também pode ser enviada para a IA ler, na própria cotação.

E-mail automático só com SMTP configurado (SMTP_HOST etc.); sem ele, o botão abre o e-mail pronto no computador.
O link vale enquanto a cotação estiver aberta."""
import json
import os
import re
import secrets
import smtplib
from decimal import ROUND_HALF_UP, Decimal
from email.message import EmailMessage
from urllib.parse import quote

from flask import current_app, url_for

from erp.models import CotacaoFornecedor, CotacaoPreco, Empresa, OSAnexo, agora_utc, db
from erp.services import almox, anexos, correspondencia, segundo_plano
from erp.services import cotacao as svc
from erp.services import cotacao_ia
from erp.services.correspondencia import ErroIA
from erp.tenant import definir_empresa
from erp.util import CENTAVO, ZERO, dinheiro, ler_prazos

QUATRO_CASAS = Decimal("0.0001")


class ErroPedido(Exception):
    pass


# ---------- link e mensagens ----------
def garantir_token(x):
    if not x.token:
        x.token = secrets.token_urlsafe(32)
    return x.token


def link(x):
    return url_for("fornecedor.cotar", token=garantir_token(x), _external=True)


def mensagem(c, x, url):
    e = db.session.get(Empresa, c.empresa_id)
    return (f"Olá{', ' + x.fornecedor.contato.split()[0] if x.fornecedor.contato else ''}! A {e.nome} pede cotação "
            f"de {len(c.itens)} item(ns) (cotação #{c.numero}).\n\n"
            f"Pode responder por este link, digitando os preços ou enviando o seu orçamento em PDF/foto:\n{url}\n\n"
            "Obrigado!")


def numero_whatsapp(telefone):
    d = re.sub(r"\D", "", telefone or "")
    if d.startswith("0"):
        d = d.lstrip("0")
    if len(d) in (10, 11):
        d = "55" + d
    return d if len(d) >= 12 else ""


def whatsapp_url(x, texto):
    n = numero_whatsapp(x.fornecedor.telefone)
    return f"https://wa.me/{n}?text={quote(texto)}" if n else f"https://wa.me/?text={quote(texto)}"


def mailto_url(c, x, texto):
    return (f"mailto:{quote(x.fornecedor.email or '')}?subject={quote(f'Pedido de cotação #{c.numero}')}"
            f"&body={quote(texto)}")


def marcar_enviado(c, x, como, autor=""):
    garantir_token(x)
    x.pedido_em = agora_utc()
    almox.registrar(c.os, "cotacao", f"Cotação #{c.numero}: pedido de preço enviado a {x.fornecedor.nome} ({como})",
                    autor)


def email_ligado():
    return bool(current_app.config.get("SMTP_HOST"))


def enviar_email(c, x, autor=""):
    """Manda o pedido por e-mail pelo SMTP configurado. Levanta ErroPedido."""
    cfg = current_app.config
    if not email_ligado():
        raise ErroPedido("E-mail automático não configurado (SMTP_HOST).")
    destino = (x.fornecedor.email or "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", destino):
        raise ErroPedido(f"{x.fornecedor.nome}: cadastre um e-mail válido no fornecedor.")
    e = db.session.get(Empresa, c.empresa_id)
    msg = EmailMessage()
    msg["Subject"] = f"Pedido de cotação #{c.numero} - {e.nome}"
    msg["From"] = cfg.get("SMTP_REMETENTE") or cfg.get("SMTP_USUARIO")
    msg["To"] = destino
    msg.set_content(mensagem(c, x, link(x)) + "\n\n" + svc.texto_pedido_de_preco(c, x))
    try:
        with smtplib.SMTP(cfg["SMTP_HOST"], int(cfg.get("SMTP_PORTA") or 587), timeout=20) as s:
            s.starttls()
            if cfg.get("SMTP_USUARIO"):
                s.login(cfg["SMTP_USUARIO"], cfg.get("SMTP_SENHA") or "")
            s.send_message(msg)
    except (smtplib.SMTPException, OSError) as ex:
        raise ErroPedido(f"{x.fornecedor.nome}: o e-mail não saiu ({type(ex).__name__}). Confira o SMTP.")
    marcar_enviado(c, x, "e-mail", autor)


def situacao(x):
    if x.respondido_em:
        return "respondeu"
    if x.aberto_em:
        return "abriu"
    if x.pedido_em:
        return "enviado"
    return ""


# ---------- página do fornecedor (sem login) ----------
def achar(token):
    """O pedido pelo token do link (de qualquer empresa) e já filtra a sessão pela empresa dele. None se não
    existir."""
    if not token or len(token) < 20:
        return None
    x = db.session.execute(db.select(CotacaoFornecedor).filter_by(token=token),
                           execution_options={"todas_empresas": True}).scalar_one_or_none()
    if x is not None:
        definir_empresa(x.empresa_id)
    return x


def _preco(texto, nome):
    texto = (texto or "").strip()
    if not texto:
        return None
    try:
        v = dinheiro(texto, QUATRO_CASAS)
    except (ValueError, ArithmeticError):
        raise ErroPedido(f"{nome}: \"{texto[:20]}\" não é um preço (use 89,90).")
    if not 0 < v < 100_000_000:
        raise ErroPedido(f"{nome}: preço fora do esperado.")
    return v


def _pct(texto, nome):
    texto = (texto or "").strip()
    if not texto:
        return ZERO
    try:
        v = dinheiro(texto, CENTAVO)
    except (ValueError, ArithmeticError):
        raise ErroPedido(f"{nome}: IPI em % (ex.: 5).")
    if not 0 <= v <= 100:
        raise ErroPedido(f"{nome}: IPI entre 0 e 100%.")
    return v


def gravar_preco(item, fid, preco, ipi, origem, obs=""):
    atual = next((pr for pr in item.precos if pr.fornecedor_id == fid), None)
    if preco is None:
        if atual:
            item.precos.remove(atual)
        return
    if atual is None:
        atual = CotacaoPreco(fornecedor_id=fid, preco=preco)
        item.precos.append(atual)
    atual.preco, atual.ipi_pct, atual.origem, atual.obs = preco, ipi, origem, (obs or "")[:300]


def _condicoes(x, frete, condicao, prazo, validade):
    try:
        x.frete = dinheiro(frete, CENTAVO) if (frete or "").strip() else ZERO
        x.condicao = "/".join(map(str, ler_prazos(condicao)))
        x.prazo_entrega = int(prazo) if (prazo or "").strip() else None
        x.validade = int(validade) if (validade or "").strip() else None
    except (ValueError, ArithmeticError):
        raise ErroPedido("Confira frete (R$), condição de pagamento em dias (ex.: 28 ou 30/60), prazo e validade "
                         "(dias).")
    if x.frete < 0 or (x.prazo_entrega is not None and not 0 <= x.prazo_entrega <= 365) or (
            x.validade is not None and not 0 <= x.validade <= 365):
        raise ErroPedido("Confira frete, prazo e validade.")


def salvar_resposta(c, x, f):
    """O fornecedor digitou os preços no link. Campos preco_<item>, ipi_<item>, obs_<item>, frete, condicao,
    prazo, validade, observacoes."""
    if c.status != "aberta":
        raise ErroPedido("Esta cotação já foi encerrada.")
    for i in c.itens:
        nome = i.produto.nome_tecnico
        gravar_preco(i, x.fornecedor_id, _preco(f.get(f"preco_{i.id}"), nome), _pct(f.get(f"ipi_{i.id}"), nome),
                     "fornecedor", " ".join((f.get(f"obs_{i.id}") or "").split()))
    _condicoes(x, f.get("frete"), f.get("condicao"), f.get("prazo"), f.get("validade"))
    x.resposta_obs = (f.get("observacoes") or "").strip()[:2000]
    _respondeu(c, x, "pelo link")


def _respondeu(c, x, como):
    x.respondido_em = agora_utc()
    n = sum(1 for i in c.itens if any(pr.fornecedor_id == x.fornecedor_id for pr in i.precos))
    almox.registrar(c.os, "cotacao", f"Cotação #{c.numero}: {x.fornecedor.nome} respondeu {como} "
                                     f"({n} de {len(c.itens)} item(ns) com preço)", x.fornecedor.nome[:120])
    from erp.services import avisos, historico_preco
    acima = 0
    try:
        alertas, _ = historico_preco.alertas_cotacao(c, svc.matriz(c))
        acima = sum(1 for (iid, fid), a in alertas.items() if fid == x.fornecedor_id and a["tipo"] == "acima")
    except Exception:  # o aviso nunca atrapalha a resposta do fornecedor
        pass
    avisos.avisar("cotacao_resposta", f"{x.fornecedor.nome} respondeu a cotação #{c.numero}",
                  f"{n} de {len(c.itens)} item(ns) com preço {como}. OS {c.os.numero}."
                  + (f" Atenção: {acima} item(ns) acima do histórico." if acima else ""),
                  f"/compras/cotacoes/{c.id}#pedir", f"cotacao-{c.id}-{x.fornecedor_id}")


# ---------- orçamento do fornecedor lido pela IA ----------
SISTEMA = """Você é o comprador de uma metalúrgica. Recebe a lista de itens que pedimos em cotação (com o id, a \
descrição técnica, a quantidade e a NOSSA unidade de estoque) e a resposta/orçamento de um fornecedor (PDF, foto, \
planilha ou texto). Para cada item nosso, ache no orçamento o preço do mesmo material e converta para o preço por \
UNIDADE DO NOSSO ESTOQUE: barra de 6 m a R$ 90,00 = R$ 15,00 por M; preço por kg com nosso estoque em M: use o peso \
por metro informado; caixa com 100 a R$ 50,00 = R$ 0,50 por UN. Se o fornecedor cotou o total da linha, divida \
pela quantidade. Preço SEM IPI; o IPI vai em ipi_pct (0 se não houver). Se o item não foi cotado, se o material é \
diferente ou se não der para converter com segurança, preco_unidade_estoque = null e explique em observacao. Nunca \
invente preço. Leia também frete (R$, 0 se CIF/grátis, null se não informado), condição de pagamento em dias \
("28", "30/60/90", "0" à vista; "" se não informado), prazo de entrega em dias, validade em dias e observações \
gerais curtas."""

FORMATO = {
    "type": "object",
    "properties": {
        "precos": {"type": "array", "items": {
            "type": "object",
            "properties": {"item_id": {"type": "integer"},
                           "preco_unidade_estoque": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                           "ipi_pct": {"type": "number"},
                           "como_cotado": {"type": "string"},
                           "observacao": {"type": "string"}},
            "required": ["item_id", "preco_unidade_estoque", "ipi_pct", "como_cotado", "observacao"],
            "additionalProperties": False}},
        "frete": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "condicao": {"type": "string"},
        "prazo_entrega_dias": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "validade_dias": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "observacoes": {"type": "string"}},
    "required": ["precos", "frete", "condicao", "prazo_entrega_dias", "validade_dias", "observacoes"],
    "additionalProperties": False}


def _lista_itens(c):
    linhas = []
    for i in c.itens:
        p = i.produto
        extra = []
        if p.comprimento_padrao:
            extra.append(f"barra/chapa inteira {Decimal(p.comprimento_padrao).normalize():f} m"
                         + (f" x {Decimal(p.largura_padrao).normalize():f} m" if p.largura_padrao else ""))
        if p.peso_unitario:
            extra.append(f"{Decimal(p.peso_unitario).normalize():f} kg/{'m²' if p.formato == 'plano' else 'm'}")
        linhas.append(f"- item_id {i.id}: {p.nome_tecnico}" + (f" ({p.norma})" if p.norma and p.norma not in p.nome_tecnico else "")
                      + f"; quantidade {Decimal(i.quantidade).normalize():f} {p.unidade}; nossa unidade: {p.unidade}"
                      + (f"; {'; '.join(extra)}" if extra else ""))
    return "\n".join(linhas)


def _ler_orcamento(c, fid, anexo_id, texto):
    x = next((y for y in c.fornecedores if y.fornecedor_id == fid), None)
    if x is None:
        raise ErroPedido("Fornecedor saiu da cotação.")
    conteudo, nome = None, ""
    if anexo_id:
        a = db.session.get(OSAnexo, anexo_id)
        conteudo, nome = a.conteudo, a.nome
    blocos = cotacao_ia.conteudo_para_ia(nome, conteudo, texto)
    blocos[-1] = {"type": "text", "text": f"Itens que pedimos em cotação:\n{_lista_itens(c)}\n\nLeia o orçamento do "
                                          f"fornecedor {x.fornecedor.nome} acima e preencha os preços."}
    r = correspondencia.chamar(SISTEMA, [{"role": "user", "content": blocos}], max_tokens=16000, timeout=600.0,
                               output_config={"format": {"type": "json_schema", "schema": FORMATO}})
    try:
        dados = json.loads("".join(b.text for b in r.content if b.type == "text"))
    except ValueError:
        raise ErroIA("A IA devolveu o orçamento em formato inesperado; tente de novo.")
    aplicar_leitura(c, x, dados)


def aplicar_leitura(c, x, dados):
    """Grava o que a IA leu: só itens desta cotação e preços positivos; item sem preço fica como estava."""
    por_id = {i.id: i for i in c.itens}
    n = 0
    for r in dados.get("precos", []):
        i = por_id.get(r.get("item_id"))
        if i is None or r.get("preco_unidade_estoque") is None:
            continue
        try:
            preco = Decimal(str(r["preco_unidade_estoque"])).quantize(QUATRO_CASAS, ROUND_HALF_UP)
            ipi = Decimal(str(r.get("ipi_pct") or 0)).quantize(CENTAVO, ROUND_HALF_UP)
        except ArithmeticError:
            continue
        if not (0 < preco < 100_000_000 and 0 <= ipi <= 100):
            continue
        obs = " · ".join(t for t in ((r.get("como_cotado") or "").strip(), (r.get("observacao") or "").strip()) if t)
        gravar_preco(i, x.fornecedor_id, preco, ipi, "ia", obs)
        n += 1
    if dados.get("frete") is not None:
        try:
            frete = Decimal(str(dados["frete"])).quantize(CENTAVO, ROUND_HALF_UP)
            if frete >= 0:
                x.frete = frete
        except ArithmeticError:
            pass
    try:
        if (dados.get("condicao") or "").strip():
            x.condicao = "/".join(map(str, ler_prazos(dados["condicao"])))
    except ValueError:
        pass
    for campo, chave in (("prazo_entrega", "prazo_entrega_dias"), ("validade", "validade_dias")):
        v = dados.get(chave)
        if isinstance(v, int) and 0 <= v <= 365:
            setattr(x, campo, v)
    obs = (dados.get("observacoes") or "").strip()
    if obs:
        x.resposta_obs = ((x.resposta_obs + "\n") if x.resposta_obs else "") + ("IA: " + obs)[:1000]
    _respondeu(c, x, f"(orçamento lido pela IA, {n} preço(s))")
    return n


def receber_orcamento(c, x, nome, conteudo, texto="", autor="", pelo_link=False):
    """Guarda o orçamento do fornecedor nos anexos da OS e põe a IA para ler (em segundo plano). Se a IA estiver
    ocupada ou desligada, o arquivo fica guardado para ler depois. Devolve True se a leitura começou."""
    if c.status != "aberta":
        raise ErroPedido("Esta cotação já foi encerrada.")
    anexo_id = None
    if conteudo:
        if os.path.splitext(nome or "")[1].lower() not in cotacao_ia.LEITURA:
            raise ErroPedido("Envie o orçamento em PDF, foto (JPG, PNG), planilha (.xlsx), CSV ou texto.")
        a = anexos.anexar(c.os, nome, conteudo, f"Orçamento de {x.fornecedor.nome} (cotação #{c.numero})",
                          autor or x.fornecedor.nome)
        db.session.flush()
        x.resposta_anexo_id = anexo_id = a.id
    elif not (texto or "").strip():
        raise ErroPedido("Envie o arquivo do orçamento ou cole o texto.")
    if pelo_link:
        x.respondido_em = agora_utc()
        if (texto or "").strip():
            x.resposta_obs = ((x.resposta_obs + "\n") if x.resposta_obs else "") + texto.strip()[:2000]
    if not correspondencia.ia_ligada() or segundo_plano.ocupado(c):
        almox.registrar(c.os, "cotacao", f"Cotação #{c.numero}: orçamento de {x.fornecedor.nome} recebido "
                                         "(falta ler)", autor or x.fornecedor.nome)
        return False
    segundo_plano.iniciar(c, f"lendo o orçamento de {x.fornecedor.nome}"[:300], ErroIA)
    segundo_plano.rodar(type(c), c.id, _ler_orcamento, (x.fornecedor_id, anexo_id, texto),
                        (ErroIA, ErroPedido, cotacao_ia.ErroLista, almox.ErroAlmox))
    return True


def ler_de_novo(c, x, autor=""):
    """Lê com a IA o orçamento que o fornecedor já mandou (ficou guardado)."""
    if not x.resposta_anexo_id:
        raise ErroPedido("Este fornecedor não mandou arquivo.")
    if not correspondencia.ia_ligada():
        raise ErroIA("IA desligada: configure ANTHROPIC_API_KEY.")
    segundo_plano.iniciar(c, f"lendo o orçamento de {x.fornecedor.nome}"[:300], ErroIA)
    segundo_plano.rodar(type(c), c.id, _ler_orcamento, (x.fornecedor_id, x.resposta_anexo_id, ""),
                        (ErroIA, ErroPedido, cotacao_ia.ErroLista, almox.ErroAlmox))
