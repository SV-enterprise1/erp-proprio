"""Assistente "Pergunte ao ERP": responde em português com os números do sistema.

A IA recebe ferramentas de CONSULTA (nenhuma altera dados) e só as que o usuário pode usar, conforme a permissão dele
(quem não vê o financeiro não recebe a ferramenta do financeiro). Os dados são sempre da empresa logada (filtro
automático por empresa). Cada resposta traz os links das telas para conferir."""
import json
import re
import time
from datetime import date, timedelta
from decimal import Decimal

from markupsafe import Markup, escape

from erp.models import Compra, Cotacao, Lancamento, OrdemServico, Produto, db
from erp.services import correspondencia
from erp.services.correspondencia import ErroIA
from erp.util import hoje

MAX_RODADAS = 6
TEMPO_MAXIMO = 95  # segundos (o servidor corta a página em 120)


def _num(v):
    if v is None:
        return None
    return float(Decimal(v).quantize(Decimal("0.01")))


def _data(texto, padrao):
    try:
        return date.fromisoformat(str(texto)) if texto else padrao
    except ValueError:
        return padrao


# ---------- ferramentas (só leitura) ----------
def buscar_os(u, texto="", situacao="aberta", limite=20):
    from erp.models import Cliente
    q = OrdemServico.query.outerjoin(Cliente, Cliente.id == OrdemServico.cliente_id)
    if situacao in ("aberta", "encerrada", "cancelada"):
        q = q.filter(OrdemServico.status == situacao)
    elif situacao == "atrasada":
        q = q.filter(OrdemServico.status == "aberta", OrdemServico.previsao < hoje())
    if texto:
        t = f"%{texto}%"
        q = q.filter(db.or_(OrdemServico.descricao.ilike(t), OrdemServico.responsavel.ilike(t), Cliente.nome.ilike(t)))
    return [{"os": o.numero, "descricao": o.descricao, "cliente": o.cliente.nome if o.cliente else "(interna)",
             "situacao": o.status, "previsao": o.previsao.isoformat() if o.previsao else None,
             "responsavel": o.responsavel, "link": f"/os/{o.id}"}
            for o in q.order_by(OrdemServico.numero.desc()).limit(min(int(limite or 20), 50)).all()]


def detalhe_os(u, numero):
    from erp.services import almox, orcamento
    o = OrdemServico.query.filter_by(numero=int(numero)).first()
    if o is None:
        return {"erro": f"OS {numero} não encontrada"}
    d = {"os": o.numero, "descricao": o.descricao, "cliente": o.cliente.nome if o.cliente else "(interna)",
         "situacao": o.status, "previsao": o.previsao.isoformat() if o.previsao else None, "link": f"/os/{o.id}",
         "proposta": o.proposta_resposta or ("enviada" if o.proposta_token else "não enviada")}
    res = almox.resumo_os(o)
    d["material_retirado"] = [{"material": i["p"].nome_tecnico, "consumo": _num(i["consumo"]),
                               "unidade": i["p"].unidade} for i in res["itens"]][:30]
    if u.pode("os") or u.pode("financeiro"):
        r = orcamento.calcular(o)
        d.update({"link_custos": f"/os/{o.id}/orcamento", "valor_venda": _num(r["venda"]), "faturado": _num(r["faturado"]),
                  "custo_orcado": _num(r["orcado"]["custo"]), "custo_realizado": _num(r["realizado"]["custo"]),
                  "margem_orcada_pct": _num(r["orcado"]["margem"]), "margem_realizada_pct": _num(r["realizado"]["margem"]),
                  "horas_orcadas": _num(r["horas"]["orcado"]), "horas_feitas": _num(r["horas"]["realizado"]),
                  "consumido_do_orcamento_pct": _num(r["consumido_pct"])})
    return d


def margem(u, de=None, ate=None):
    from erp.services import margem as svc
    de_p, ate_p = svc.padrao_periodo(hoje())
    r = svc.painel(_data(de, de_p), _data(ate, ate_p))
    t = r["total"]
    return {"periodo": [str(_data(de, de_p)), str(_data(ate, ate_p))], "link": "/os/margem",
            "total": {"os": t["quantas"], "receita": _num(t["receita"]), "custo": _num(t["custo_real"]),
                      "resultado": _num(t["resultado_real"]), "margem_pct": _num(t["margem_real"]),
                      "estouradas": t["estouradas"]},
            "piores": [{"os": x["os"].numero, "descricao": x["os"].descricao, "margem_real_pct": _num(x["margem_real"]),
                        "resultado": _num(x["resultado_real"]), "link": f"/os/{x['os'].id}/orcamento"}
                       for x in sorted(r["linhas"], key=lambda x: x["margem_real"] if x["margem_real"] is not None
                                       else 999)[:10]]}


