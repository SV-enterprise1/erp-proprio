"""Notificações no celular: quem recebe, o quê, e os avisos de rotina (uma vez por dia).

Cada tipo de aviso vai para quem tem a área do sistema correspondente e não desligou aquele tipo. O envio sai em
segundo plano (não atrasa a tela de quem fez a ação). Inscrição vencida (o aparelho desinstalou ou bloqueou) é
apagada sozinha."""
import threading
from datetime import timedelta

from flask import current_app, has_request_context, request

from erp.models import AvisoEnviado, Lancamento, OrdemServico, PushInscricao, Usuario, agora_utc, db
from erp.services import webpush
from erp.tenant import empresa_atual_id, usar_empresa
from erp.util import brl, hoje

# tipo: (nome na tela, quem recebe: alguma destas áreas)
TIPOS = {
    "cotacao_resposta": ("Fornecedor respondeu a cotação", ("compras",)),
    "ia_pronta": ("A IA terminou de ler (lista do cliente, projeto)", ("compras", "os")),
    "proposta_resposta": ("Cliente aprovou ou recusou a proposta", ("os", "vendas")),
    "entrega_assinada": ("Cliente assinou a entrega da obra", ("os",)),
    "resumo_semanal": ("Resumo da semana (segunda de manhã, também por e-mail)", ("relatorios", "config")),
    "os_atrasada": ("OS passou da previsão de entrega (de manhã)", ("os",)),
    "contas_dia": ("Contas vencendo hoje e vencidas (de manhã)", ("financeiro",)),
    "sst": ("Treinamentos (NR), trocas de EPI e qualificação de soldadores vencendo (segunda de manhã)", ("os", "almoxarifado")),
    "manutencao": ("Manutenção e calibração vencendo (segunda de manhã)", ("os", "almoxarifado")),
    "caixa": ("Previsão de caixa apertada nas próximas semanas (segunda de manhã)", ("financeiro",)),
    "pedido_atrasado": ("Pedido de compra atrasado (de manhã)", ("compras",)),
    "fornecedor_pedido": ("Fornecedor confirmou prazo ou mandou nota/certificado", ("compras",)),
    "erro_sistema": ("Erro no sistema (tela com erro, checagem depois da publicação)", ("config",)),
    "avaliacao_cliente": ("Cliente avaliou a obra (nota baixa avisa na hora)", ("os", "config")),
    "agenda_amanha": ("Minha agenda de amanhã (obra, carro e horário, à tarde)", ("os_ver",)),
    "chamado_garantia": ("Cliente abriu chamado depois da entrega (garantia)", ("os",)),
    "pos_obra": ("Oferecer manutenção: aniversário ou fim da garantia de uma obra", ("os", "vendas")),
    "rh": ("Férias e exames (ASO) vencendo (segunda de manhã)", ("rh",)),
    "documentos": ("Documentos da empresa vencendo: alvará, AVCB, certidões (segunda de manhã)", ("rh", "config",
                                                                                                  "financeiro")),
    "ferramentas": ("Ferramentas com devolução atrasada (segunda de manhã)", ("almoxarifado", "os")),
    "despesa": ("Despesa de campo de técnico para aprovar", ("financeiro",)),
    "desenho": ("Revisão nova de desenho numa OS (com as peças já cortadas)", ("os",)),
    "nc": ("Não conformidade aberta, e a vencida sem ação (de manhã)", ("os",)),
}
HORA_ROTINA = 7  # avisos do dia a partir das 7h (Brasília)


class ErroAviso(Exception):
    pass


def tipos_do_usuario(u):
    return {t: nome for t, (nome, areas) in TIPOS.items() if any(u.pode(a) for a in areas)}


def desligados(u):
    return {t for t in (u.avisos_desligados or "").split(",") if t}


def salvar_preferencias(u, ligados):
    u.avisos_desligados = ",".join(sorted(t for t in tipos_do_usuario(u) if t not in set(ligados)))


def inscrever(u, dados, aparelho=""):
    endpoint = str((dados or {}).get("endpoint") or "")
    chaves = (dados or {}).get("keys") or {}
    p256dh, auth = str(chaves.get("p256dh") or ""), str(chaves.get("auth") or "")
    if not webpush.endpoint_valido(endpoint):
        raise ErroAviso("Este navegador usa um serviço de notificação desconhecido.")
    try:
        if len(webpush.de_b64(p256dh)) != 65 or len(webpush.de_b64(auth)) != 16:
            raise ValueError
    except (ValueError, TypeError):
        raise ErroAviso("Chaves do aparelho inválidas.")
    x = db.session.execute(db.select(PushInscricao).filter_by(endpoint=endpoint),
                           execution_options={"todas_empresas": True}).scalar_one_or_none()
    if x is not None and x.empresa_id != u.empresa_id:
        db.session.delete(x)  # o aparelho passou para outra empresa
        db.session.flush()
        x = None
    if x is None:
        x = PushInscricao(endpoint=endpoint)
        db.session.add(x)
    x.usuario_id, x.p256dh, x.auth, x.falhas = u.id, p256dh, auth, 0
    x.aparelho = " ".join((aparelho or "").split())[:120]
    return x


