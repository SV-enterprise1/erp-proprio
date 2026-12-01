"""Resumo da semana para o dono: o que aconteceu na semana passada e o que vem nesta, numa página só, na notificação
do celular e por e-mail (toda segunda de manhã, pelas rotinas de hora em hora). Cada parte só aparece para quem
pode vê-la (o financeiro só para quem tem o financeiro, por exemplo)."""
from datetime import date, datetime, timedelta
from decimal import Decimal

from erp.models import (Compra, Cotacao, Lancamento, OrdemServico, OSCusto, Produto, Usuario, agora_utc, db)
from erp.util import ZERO, brl, hoje

HORA = 7  # segunda, a partir das 7h (Brasília)


def semana_passada(d=None):
    d = d or hoje()
    inicio = d - timedelta(days=d.weekday() + 7)
    return inicio, inicio + timedelta(days=6)


def _utc(d):
    return datetime.combine(d, datetime.min.time()) + timedelta(hours=3)


def montar(u, d=None):
    d = d or hoje()
    de, ate = semana_passada(d)
    r = {"de": de, "ate": ate, "hoje": d, "partes": []}
    if u.pode("os_ver"):
        atrasadas = (OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.previsao < d)
                     .order_by(OrdemServico.previsao).all())
        proximas = (OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.previsao >= d,
                                              OrdemServico.previsao <= d + timedelta(days=7))
                    .order_by(OrdemServico.previsao).all())
        encerradas = OrdemServico.query.filter(OrdemServico.status == "encerrada",
                                               OrdemServico.encerrada_em >= _utc(de),
                                               OrdemServico.encerrada_em < _utc(ate + timedelta(days=1))).all()
        abertas_semana = OrdemServico.query.filter(OrdemServico.aberta_em >= _utc(de),
                                                   OrdemServico.aberta_em < _utc(ate + timedelta(days=1))).count()
        horas = db.session.query(db.func.coalesce(db.func.sum(OSCusto.quantidade), 0)).filter(
            OSCusto.grupo == "mao_de_obra", OSCusto.data >= de, OSCusto.data <= ate).scalar()
        parte = {"titulo": "Produção", "link": "/secao/producao", "itens": [
            {"texto": f"{len(atrasadas)} OS atrasada(s)", "alerta": bool(atrasadas), "link": "/os/cronograma",
             "detalhe": ", ".join(f"OS {o.numero}" for o in atrasadas[:6])},
            {"texto": f"{len(proximas)} entrega(s) nesta semana", "link": "/os/cronograma",
             "detalhe": ", ".join(f"OS {o.numero} ({o.previsao:%d/%m})" for o in proximas[:6])},
            {"texto": f"{abertas_semana} OS aberta(s) e {len(encerradas)} encerrada(s) na semana passada"},
            {"texto": f"{Decimal(horas or 0).normalize():f} h apontadas na semana passada", "link": "/apontar"}]}
        if u.pode("os") or u.pode("financeiro"):
            from erp.services import margem, orcamento
            linhas = [margem.linha(o) for o in orcamento.precarregar(encerradas)]
            receita = sum((x["receita"] for x in linhas), ZERO)
            resultado = sum((x["resultado_real"] for x in linhas), ZERO)
            if linhas:
                pct = (resultado * 100 / receita).quantize(Decimal("0.1")) if receita else None
                piores = sorted((x for x in linhas if x["margem_real"] is not None), key=lambda x: x["margem_real"])[:3]
                parte["itens"].append({"texto": f"Encerradas: resultado {brl(resultado)}"
                                                + (f" (margem {pct}%)" if pct is not None else ""),
                                       "alerta": resultado < 0, "link": "/os/margem",
                                       "detalhe": "menores margens: " + ", ".join(
                                           f"OS {x['os'].numero} {x['margem_real']:.0f}%" for x in piores)
                                       if piores else ""})
        r["partes"].append(parte)
    if u.pode("os") or u.pode("vendas"):
        from erp.services import funil
        f = funil.painel(de - timedelta(days=83), d)  # últimos 90 dias
        aprovadas_semana = [x for x in f["colunas"]["aprovada"] if x["o"].proposta_resposta_em
                            and de <= (x["o"].proposta_resposta_em - timedelta(hours=3)).date() <= ate]
        r["partes"].append({"titulo": "Propostas", "link": "/os/propostas", "itens": [
            {"texto": f"{len(aprovadas_semana)} aprovada(s) na semana passada "
                      f"({brl(sum((x['valor'] for x in aprovadas_semana), ZERO))})"},
            {"texto": f"{f['tot']['enviada']['n'] + f['tot']['aberta']['n']} aguardando o cliente "
                      f"({brl(f['em_aberto'])})", "link": "/os/propostas"},
            {"texto": f"taxa de aprovação nos últimos 90 dias: {f['conversao']}%" if f["conversao"] is not None
             else "sem propostas respondidas nos últimos 90 dias"}]})
    if u.pode("financeiro"):
        from erp.services import financeiro
        res = financeiro.resumo()
        recebido = db.session.query(db.func.coalesce(db.func.sum(Lancamento.valor_pago), 0)).filter(
            Lancamento.tipo == "receber", Lancamento.pago_em >= de, Lancamento.pago_em <= ate).scalar()
        pago = db.session.query(db.func.coalesce(db.func.sum(Lancamento.valor_pago), 0)).filter(
            Lancamento.tipo == "pagar", Lancamento.pago_em >= de, Lancamento.pago_em <= ate).scalar()
        r["partes"].append({"titulo": "Caixa", "link": "/financeiro/alertas", "itens": [
            {"texto": f"Semana passada: recebido {brl(recebido)} · pago {brl(pago)}"},
            {"texto": f"Nesta semana: a receber {brl(res['receber']['semana'])} · a pagar {brl(res['pagar']['semana'])}",
             "link": "/financeiro/fluxo"},
            {"texto": f"Vencidas: a receber {brl(res['receber']['vencido'])} · a pagar {brl(res['pagar']['vencido'])}",
             "alerta": bool(res["receber"]["vencido"] or res["pagar"]["vencido"]), "link": "/financeiro/alertas"}]})
    if u.pode("compras_ver") or u.pode("estoque_ver"):
        itens = []
        if u.pode("compras_ver"):
            from erp.services import cotacao, historico_preco
            acima = 0
            abertas = Cotacao.query.filter_by(status="aberta").all()
            for c in abertas:
                alertas, _ = historico_preco.alertas_cotacao(c, cotacao.matriz(c))
                acima += sum(1 for a in alertas.values() if a["tipo"] == "acima")
            itens.append({"texto": f"{len(abertas)} cotação(ões) aberta(s)"
                                   + (f", {acima} preço(s) acima do histórico" if acima else ""),
                          "alerta": bool(acima), "link": "/compras/cotacoes/"})
            itens.append({"texto": f"{Compra.query.filter_by(status='enviada').count()} pedido(s) a receber",
                          "link": "/compras/"})
        if u.pode("estoque_ver"):
            baixo = Produto.query.filter(Produto.ativo.is_(True), Produto.estoque_minimo > 0,
                                         Produto.estoque < Produto.estoque_minimo).count()
            itens.append({"texto": f"{baixo} material(is) abaixo do estoque mínimo", "alerta": bool(baixo),
                          "link": "/compras/sugestao" if u.pode("compras") else "/estoque/"})
        r["partes"].append({"titulo": "Compras e estoque", "link": "/secao/compras", "itens": itens})
    return r