def estoque(u, texto="", so_abaixo_minimo=False):
    q = Produto.query.filter(Produto.ativo.is_(True))
    for parte in (texto or "").split()[:5]:
        q = q.filter(db.or_(Produto.nome.ilike(f"%{parte}%"), Produto.descricao_tecnica.ilike(f"%{parte}%"),
                            Produto.codigo == parte))
    if so_abaixo_minimo:
        q = q.filter(Produto.estoque_minimo > 0, Produto.estoque < Produto.estoque_minimo)
    from erp.services import almox
    return [{"material": p.nome_tecnico, "codigo": p.codigo, "saldo": _num(p.estoque), "unidade": p.unidade,
             "minimo": _num(p.estoque_minimo), "reservado": _num(almox.reservado(p)),
             "custo_medio": _num(p.custo_medio), "link": f"/produtos/{p.id}"}
            for p in q.order_by(Produto.nome).limit(25).all()]


def historico_preco(u, texto):
    from erp.services import historico_preco as hp
    saida = []
    for p in estoque(u, texto)[:5]:
        prod = Produto.query.filter_by(id=int(p["link"].rsplit("/", 1)[1])).first()
        r = hp.resumo(prod)
        if r:
            saida.append({"material": prod.nome_tecnico, "unidade": prod.unidade,
                          "ultima_compra": {"preco": _num(r["ultima"]["preco"]), "data": r["ultima"]["data"].date().isoformat(),
                                            "fornecedor": r["ultima"]["fornecedor"]},
                          "referencia": _num(r["ref"]["valor"]) if r["ref"] else None,
                          "base_referencia": r["ref"]["base"] if r["ref"] else None,
                          "menor": _num(r["min"]), "maior": _num(r["max"]), "link": f"/produtos/{prod.id}#historico-preco"})
    return saida or [{"aviso": "nenhuma compra recebida desse material"}]


def compras(u):
    return {"cotacoes_abertas": [{"cotacao": c.numero, "os": c.os.numero, "itens": len(c.itens),
                                  "respostas": sum(1 for x in c.fornecedores if x.respondido_em),
                                  "fornecedores": len(c.fornecedores), "link": f"/compras/cotacoes/{c.id}"}
                                 for c in Cotacao.query.filter_by(status="aberta").order_by(Cotacao.id.desc()).limit(15)],
            "pedidos": [{"pedido": c.numero, "fornecedor": c.fornecedor.nome, "situacao": c.status,
                         "previsao": c.previsao.isoformat() if c.previsao else None,
                         "os": c.os.numero if c.os else None, "link": f"/compras/{c.id}"}
                        for c in Compra.query.filter(Compra.status.in_(("rascunho", "enviada")))
                        .order_by(Compra.id.desc()).limit(20)]}


def financeiro(u, tipo="receber", situacao="abertas", de=None, ate=None):
    from erp.services import financeiro as svc
    tipo = tipo if tipo in ("receber", "pagar") else "receber"
    situacao = situacao if situacao in ("abertas", "vencidas", "pagas") else "abertas"
    q = Lancamento.query.filter(Lancamento.tipo == tipo)
    if situacao == "pagas":
        q = q.filter(Lancamento.pago_em.isnot(None), Lancamento.pago_em >= _data(de, hoje() - timedelta(days=30)),
                     Lancamento.pago_em <= _data(ate, hoje()))
    else:
        q = q.filter(Lancamento.pago_em.is_(None))
        if situacao == "vencidas":
            q = q.filter(Lancamento.vencimento < hoje())
        if de or ate:
            q = q.filter(Lancamento.vencimento >= _data(de, date(2000, 1, 1)), Lancamento.vencimento <= _data(ate, date(2100, 1, 1)))
    itens = q.order_by(Lancamento.vencimento).all()
    total = sum((Decimal(l.valor_pago if situacao == "pagas" and l.valor_pago else l.valor) for l in itens), Decimal(0))
    r = svc.resumo()[tipo]
    return {"tipo": tipo, "situacao": situacao, "quantidade": len(itens), "total": _num(total),
            "resumo_geral": {"em_aberto": _num(r["aberto"]), "vencido": _num(r["vencido"]), "proximos_7_dias": _num(r["semana"])},
            "maiores": [{"descricao": l.descricao, "valor": _num(l.valor), "vencimento": l.vencimento.isoformat(),
                         "categoria": l.categoria} for l in sorted(itens, key=lambda l: -l.valor)[:10]],
            "link": f"/financeiro/?tipo={tipo}"}


