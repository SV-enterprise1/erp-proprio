"""Trilha de auditoria: quem mudou o quê. Registra sozinho (a cada gravação no banco) as mudanças em contas, OS,
orçamento e custos da OS, compras, notas de serviço, usuários, configurações da empresa e fiscal, cadastro de
clientes, fornecedores e preços; e as entradas no sistema (com senha ou código) e as tentativas erradas.

Senhas, códigos, chaves e certificado aparecem só como "alterado", nunca o valor."""
import json
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import event, insert
from sqlalchemy.orm import Session, attributes

from erp.models import (Auditoria, Cliente, Compra, CompraItem, ConfigFiscal, Empresa, Fornecedor, Lancamento,
                        NotaServico, OrdemServico, OSCusto, OSOrcamentoItem, Produto, Usuario, agora_utc)

# classe: (nome para a tela, campos vigiados ou None = todos, registra criação?)
VIGIADOS = {
    Lancamento: ("Conta", None, True),
    OrdemServico: ("OS", {"descricao", "cliente_id", "status", "valor_venda", "previsao", "margem_desejada", "interna",
                          "responsavel", "proposta_valor", "proposta_resposta", "local_obra"}, True),
    OSOrcamentoItem: ("Orçamento da OS", None, True),
    OSCusto: ("Custo da OS", None, True),
    Compra: ("Pedido de compra", {"status", "condicao", "previsao", "frete", "fornecedor_id", "os_id", "nota",
                                  "prazo_confirmado"}, True),
    CompraItem: ("Item do pedido", {"quantidade", "preco", "produto_id"}, False),
    NotaServico: ("NFS-e", {"status", "valor", "chave", "numero"}, True),
    Usuario: ("Usuário", {"nome", "email", "papel", "acessos", "ativo", "senha_hash", "pin_hash"}, True),
    Empresa: ("Empresa", {"nome", "markup_padrao", "imposto_venda", "modulos", "pix_chave", "pix_nome", "pix_cidade",
                          "asaas_chave", "asaas_ambiente", "meta_faturamento", "meta_margem", "regua_ligada",
                          "regua_dias", "caixa_minimo", "caixa_saldo", "inspecao_modelo"}, False),
    ConfigFiscal: ("Configuração fiscal", {"razao_social", "cnpj", "ie", "crt", "ambiente", "serie", "proximo_1",
                                           "proximo_2", "certificado", "certificado_senha", "nfse_ambiente", "nfse_serie",
                                           "nfse_ctribnac", "nfse_aliquota", "nfse_proximo_1", "nfse_proximo_2"}, False),
    Produto: ("Produto", {"nome", "preco", "markup", "ativo", "descricao_tecnica"}, False),
    Cliente: ("Cliente", {"nome", "documento", "limite_credito", "ativo"}, False),
    Fornecedor: ("Fornecedor", {"nome", "documento", "ativo"}, False),
}
IGNORAR = {"id", "empresa_id", "criado_em", "cobranca_url", "boleto_url", "conteudo", "xml_dps", "xml_nfse"}
SEGREDOS = {"senha_hash", "pin_hash", "asaas_chave", "certificado", "certificado_senha"}
NOMES = {"valor": "valor", "vencimento": "vencimento", "pago_em": "pago em", "valor_pago": "valor pago",
         "descricao": "descrição", "valor_venda": "valor de venda", "status": "situação", "previsao": "previsão",
         "cliente_id": "cliente", "fornecedor_id": "fornecedor", "senha_hash": "senha", "pin_hash": "código rápido",
         "papel": "função", "acessos": "acessos", "preco": "preço", "quantidade": "quantidade",
         "valor_unitario": "valor unitário", "condicao": "condição de pagamento", "categoria": "categoria",
         "documento": "documento", "proposta_valor": "valor da proposta", "margem_desejada": "margem desejada",
         "pix_chave": "chave PIX", "asaas_chave": "chave do Asaas", "certificado": "certificado digital",
         "certificado_senha": "senha do certificado", "meta_faturamento": "meta de faturamento"}


def _valor(v):
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%d/%m/%Y %H:%M" if isinstance(v, datetime) else "%d/%m/%Y")
    if isinstance(v, Decimal):
        return f"{v:f}"
    if isinstance(v, bytes):
        return "(arquivo)"
    return str(v)[:120]


