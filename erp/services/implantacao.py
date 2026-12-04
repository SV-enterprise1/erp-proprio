"""Painel da implantação (primeiras semanas de uso): por pessoa e por dia, se entrou no sistema e quanto lançou; e os
buracos do dia (OS aberta sem hora apontada, compra sem OS, ajuste de estoque, conta vencida sem baixa), para o dono
cobrar a equipe com dados na conferência do fim do dia."""
from collections import defaultdict
from datetime import datetime, time, timedelta

from erp.models import Auditoria, Compra, Lancamento, MovimentoEstoque, OrdemServico, OSCusto, Usuario, db
from erp.util import hoje

FUSO = timedelta(hours=3)  # o banco guarda em UTC; o dia é o de Brasília


def _dia(quando):
    return (quando - FUSO).date()


def _faixa(d):
    """Início e fim (UTC) do dia de Brasília `d`."""
    ini = datetime.combine(d, time(0)) + FUSO
    return ini, ini + timedelta(days=1)


def dias_uteis(ate, n=5):
    """Os últimos n dias úteis até `ate` (sábado e domingo só entram se forem o próprio `ate`)."""
    dias, d = [], ate
    while len(dias) < n:
        if d.weekday() < 5 or d == ate:
            dias.append(d)
        d -= timedelta(days=1)
    return sorted(dias)


def atividade(dias):
    """{usuario: {dia: {"entrou": bool, "lancou": int}}} dos usuários ativos."""
    ini, _ = _faixa(dias[0])
    _, fim = _faixa(dias[-1])
    usuarios = Usuario.query.filter_by(ativo=True).order_by(Usuario.nome).all()
    por_id = {u.id: u for u in usuarios}
    por_nome = {u.nome: u for u in usuarios}
    tabela = {u: defaultdict(lambda: {"entrou": False, "lancou": 0}) for u in usuarios}
    for uid, acao, quando in (db.session.query(Auditoria.usuario_id, Auditoria.acao, Auditoria.quando)
                              .filter(Auditoria.quando >= ini, Auditoria.quando < fim,
                                      Auditoria.acao.in_(("entrou", "criou", "alterou", "excluiu"))).all()):
        u = por_id.get(uid)
        if u is None:
            continue
        c = tabela[u][_dia(quando)]
        if acao == "entrou":
            c["entrou"] = True
        else:
            c["lancou"] += 1
    for autor, quando in (db.session.query(MovimentoEstoque.autor, MovimentoEstoque.quando)
                          .filter(MovimentoEstoque.quando >= ini, MovimentoEstoque.quando < fim).all()):
        u = por_nome.get(autor)
        if u is not None:
            tabela[u][_dia(quando)]["lancou"] += 1
    # quem lançou entrou (o celular com sessão aberta não registra entrada nova)
    for u, porDia in tabela.items():
        for c in porDia.values():
            c["entrou"] = c["entrou"] or c["lancou"] > 0
    return [{"u": u, "dias": [tabela[u][d] for d in dias],
             "total": sum(tabela[u][d]["lancou"] for d in dias),
             "parados": sum(1 for d in dias if not tabela[u][d]["entrou"])} for u in usuarios]


def buracos(d):
    """O que ficou para trás no dia `d`."""
    ini, fim = _faixa(d)
    abertas = (OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.interna.is_(False),
                                         OrdemServico.aberta_em < fim)
               .order_by(OrdemServico.numero).all())
    com_hora = {oid for (oid,) in db.session.query(OSCusto.os_id).filter(OSCusto.grupo == "mao_de_obra",
                                                                          OSCusto.data == d).distinct()}
    sem_hora = [o for o in abertas if o.id not in com_hora] if d.weekday() < 5 else []
    compras = (Compra.query.filter(Compra.criada_em >= ini, Compra.criada_em < fim, Compra.os_id.is_(None),
                                   Compra.status != "cancelada").all())
    ajustes = (MovimentoEstoque.query.filter(MovimentoEstoque.quando >= ini, MovimentoEstoque.quando < fim,
                                             MovimentoEstoque.tipo == "ajuste", MovimentoEstoque.quantidade != 0)
               .options(db.selectinload(MovimentoEstoque.produto)).all())
    vencidas = (Lancamento.query.filter(Lancamento.pago_em.is_(None), Lancamento.vencimento < d)
                .order_by(Lancamento.vencimento).all())
    return {"sem_hora": sem_hora, "abertas": len(abertas), "compras_sem_os": compras, "ajustes": ajustes,
            "pagar_vencidas": [l for l in vencidas if l.tipo == "pagar"],
            "receber_vencidas": [l for l in vencidas if l.tipo == "receber"]}


def painel(d=None, n=5):
    d = d or hoje()
    dias = dias_uteis(d, n)
    linhas = atividade(dias)
    b = buracos(d)
    hoje_ = [l for l in linhas if not l["dias"][-1]["entrou"]]
    return {"d": d, "dias": dias, "linhas": linhas, "b": b, "nao_entraram": hoje_,
            "usaram": sum(1 for l in linhas if l["dias"][-1]["entrou"])}