def propostas(u, de=None, ate=None):
    from erp.services import funil
    de_p, ate_p = funil.periodo_padrao()
    r = funil.painel(_data(de, de_p), _data(ate, ate_p))
    return {"link": "/os/propostas", "taxa_aprovacao_pct": r["conversao"], "valor_aguardando": _num(r["em_aberto"]),
            "tempo_medio_resposta_dias": r["tempo_resposta"],
            "por_etapa": {k: {"quantidade": v["n"], "valor": _num(v["valor"])} for k, v in r["tot"].items()},
            "motivos_recusa": [m["motivo"] for m in r["motivos"]][:10]}


def resumo_geral(u):
    from erp.services import indicadores
    p = indicadores.producao()
    d = {"hoje": hoje().isoformat(), "os_abertas": p["abertas"],
         "os_atrasadas": [{"os": o.numero, "descricao": o.descricao, "previsao": o.previsao.isoformat(),
                           "link": f"/os/{o.id}"} for o in p["atrasadas"][:10]],
         "entregas_7_dias": [{"os": o.numero, "previsao": o.previsao.isoformat()} for o in p["proximas"][:10]]}
    if u.pode("compras_ver"):
        d["compras"] = indicadores.compras()
    if u.pode("financeiro"):
        from erp.services import financeiro as svc
        d["financeiro"] = {k: {"em_aberto": _num(v["aberto"]), "vencido": _num(v["vencido"])}
                           for k, v in svc.resumo().items()}
    return d


def _p(nome, desc, props=None, req=()):
    return {"name": nome, "description": desc, "input_schema": {"type": "object", "properties": props or {},
                                                                "required": list(req), "additionalProperties": False}}


DATA = {"type": "string", "description": "data AAAA-MM-DD (opcional)"}
FERRAMENTAS = [
    (lambda u: True, resumo_geral, _p("resumo_geral", "Resumo do dia: OS abertas e atrasadas, entregas da semana e, "
                                      "se o usuário puder ver, compras e financeiro.")),
    (lambda u: u.pode("os_ver"), buscar_os, _p("buscar_os", "Lista OS por texto (descrição, responsável ou cliente) e situação.", {
        "texto": {"type": "string"}, "situacao": {"type": "string", "enum": ["aberta", "atrasada", "encerrada", "cancelada", "todas"]},
        "limite": {"type": "integer"}})),
    (lambda u: u.pode("os_ver"), detalhe_os, _p("detalhe_os", "Detalhe de uma OS pelo número: material retirado e, se "
                                                "permitido, orçado × realizado, horas e margem.", {"numero": {"type": "integer"}}, ["numero"])),
    (lambda u: u.pode("os") or (u.pode("os_ver") and u.pode("financeiro")), margem,
     _p("margem", "Margem das OS abertas no período (total e as piores).", {"de": DATA, "ate": DATA})),
    (lambda u: u.pode("estoque_ver") or u.pode("produtos_ver"), estoque,
     _p("estoque", "Saldo, mínimo, reservado e custo médio de materiais (busca por nome/código).", {
         "texto": {"type": "string"}, "so_abaixo_minimo": {"type": "boolean"}})),
    (lambda u: u.pode("compras_ver"), historico_preco,
     _p("historico_preco", "Preço pago nas compras de um material: última, referência, menor e maior.",
        {"texto": {"type": "string"}}, ["texto"])),
    (lambda u: u.pode("compras_ver"), compras, _p("compras", "Cotações abertas e pedidos de compra em andamento.")),
    (lambda u: u.pode("financeiro"), financeiro, _p("financeiro", "Contas a receber ou a pagar: abertas, vencidas ou pagas no período.", {
        "tipo": {"type": "string", "enum": ["receber", "pagar"]},
        "situacao": {"type": "string", "enum": ["abertas", "vencidas", "pagas"]}, "de": DATA, "ate": DATA})),
    (lambda u: u.pode("os") or u.pode("vendas"), propostas,
     _p("propostas", "Funil de propostas: aprovação, valor aguardando, tempo de resposta e motivos de recusa.",
        {"de": DATA, "ate": DATA})),
]