def resumo(obj):
    if isinstance(obj, Lancamento):
        return f"{'A pagar' if obj.tipo == 'pagar' else 'A receber'}: {obj.descricao} · R$ {obj.valor} · vence {_valor(obj.vencimento)}"[:300]
    if isinstance(obj, OrdemServico):
        return f"OS {obj.numero} · {obj.descricao}"[:300]
    if isinstance(obj, (OSOrcamentoItem, OSCusto)):
        return f"OS #{obj.os_id} · {obj.descricao}"[:300]
    if isinstance(obj, Compra):
        return f"Pedido #{obj.numero}"
    if isinstance(obj, CompraItem):
        return f"Pedido #{obj.compra.numero if obj.compra else obj.compra_id}"
    for campo in ("nome", "razao_social", "numero"):
        if getattr(obj, campo, None):
            return str(getattr(obj, campo))[:300]
    return ""


def _quem():
    try:
        from flask import g, has_request_context, request
        if has_request_context():
            u = getattr(g, "usuario", None)
            return (u.nome if u else "sem login"), (u.id if u else None), (request.remote_addr or "")[:45]
    except Exception:
        pass
    return "sistema (rotina)", None, ""


def _mudancas(obj, campos):
    saida = {}
    for attr in attributes.instance_state(obj).mapper.column_attrs:
        k = attr.key
        if k in IGNORAR or (campos is not None and k not in campos):
            continue
        h = attributes.get_history(obj, k)
        if not h.has_changes():
            continue
        antes = h.deleted[0] if h.deleted else None
        depois = h.added[0] if h.added else None
        if antes == depois or (antes in (None, "") and depois in (None, "")):
            continue
        if isinstance(antes, Decimal) and isinstance(depois, Decimal) and antes == depois:
            continue
        if k in SEGREDOS:
            saida[NOMES.get(k, k)] = ["", "(alterado)"]
        else:
            saida[NOMES.get(k, k)] = [_valor(antes), _valor(depois)]
    return saida


def _depois_do_flush(session, ctx):
    linhas = []
    usuario, uid, ip = None, None, ""
    for grupo, acao in ((session.new, "criou"), (session.dirty, "alterou"), (session.deleted, "excluiu")):
        for obj in list(grupo):
            regra = VIGIADOS.get(type(obj))
            if regra is None:
                continue
            nome, campos, cria = regra
            if acao == "criou" and not cria:
                continue
            mud = {}
            if acao == "alterou":
                if not session.is_modified(obj, include_collections=False):
                    continue
                mud = _mudancas(obj, campos)
                if not mud:
                    continue
            if usuario is None:
                usuario, uid, ip = _quem()
            empresa_id = obj.id if isinstance(obj, Empresa) else getattr(obj, "empresa_id", None)
            if empresa_id is None:
                continue
            linhas.append({"empresa_id": empresa_id, "quando": agora_utc(), "usuario": usuario[:120], "usuario_id": uid,
                           "acao": acao, "entidade": type(obj).__tablename__, "entidade_id": obj.id,
                           "resumo": f"{nome}: {resumo(obj)}"[:300],
                           "mudancas": json.dumps(mud, ensure_ascii=False) if mud else "", "ip": ip})
    if linhas:
        session.connection().execute(insert(Auditoria.__table__), linhas)


def ligar():
    from sqlalchemy import inspect
    for cls, (_, campos, _) in VIGIADOS.items():
        for attr in inspect(cls).column_attrs:
            if attr.key not in IGNORAR and (campos is None or attr.key in campos):
                attr.class_attribute.impl.active_history = True  # carrega o valor antigo antes de trocar
    if not event.contains(Session, "after_flush", _depois_do_flush):
        event.listen(Session, "after_flush", _depois_do_flush)


def evento(acao, u, resumo_txt, empresa_id=None):
    """Entradas no sistema e tentativas erradas (fora do ciclo normal de gravação)."""
    from erp.models import db
    from erp.tenant import usar_empresa
    _, _, ip = _quem()
    eid = empresa_id or (u.empresa_id if u else None)
    if not eid:
        return
    with usar_empresa(eid):
        db.session.add(Auditoria(acao=acao, entidade="login", entidade_id=u.id if u else None,
                                 usuario=(u.nome if u else "")[:120], usuario_id=u.id if u else None,
                                 resumo=resumo_txt[:300], ip=ip))
        db.session.commit()


ROTULOS = {"lancamento": "Contas", "ordem_servico": "OS", "os_orcamento_item": "Orçamento da OS", "os_custo": "Custos da OS",
           "compra": "Pedidos de compra", "compra_item": "Itens de pedido", "nota_servico": "NFS-e", "usuario": "Usuários",
           "empresa": "Empresa", "config_fiscal": "Configuração fiscal", "produto": "Produtos", "cliente": "Clientes",
           "fornecedor": "Fornecedores", "login": "Entradas no sistema"}


def mudancas(a):
    try:
        return json.loads(a.mudancas or "{}")
    except ValueError:
        return {}