def desinscrever(u, endpoint):
    for x in PushInscricao.query.filter_by(usuario_id=u.id, endpoint=endpoint or "").all():
        db.session.delete(x)


def _contato():
    c = current_app.config.get("VAPID_CONTATO")
    if c:
        return c
    if has_request_context():
        return request.host_url.rstrip("/")
    return "https://localhost"


def _mandar(app, eid, pacotes, contato):
    """Envia (fora da requisição) e apaga as inscrições vencidas."""
    vencidas, enviadas = [], []
    for iid, inscricao, dados in pacotes:
        try:
            webpush.enviar(inscricao, dados, contato)
            enviadas.append(iid)
        except webpush.Expirada:
            vencidas.append(iid)
        except webpush.FalhaEnvio as e:
            app.logger.warning("notificação não enviada: %s", e)
    with app.app_context(), usar_empresa(eid):
        try:
            for x in PushInscricao.query.filter(PushInscricao.id.in_(vencidas + enviadas)).all():
                if x.id in vencidas:
                    db.session.delete(x)
                else:
                    x.ultimo_envio = agora_utc()
            db.session.commit()
        finally:
            db.session.remove()


def para_usuarios(usuarios, titulo, texto, url="/painel", tag=None):
    """Manda para todos os aparelhos dos usuários. Devolve quantos aparelhos."""
    ids = [u.id for u in usuarios]
    if not ids:
        return 0
    inscricoes = PushInscricao.query.filter(PushInscricao.usuario_id.in_(ids)).all()
    if not inscricoes:
        return 0
    dados = {"titulo": titulo[:120], "texto": texto[:300], "url": url, "tag": tag or url}
    pacotes = [(x.id, {"endpoint": x.endpoint, "p256dh": x.p256dh, "auth": x.auth}, dados) for x in inscricoes]
    app = current_app._get_current_object()
    args = (app, empresa_atual_id(), pacotes, _contato())
    if app.testing:
        _mandar(*args)
    else:
        threading.Thread(target=_mandar, args=args, daemon=True, name="push").start()
    return len(pacotes)


def avisar(tipo, titulo, texto, url="/painel", tag=None, chave=None, exceto=None):
    """Aviso para quem tem a área do tipo e não o desligou. Com `chave`, manda só uma vez (rotinas)."""
    if chave:
        if AvisoEnviado.query.filter_by(chave=chave[:120]).first():
            return 0
        db.session.add(AvisoEnviado(chave=chave[:120]))
        db.session.flush()
    areas = TIPOS[tipo][1]
    usuarios = [u for u in Usuario.query.filter_by(ativo=True).all()
                if any(u.pode(a) for a in areas) and tipo not in desligados(u) and (exceto is None or u.id != exceto)]
    try:
        return para_usuarios(usuarios, titulo, texto, url, tag)
    except Exception:  # aviso nunca derruba a ação principal
        current_app.logger.exception("falha ao preparar notificação")
        return 0


def teste(u):
    n = para_usuarios([u], "Notificações ligadas", "É assim que os avisos do ERP vão chegar neste aparelho.",
                      "/avisos", "teste")
    if not n:
        raise ErroAviso("Nenhum aparelho com notificação ativada para o seu usuário.")
    return n