def ferramentas_do_usuario(u):
    return {spec["name"]: (funcao, spec) for pode, funcao, spec in FERRAMENTAS if pode(u)}


def _sistema(u):
    return (f"Você é o assistente do ERP da metalúrgica {u.empresa.nome}. Hoje é {hoje():%d/%m/%Y}. Quem pergunta: "
            f"{u.nome}. Responda em português do Brasil, curto e direto, com os números das ferramentas (nunca "
            "invente número; se a ferramenta não trouxer, diga que não achou). Valores em R$ no formato 1.234,56. "
            "Sempre que citar uma OS, material, cotação ou tela, ponha o link no formato [texto](/caminho) usando o "
            "campo 'link' que a ferramenta devolveu. Você só CONSULTA: se pedirem para alterar algo, diga em qual "
            "tela fazer. Se a pergunta precisar de uma informação que o usuário não tem permissão de ver, diga isso.")


def perguntar(u, pergunta, historico=None):
    """Devolve {"texto": resposta, "ferramentas": [nomes usados]}. Levanta ErroIA."""
    pergunta = (pergunta or "").strip()[:2000]
    if not pergunta:
        raise ErroIA("Escreva a pergunta.")
    disponiveis = ferramentas_do_usuario(u)
    mensagens = []
    for h in (historico or [])[-6:]:
        if h.get("papel") in ("user", "assistant") and (h.get("texto") or "").strip():
            mensagens.append({"role": h["papel"], "content": str(h["texto"])[:4000]})
    while mensagens and mensagens[0]["role"] != "user":
        mensagens.pop(0)
    mensagens.append({"role": "user", "content": pergunta})
    usadas, inicio = [], time.monotonic()
    for _ in range(MAX_RODADAS):
        r = correspondencia.chamar(_sistema(u), mensagens, max_tokens=4000, timeout=60.0,
                                   tools=[spec for _, spec in disponiveis.values()])
        chamadas = [b for b in r.content if b.type == "tool_use"]
        if r.stop_reason != "tool_use" or not chamadas:
            texto = "".join(b.text for b in r.content if b.type == "text").strip()
            return {"texto": texto or "Não consegui responder agora.", "ferramentas": usadas}
        mensagens.append({"role": "assistant", "content": r.content})
        resultados = []
        for c in chamadas:
            usadas.append(c.name)
            if c.name not in disponiveis:  # nunca roda o que o usuário não pode
                conteudo, erro = json.dumps({"erro": "sem permissão"}, ensure_ascii=False), True
            else:
                try:
                    dados = disponiveis[c.name][0](u, **(c.input or {}))
                    conteudo, erro = json.dumps(dados, ensure_ascii=False, default=str)[:12000], False
                except (TypeError, ValueError) as e:
                    conteudo, erro = json.dumps({"erro": f"parâmetros inválidos: {e}"[:200]}, ensure_ascii=False), True
            resultados.append({"type": "tool_result", "tool_use_id": c.id, "content": conteudo, "is_error": erro})
        mensagens.append({"role": "user", "content": resultados})
        if time.monotonic() - inicio > TEMPO_MAXIMO:
            break
    return {"texto": "A pergunta ficou grande demais para responder de uma vez; tente algo mais específico.",
            "ferramentas": usadas}


LINK = re.compile(r"\[([^\]\n]{1,120})\]\((/[A-Za-z0-9_\-/?=&;#.%]{0,200})\)")
NEGRITO = re.compile(r"\*\*([^*\n]{1,200})\*\*")


def formatar(texto):
    """Resposta em HTML seguro: escapa tudo e só depois troca [texto](/caminho), **negrito** e quebras de linha.
    Só links para dentro do próprio sistema (começando com /)."""
    t = str(escape(texto or ""))
    t = LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>' if not m.group(2).startswith("//") else m.group(1), t)
    t = NEGRITO.sub(r"<b>\1</b>", t)
    t = re.sub(r"(?m)^\s*[-•]\s+", "• ", t)
    return Markup(t.replace("\n", "<br>"))