def texto_curto(r):
    """Uma linha por parte, para a notificação."""
    linhas = []
    for p in r["partes"]:
        destaque = [i["texto"] for i in p["itens"] if i.get("alerta")] or [p["itens"][0]["texto"]]
        linhas.append(f"{p['titulo']}: {destaque[0]}")
    return " · ".join(linhas)[:290]


def texto_email(r, url_base):
    linhas = [f"Resumo da semana ({r['de']:%d/%m} a {r['ate']:%d/%m})", ""]
    for p in r["partes"]:
        linhas.append(p["titulo"].upper())
        for i in p["itens"]:
            linhas.append(("! " if i.get("alerta") else "- ") + i["texto"] + (f" — {i['detalhe']}" if i.get("detalhe") else ""))
        linhas.append("")
    linhas.append(f"Ver no sistema: {url_base}/relatorios/resumo-semanal")
    return "\n".join(linhas)


def rotina(agora_brasilia=None, url_base=""):
    """Segunda de manhã: notificação e e-mail para quem recebe o resumo, uma vez por semana."""
    from erp.models import AvisoEnviado
    from erp.services import avisos, correio
    agora_brasilia = agora_brasilia or (agora_utc() - timedelta(hours=3))
    if agora_brasilia.weekday() != 0 or agora_brasilia.hour < HORA:
        return []
    d = agora_brasilia.date()
    chave = f"resumo_semanal:{d.isocalendar()[0]}-{d.isocalendar()[1]}"
    if AvisoEnviado.query.filter_by(chave=chave).first():
        return []
    db.session.add(AvisoEnviado(chave=chave))
    db.session.flush()
    enviados = []
    for u in Usuario.query.filter_by(ativo=True).all():
        if not any(u.pode(a) for a in avisos.TIPOS["resumo_semanal"][1]) or "resumo_semanal" in avisos.desligados(u):
            continue
        r = montar(u, d)
        if not r["partes"]:
            continue
        n = avisos.para_usuarios([u], f"Resumo da semana · {r['de']:%d/%m} a {r['ate']:%d/%m}", texto_curto(r),
                                 "/relatorios/resumo-semanal", "resumo-semanal")
        mandou_email = False
        if correio.ligado() and u.email:
            try:
                correio.enviar(u.email, f"Resumo da semana · {u.empresa.nome}", texto_email(r, url_base))
                mandou_email = True
            except correio.ErroCorreio:
                pass
        if n or mandou_email:
            enviados.append(f"{u.nome}: {n} aparelho(s)" + (", e-mail" if mandou_email else ""))
    return [f"resumo semanal: {'; '.join(enviados)}"] if enviados else []
