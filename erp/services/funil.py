"""Funil de propostas: das OS de cliente, quantas viraram proposta, quantas o cliente abriu, aprovou ou recusou, quanto
valor está em aberto, o tempo até a resposta e os motivos de recusa.

Etapas (de cada OS de cliente, não interna):
- em orçamento: ainda sem proposta enviada;
- enviada: o PDF foi gerado ou o link foi mandado e o cliente ainda não abriu;
- aberta: o cliente abriu o link e não respondeu;
- vencida: passou a validade sem resposta;
- aprovada / recusada: o cliente respondeu (pelo link ou registrado aqui, quando foi por telefone/e-mail).
OS cancelada sem resposta conta como recusada (motivo: OS cancelada)."""
from collections import Counter
from datetime import timedelta
from decimal import Decimal

from erp.models import OrdemServico, agora_utc
from erp.services import proposta as svc_proposta
from erp.util import ZERO, data_br, hoje

ETAPAS = {"orcamento": "Em orçamento", "enviada": "Enviada", "aberta": "Aberta pelo cliente", "vencida": "Vencida",
          "aprovada": "Aprovada", "recusada": "Recusada"}


class ErroFunil(Exception):
    pass


def etapa(o):
    if o.proposta_resposta == "aceita":
        return "aprovada"
    if o.proposta_resposta == "recusada" or o.status == "cancelada":
        return "recusada"
    if o.proposta_token and o.proposta_enviada_em:
        if svc_proposta.vencida(o):
            return "vencida"
        return "aberta" if o.proposta_aberta_em else "enviada"
    if o.proposta_emitida_em:
        return "enviada"
    return "orcamento"


def _valor(o):
    if o.proposta_valor is not None:
        return Decimal(o.proposta_valor)
    try:
        return Decimal(svc_proposta.valor(o) or 0)
    except Exception:
        return ZERO


def painel(de, ate, cliente_id=None):
    q = OrdemServico.query.filter(OrdemServico.interna.is_(False), OrdemServico.cliente_id.isnot(None))
    if cliente_id:
        q = q.filter(OrdemServico.cliente_id == cliente_id)
    oss = [o for o in q.order_by(OrdemServico.numero.desc()).all()
           if de <= data_br(o.proposta_enviada_em or o.proposta_emitida_em or o.aberta_em) <= ate]
    colunas = {k: [] for k in ETAPAS}
    for o in oss:
        e = etapa(o)
        enviada = o.proposta_enviada_em or o.proposta_emitida_em
        dias = (hoje() - data_br(enviada)).days if enviada and e in ("enviada", "aberta", "vencida") else None
        colunas[e].append({"o": o, "valor": _valor(o), "dias": dias})
    tot = {k: {"n": len(v), "valor": sum((x["valor"] for x in v), ZERO)} for k, v in colunas.items()}
    saiu = sum(tot[k]["n"] for k in ("enviada", "aberta", "vencida", "aprovada", "recusada"))
    decididas = tot["aprovada"]["n"] + tot["recusada"]["n"] + tot["vencida"]["n"]
    valor_decidido = tot["aprovada"]["valor"] + tot["recusada"]["valor"] + tot["vencida"]["valor"]
    tempos = [(o.proposta_resposta_em - (o.proposta_enviada_em or o.proposta_emitida_em)).total_seconds() / 86400
              for x in colunas["aprovada"] + colunas["recusada"] for o in [x["o"]]
              if o.proposta_resposta_em and (o.proposta_enviada_em or o.proposta_emitida_em)]
    motivos = [{"o": x["o"], "motivo": (x["o"].proposta_resposta_obs or "").strip() or
                ("OS cancelada" if x["o"].status == "cancelada" and not x["o"].proposta_resposta else "sem motivo")}
               for x in colunas["recusada"]]
    por_cliente = Counter()
    aprovado_cliente = Counter()
    valor_cliente = Counter()
    for k in ("enviada", "aberta", "vencida", "aprovada", "recusada"):
        for x in colunas[k]:
            nome = x["o"].cliente.nome
            por_cliente[nome] += 1
            if k == "aprovada":
                aprovado_cliente[nome] += 1
                valor_cliente[nome] += x["valor"]
    clientes = sorted(({"nome": n, "enviadas": c, "aprovadas": aprovado_cliente[n], "valor": valor_cliente[n],
                        "taxa": int(aprovado_cliente[n] * 100 / c)} for n, c in por_cliente.items()),
                      key=lambda x: (-x["valor"], -x["enviadas"]))
    # funil acumulado: cada etapa contém as seguintes
    vistas = tot["aberta"]["n"] + tot["aprovada"]["n"] + tot["recusada"]["n"]
    vistas_valor = tot["aberta"]["valor"] + tot["aprovada"]["valor"] + tot["recusada"]["valor"]
    niveis = [("todas", "Oportunidades", len(oss), sum((t["valor"] for t in tot.values()), ZERO)),
              ("enviada", "Proposta enviada", saiu, sum((tot[k]["valor"] for k in ("enviada", "aberta", "vencida",
                                                                                      "aprovada", "recusada")), ZERO)),
              ("aberta", "Vista ou respondida pelo cliente", vistas, vistas_valor),
              ("aprovada", "Aprovada", tot["aprovada"]["n"], tot["aprovada"]["valor"])]
    topo = niveis[0][2] or 1
    return {
        "colunas": colunas, "tot": tot, "de": de, "ate": ate, "total": len(oss), "saiu": saiu,
        "conversao": int(tot["aprovada"]["n"] * 100 / decididas) if decididas else None,
        "conversao_valor": int(tot["aprovada"]["valor"] * 100 / valor_decidido) if valor_decidido else None,
        "aproveitamento": int(tot["aprovada"]["n"] * 100 / saiu) if saiu else None,
        "em_aberto": tot["enviada"]["valor"] + tot["aberta"]["valor"],
        "tempo_resposta": round(sum(tempos) / len(tempos), 1) if tempos else None,
        "motivos": motivos, "clientes": clientes[:15],
        "barras": [{"k": k, "nome": nome, "n": n, "valor": v, "largura": max(int(n * 100 / topo), 2),
                    "pct": int(n * 100 / topo)} for k, nome, n, v in niveis],
    }


def periodo_padrao():
    ate = hoje()
    return ate - timedelta(days=90), ate


def registrar_resposta(o, aceita, usuario, obs=""):
    """O cliente respondeu por telefone, e-mail ou pessoalmente: registra como se fosse pelo link (com as mesmas
    consequências ao aprovar: valor fixado, reserva e cotação)."""
    if o.proposta_resposta:
        raise ErroFunil("Esta proposta já tem resposta.")
    if o.interna or not o.cliente:
        raise ErroFunil("OS interna ou sem cliente não tem proposta.")
    if o.proposta_valor is None:
        v = _valor(o)
        if not v:
            raise ErroFunil("Defina o valor de venda antes.")
        o.proposta_valor = v.quantize(Decimal("0.01"))
    if not (o.proposta_enviada_em or o.proposta_emitida_em):
        o.proposta_enviada_em = agora_utc()
    try:
        return svc_proposta.responder(o, aceita, f"{o.cliente.nome} (registrado por {usuario.nome})",
                                      "por telefone/e-mail", obs, checar_validade=False)
    except svc_proposta.ErroProposta as e:
        raise ErroFunil(str(e))
