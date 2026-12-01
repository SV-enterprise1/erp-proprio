"""Proposta comercial escrita pela IA: a partir da OS (descrição, cliente, visita técnica, orçamento, lista de material
do projeto, previsão) e no estilo das últimas propostas da empresa, preenche escopo, prazo, pagamento, validade,
garantia e observações (o que não está incluso). Nada é enviado ao cliente: os textos voltam para revisar."""
import json

from erp.models import OrdemServico, VisitaTecnica
from erp.services import correspondencia, orcamento, proposta

SISTEMA = """Você escreve propostas comerciais de uma metalúrgica (estruturas metálicas, escadas, portões, \
guarda-corpos, mezaninos, coberturas, montagem e manutenção). Escreva em português do Brasil, claro e profissional, \
sem exagero comercial. Use SOMENTE as informações dadas: não invente medidas, materiais, prazos ou normas que não \
estejam nos dados; quando faltar algo importante, escreva de forma genérica e coloque a dúvida em "pontos_a_confirmar".
- escopo: o que será fornecido, em tópicos curtos (fabricação, materiais e acabamento, montagem/instalação, \
transporte), com as medidas que vierem da visita ou do orçamento.
- prazo, pagamento, garantia: uma linha cada. Se a empresa já usa um padrão nas propostas anteriores, siga o padrão.
- observacoes: o que NÃO está incluso (ex.: obra civil, chumbadores na base de concreto, energia no local, \
andaimes, ART), condições para começar e outras condições importantes, em tópicos.
- Nunca mostre custos, margem, taxas ou valor por kg: o valor da proposta vai em campo separado."""

FORMATO = {"type": "object", "additionalProperties": False,
           "required": ["escopo", "prazo", "pagamento", "validade_dias", "garantia", "observacoes", "pontos_a_confirmar"],
           "properties": {"escopo": {"type": "string"}, "prazo": {"type": "string"}, "pagamento": {"type": "string"},
                          "validade_dias": {"type": "integer"}, "garantia": {"type": "string"},
                          "observacoes": {"type": "string"},
                          "pontos_a_confirmar": {"type": "array", "items": {"type": "string"}}}}


def contexto(o):
    from erp.services import visita
    linhas = [f"OS {o.numero}: {o.descricao}"]
    if o.cliente:
        linhas.append(f"Cliente: {o.cliente.nome}" + (f" ({o.cliente.municipio}/{o.cliente.uf})" if o.cliente.municipio else ""))
    if getattr(o, "local_obra", ""):
        linhas.append(f"Local da obra: {o.local_obra}")
    if o.previsao:
        linhas.append(f"Previsão de entrega interna: {o.previsao:%d/%m/%Y}")
    from erp.services import capacidade
    pz = capacidade.prazo_proposta(o)
    if pz:
        linhas.append(f"Prazo realista pela capacidade da oficina (use este no prazo): {pz['texto']}")
    if o.observacoes:
        linhas.append(f"Observações da OS: {o.observacoes}")
    for v in VisitaTecnica.query.filter_by(os_id=o.id).order_by(VisitaTecnica.data).all():
        linhas.append(visita.texto(v))
    itens = [i for i in o.orcamento]
    if itens:
        linhas.append("Itens do orçamento (sem valores):")
        for i in itens[:80]:
            linhas.append(f"- [{orcamento.GRUPOS.get(i.grupo, i.grupo)}] {i.descricao} · {i.quantidade:f} {i.unidade or ''}".rstrip())
    from erp.models import OSProjeto
    for p in OSProjeto.query.filter_by(os_id=o.id).all():
        if p.resumo:
            linhas.append(f"Projeto do cliente ({p.nome}): {p.resumo}")
    valor = proposta.valor(o)
    if valor:
        from erp.util import brl
        linhas.append(f"Valor total da proposta: {brl(valor)} (não repita o valor nos textos)")
    return "\n".join(linhas)


def exemplos(o, n=3):
    """As últimas propostas da empresa (para seguir o estilo e as condições de sempre)."""
    q = (OrdemServico.query.filter(OrdemServico.id != o.id, OrdemServico.proposta_escopo != "",
                                   OrdemServico.proposta_escopo.isnot(None))
         .order_by(OrdemServico.proposta_emitida_em.desc().nullslast(), OrdemServico.id.desc()).limit(n).all())
    saida = []
    for x in q:
        saida.append(f"--- Proposta da OS {x.numero} ({x.descricao})\nEscopo:\n{x.proposta_escopo}\nPrazo: {x.proposta_prazo}\n"
                     f"Pagamento: {x.proposta_pagamento}\nValidade: {x.proposta_validade or ''} dias\n"
                     f"Garantia: {x.proposta_garantia}\nObservações:\n{x.proposta_obs}")
    return "\n\n".join(saida)


def escrever(o, pedido_extra=""):
    """Chama a IA e devolve o dicionário com os textos (não grava)."""
    if not o.cliente or o.interna:
        raise proposta.ErroProposta("OS interna ou sem cliente não tem proposta.")
    texto = "DADOS DA OS\n" + contexto(o)
    ex = exemplos(o)
    if ex:
        texto += "\n\nPROPOSTAS ANTERIORES DA EMPRESA (siga o estilo e as condições de sempre):\n" + ex[:12000]
    if pedido_extra:
        texto += f"\n\nPEDIDO DE QUEM ESTÁ FAZENDO A PROPOSTA: {pedido_extra[:1000]}"
    r = correspondencia.chamar(SISTEMA, [{"role": "user", "content": texto}], max_tokens=6000, timeout=100.0,
                               output_config={"format": {"type": "json_schema", "schema": FORMATO}})
    try:
        d = json.loads("".join(b.text for b in r.content if b.type == "text"))
    except ValueError:
        raise correspondencia.ErroIA("A IA devolveu a proposta em formato inesperado; tente de novo.")
    return d


def aplicar(o, d):
    """Põe os textos da IA nos campos da proposta (o usuário revisa e salva/envia)."""
    from werkzeug.datastructures import MultiDict
    obs = (d.get("observacoes") or "").strip()
    pontos = [p for p in d.get("pontos_a_confirmar") or [] if p.strip()]
    validade = d.get("validade_dias")
    proposta.salvar(o, MultiDict({
        "proposta_escopo": d.get("escopo") or "", "proposta_prazo": d.get("prazo") or "",
        "proposta_pagamento": d.get("pagamento") or "", "proposta_garantia": d.get("garantia") or "",
        "proposta_validade": str(validade) if isinstance(validade, int) and 1 <= validade <= 365 else "",
        "proposta_obs": obs}))
    return pontos
