"""Painel da oficina para a TV do galpão: a agenda de hoje (quem está em qual obra), entregas de hoje e amanhã,
atrasadas, o resto da semana e os alertas (qualidade, material atrasado, chamados, máquina parada). Abre por um link
com token (sem login) e se atualiza sozinho."""
import secrets
from datetime import timedelta

from erp.models import (AlocacaoEquipe, ChamadoGarantia, Equipamento, InspecaoItem, OrdemServico, agora_utc, db)
from erp.util import hoje


def garantir_token(e):
    if not e.tv_token:
        e.tv_token = secrets.token_urlsafe(32)
    return e.tv_token


def achar(token):
    from erp.models import Empresa
    from erp.tenant import definir_empresa
    if not token or len(token) < 20:
        return None
    e = db.session.execute(db.select(Empresa).filter_by(tv_token=token), execution_options={"todas_empresas": True}
                           ).scalar_one_or_none()
    if e is None or not e.ativa:
        return None
    definir_empresa(e.id)
    return e


def dados():
    from erp.services import agenda_equipe, portal_fornecedor
    d = hoje()
    amanha = d + timedelta(days=1)
    fim_semana = d + timedelta(days=5 - d.weekday()) if d.weekday() < 6 else d
    por_destino = {}
    for a in AlocacaoEquipe.query.filter_by(data=d).order_by(AlocacaoEquipe.turno).all():
        chave = a.os_id or a.local.lower()
        x = por_destino.setdefault(chave, {"onde": agenda_equipe.onde(a), "os": a.os, "pessoas": [], "carros": set(),
                                           "saida": a.saida})
        x["pessoas"].append(a.colaborador.nome.split()[0] + (f" ({agenda_equipe.TURNOS[a.turno].lower()})" if a.turno != "dia" else ""))
        if a.veiculo:
            x["carros"].add(a.veiculo)
        if a.saida and (not x["saida"] or a.saida < x["saida"]):
            x["saida"] = a.saida
    equipe = sorted(por_destino.values(), key=lambda x: (x["os"] is None, x["saida"] or "99", x["onde"]))
    abertas = OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.interna.is_(False),
                                        OrdemServico.previsao.isnot(None)).order_by(OrdemServico.previsao).all()
    alertas = []
    nc = (db.session.query(OrdemServico.numero).join(InspecaoItem, InspecaoItem.os_id == OrdemServico.id)
          .filter(InspecaoItem.resultado == "nc", OrdemServico.status == "aberta").all())
    if nc:
        numeros = sorted({n for (n,) in nc})
        alertas.append(f"{len(nc)} não conformidade(s) de qualidade: " + ", ".join(f"OS {n}" for n in numeros))
    for c in portal_fornecedor.atrasados(d)[:4]:
        alertas.append(f"Material atrasado: pedido #{c.numero} ({c.fornecedor.nome})" + (f" trava a OS {c.os.numero}" if c.os else ""))
    chamados = ChamadoGarantia.query.filter_by(status="aberto").count()
    if chamados:
        alertas.append(f"{chamados} chamado(s) de cliente em aberto")
    for e in Equipamento.query.filter_by(ativo=True, parado=True).all():
        alertas.append(f"Parado: {e.nome}" + (f" ({e.parado_motivo})" if e.parado_motivo else ""))
    from erp.models import PecaOS
    from erp.services import producao
    com_pecas = {oid for (oid,) in db.session.query(PecaOS.os_id).distinct()}
    oficina = [(o, producao.situacao(o)) for o in OrdemServico.query.filter(
        OrdemServico.status == "aberta", OrdemServico.id.in_(com_pecas)).order_by(
        OrdemServico.previsao.nullslast(), OrdemServico.numero).limit(6).all()] if com_pecas else []
    # em produção: todas as OS abertas (menos as internas), da entrega mais perto para a mais longe; sem data no fim
    andamento = dict((o.id, s) for o, s in oficina)
    todas = (OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.interna.is_(False))
             .order_by(OrdemServico.previsao.nullslast(), OrdemServico.numero).all())
    em_producao = []
    for o in todas[:14]:
        s = andamento.get(o.id)
        if s is None and o.id in com_pecas:
            s = producao.situacao(o)
        em_producao.append({"o": o, "s": s, "atrasada": bool(o.previsao and o.previsao < d)})
    return {"agora": agora_utc() - timedelta(hours=3), "hoje": d, "equipe": equipe, "oficina": oficina,
            "em_producao": em_producao, "em_producao_total": len(todas),
            "sem_data": sum(1 for o in todas if not o.previsao),
            "nomes_etapas": producao.ETAPAS,
            "entregas_hoje": [o for o in abertas if o.previsao == d],
            "entregas_amanha": [o for o in abertas if o.previsao == amanha],
            "atrasadas": [o for o in abertas if o.previsao < d],
            "semana": [o for o in abertas if amanha < o.previsao <= fim_semana],
            "alertas": alertas}