# ---------- avisos de rotina (uma vez por dia, de manhã) ----------
def rotina(agora_brasilia=None):
    """Chamado pelas rotinas de hora em hora, dentro da empresa. Devolve as linhas do resultado."""
    agora_brasilia = agora_brasilia or (agora_utc() - timedelta(hours=3))
    if agora_brasilia.hour < HORA_ROTINA or not PushInscricao.query.first():
        return []
    d = hoje()
    linhas = []
    atrasadas = (OrdemServico.query.filter(OrdemServico.status == "aberta", OrdemServico.previsao < d)
                 .order_by(OrdemServico.previsao).all())
    if atrasadas:
        nomes = ", ".join(f"{o.numero}" for o in atrasadas[:8]) + ("…" if len(atrasadas) > 8 else "")
        n = avisar("os_atrasada", f"{len(atrasadas)} OS atrasada(s)", f"Passaram da previsão de entrega: OS {nomes}.",
                   "/os/cronograma", "os-atrasadas", chave=f"os_atrasada:{d.isoformat()}")
        linhas.append(f"OS atrasadas: {len(atrasadas)} ({n} aparelho(s))")
    abertas = Lancamento.query.filter(Lancamento.pago_em.is_(None),
                                      Lancamento.vencimento <= d).all()
    if abertas:
        partes = []
        for tipo, rotulo in (("pagar", "a pagar"), ("receber", "a receber")):
            hoje_ = [l for l in abertas if l.tipo == tipo and l.vencimento == d]
            vencidas = [l for l in abertas if l.tipo == tipo and l.vencimento < d]
            if hoje_:
                partes.append(f"{len(hoje_)} {rotulo} hoje ({brl(sum(l.valor for l in hoje_))})")
            if vencidas:
                partes.append(f"{len(vencidas)} {rotulo} vencida(s) ({brl(sum(l.valor for l in vencidas))})")
        n = avisar("contas_dia", "Contas do dia", "; ".join(partes) + ".", "/financeiro/alertas", "contas-dia",
                   chave=f"contas_dia:{d.isoformat()}")
        linhas.append(f"contas: {'; '.join(partes)} ({n} aparelho(s))")
    from erp.services import agenda_equipe
    linhas += agenda_equipe.rotina(agora_brasilia)
    from erp.services import garantia
    linhas += garantia.rotina(d)
    from erp.services import portal_fornecedor
    atrasados = portal_fornecedor.atrasados(d)
    if atrasados:
        nomes = ", ".join(f"#{c.numero} {c.fornecedor.nome}" for c in atrasados[:5]) + ("…" if len(atrasados) > 5 else "")
        n = avisar("pedido_atrasado", f"{len(atrasados)} pedido(s) de compra atrasado(s)", f"Passaram do prazo: {nomes}.",
                   "/compras/?status=atrasada", "pedidos-atrasados", chave=f"pedido_atrasado:{d.isoformat()}")
        linhas.append(f"pedidos atrasados: {len(atrasados)} ({n} aparelho(s))")
    from erp.services import nc
    linhas += nc.rotina(d)
    if d.weekday() == 0:
        from erp.services import sst
        titulo, texto = sst.texto_aviso(d)
        if titulo:
            n = avisar("sst", titulo, texto, "/seguranca", "sst", chave=f"sst:{d.isoformat()}")
            linhas.append(f"segurança: {titulo} ({n} aparelho(s))")
        from erp.services import documentos, pessoas
        titulo, texto = pessoas.texto_aviso(d)
        if titulo:
            n = avisar("rh", titulo, texto, "/pessoas", "rh", chave=f"rh:{d.isoformat()}")
            linhas.append(f"pessoas: {titulo} ({n} aparelho(s))")
        titulo, texto = documentos.texto_aviso(d)
        if titulo:
            n = avisar("documentos", titulo, texto, "/documentos-empresa", "documentos", chave=f"documentos:{d.isoformat()}")
            linhas.append(f"documentos: {titulo} ({n} aparelho(s))")
        atrasadas_f = documentos.atrasadas(d)
        if atrasadas_f:
            n = avisar("ferramentas", f"{len(atrasadas_f)} ferramenta(s) com devolução atrasada",
                       "; ".join(f"{c.ferramenta.nome} com {c.colaborador.nome}" for c in atrasadas_f[:6]),
                       "/ferramentas", "ferramentas", chave=f"ferramentas:{d.isoformat()}")
            linhas.append(f"ferramentas atrasadas: {len(atrasadas_f)} ({n} aparelho(s))")
        from erp.services import soldagem
        titulo, texto = soldagem.texto_aviso(d)
        if titulo:
            n = avisar("sst", titulo, texto, "/soldagem", "soldagem", chave=f"soldagem:{d.isoformat()}")
            linhas.append(f"soldagem: {titulo} ({n} aparelho(s))")
        from erp.services import capacidade
        titulo, texto = capacidade.texto_aviso(d)
        if titulo:
            n = avisar("os_atrasada", titulo, texto, "/os/capacidade", "capacidade", chave=f"capacidade:{d.isoformat()}")
            linhas.append(f"capacidade: {titulo} ({n} aparelho(s))")
        from erp.services import manutencao
        titulo, texto = manutencao.texto_aviso(d)
        if titulo:
            n = avisar("manutencao", titulo, texto, "/maquinas", "manutencao", chave=f"manutencao:{d.isoformat()}")
            linhas.append(f"máquinas: {titulo} ({n} aparelho(s))")
        from erp.services import previsao_caixa
        titulo, texto = previsao_caixa.texto_aviso(d)
        if titulo:
            n = avisar("caixa", titulo, texto, "/financeiro/previsao", "caixa", chave=f"caixa:{d.isoformat()}")
            linhas.append(f"caixa: {titulo} ({n} aparelho(s))")
    return linhas
