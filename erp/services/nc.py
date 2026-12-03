"""Não conformidade (RNC): o que deu errado, a correção na hora, a causa, a ação para não repetir (com responsável e
prazo), a verificação de que funcionou e o fechamento. Abre à mão ou sozinha, a partir de um item reprovado no
checklist de qualidade ou de um ensaio de solda reprovado; o vencido é cobrado no celular."""
from datetime import timedelta
from decimal import InvalidOperation

from erp.models import NaoConformidade, OrdemServico, Usuario, agora_utc, db, proximo_numero
from erp.util import hoje

ORIGENS = {"inspecao": "Inspeção de qualidade", "ensaio": "Ensaio de solda (END)", "garantia": "Chamado de garantia",
           "recebimento": "Recebimento de material", "processo": "Processo interno", "cliente": "Reclamação do cliente",
           "fornecedor": "Fornecedor"}
GRAVIDADES = {"baixa": "Baixa", "media": "Média", "alta": "Alta"}
STATUS = {"aberta": "Aberta", "em_acao": "Em ação", "verificacao": "Verificando a eficácia", "fechada": "Fechada",
          "cancelada": "Cancelada"}
PRAZO_PADRAO = 15  # dias para a ação corretiva


class ErroNC(Exception):
    pass


def _txt(v, n):
    return (v or "").strip()[:n]


def abrir(titulo, origem, descricao="", os_id=None, gravidade="media", autor="", **ligacoes):
    titulo = " ".join((titulo or "").split())[:160]
    if len(titulo) < 5:
        raise ErroNC("Diga em poucas palavras o que deu errado.")
    if origem not in ORIGENS:
        raise ErroNC("Escolha a origem.")
    if os_id and not OrdemServico.query.filter_by(id=os_id).first():
        raise ErroNC("OS não encontrada.")
    x = NaoConformidade(numero=proximo_numero("nao_conformidade"), origem=origem, titulo=titulo,
                        descricao=_txt(descricao, 4000), os_id=os_id or None,
                        gravidade=gravidade if gravidade in GRAVIDADES else "media",
                        prazo=hoje() + timedelta(days=PRAZO_PADRAO), aberta_por=(autor or "")[:120], **ligacoes)
    db.session.add(x)
    db.session.flush()
    if x.os_id:
        from erp.services import almox
        almox.registrar(x.os, "qualidade", f"Não conformidade RNC {x.numero} aberta: {titulo}", autor)
    from erp.services import avisos
    avisos.avisar("nc", f"Não conformidade RNC {x.numero}", titulo[:150], f"/qualidade/nc/{x.id}", f"nc-{x.id}")
    return x


def salvar(x, f, autor=""):
    """Atualiza a análise e a ação. Mudar para 'em ação' pede causa e ação; para 'verificação', a correção."""
    if x.status in ("fechada", "cancelada"):
        raise ErroNC("RNC fechada não muda. Abra outra se o problema voltou.")
    for campo, n in (("descricao", 4000), ("correcao", 4000), ("causa", 4000), ("acao", 4000), ("verificacao", 4000)):
        if campo in f:
            setattr(x, campo, _txt(f.get(campo), n))
    if f.get("gravidade") in GRAVIDADES:
        x.gravidade = f["gravidade"]
    if "responsavel" in f:
        uid = f.get("responsavel")
        if uid:
            u = Usuario.query.filter_by(id=int(uid), ativo=True).first()
            if u is None:
                raise ErroNC("Responsável não encontrado.")
            x.responsavel_id = u.id
        else:
            x.responsavel_id = None
    if "custo" in f:
        from erp.util import CENTAVO, numero
        try:
            x.custo = numero(f.get("custo"), CENTAVO) if (f.get("custo") or "").strip() else None
        except (ValueError, InvalidOperation):
            raise ErroNC("Custo inválido.")
    novo = f.get("status")
    if novo and novo != x.status:
        if novo not in ("aberta", "em_acao", "verificacao"):
            raise ErroNC("Situação inválida.")
        if novo in ("em_acao", "verificacao") and not (x.causa and x.acao and x.responsavel_id):
            raise ErroNC("Para seguir, preencha a causa, a ação corretiva e o responsável.")
        if novo == "verificacao" and not x.correcao:
            raise ErroNC("Descreva a correção feita antes de verificar a eficácia.")
        x.status = novo


def definir_prazo(x, prazo):
    if prazo and prazo < hoje():
        raise ErroNC("O prazo já passou.")
    x.prazo = prazo


def fechar(x, eficaz, verificacao, autor=""):
    if x.status in ("fechada", "cancelada"):
        raise ErroNC("Esta RNC já foi encerrada.")
    verificacao = _txt(verificacao, 4000) or x.verificacao
    if not (x.causa and x.acao and x.correcao):
        raise ErroNC("Para fechar: correção, causa e ação corretiva preenchidas.")
    if len(verificacao or "") < 10:
        raise ErroNC("Diga como foi verificado que a ação funcionou (ex.: reensaio aprovado, 3 obras sem repetir).")
    x.verificacao, x.eficaz = verificacao, bool(eficaz)
    if not x.eficaz:
        # não funcionou: continua em ação, com prazo novo
        x.status, x.prazo = "em_acao", hoje() + timedelta(days=PRAZO_PADRAO)
        return
    x.status, x.fechada_por, x.fechada_em = "fechada", (autor or "")[:120], agora_utc()
    if x.os_id:
        from erp.services import almox
        almox.registrar(x.os, "qualidade", f"RNC {x.numero} fechada: {x.titulo}", autor)


def cancelar(x, motivo, autor=""):
    if x.status in ("fechada", "cancelada"):
        raise ErroNC("Esta RNC já foi encerrada.")
    motivo = _txt(motivo, 300)
    if len(motivo) < 5:
        raise ErroNC("Diga por que está cancelando (ex.: aberta por engano).")
    x.status, x.verificacao, x.fechada_por, x.fechada_em = "cancelada", f"Cancelada: {motivo}", (autor or "")[:120], \
        agora_utc()


def vencidas(d=None):
    d = d or hoje()
    return (NaoConformidade.query.filter(NaoConformidade.status.in_(("aberta", "em_acao", "verificacao")),
                                         NaoConformidade.prazo < d)
            .order_by(NaoConformidade.prazo).all())


def painel(d=None, status=None):
    d = d or hoje()
    q = NaoConformidade.query.options(db.selectinload(NaoConformidade.os), db.selectinload(NaoConformidade.responsavel))
    if status == "abertas":
        q = q.filter(NaoConformidade.status.in_(("aberta", "em_acao", "verificacao")))
    elif status in STATUS:
        q = q.filter(NaoConformidade.status == status)
    lista = q.order_by(NaoConformidade.numero.desc()).limit(300).all()
    ano = d - timedelta(days=365)
    por_origem = dict(db.session.query(NaoConformidade.origem, db.func.count(NaoConformidade.id))
                      .filter(NaoConformidade.aberta_em >= ano, NaoConformidade.status != "cancelada")
                      .group_by(NaoConformidade.origem).all())
    abertas = NaoConformidade.query.filter(NaoConformidade.status.in_(("aberta", "em_acao", "verificacao"))).count()
    return {"lista": lista, "abertas": abertas, "vencidas": vencidas(d), "por_origem": por_origem, "hoje": d}


def da_os(o):
    return NaoConformidade.query.filter_by(os_id=o.id).order_by(NaoConformidade.numero).all()


def rotina(d=None):
    """De manhã: avisa o responsável de cada RNC vencida (uma vez por dia)."""
    from erp.models import AvisoEnviado
    from erp.services import avisos
    d = d or hoje()
    linhas = []
    for x in vencidas(d):
        chave = f"nc:{x.id}:{d.isoformat()}"
        if AvisoEnviado.query.filter_by(chave=chave).first():
            continue
        db.session.add(AvisoEnviado(chave=chave))
        texto = f"Prazo era {x.prazo:%d/%m}. {x.titulo[:120]}"
        if x.responsavel and x.responsavel.ativo and "nc" not in avisos.desligados(x.responsavel):
            n = avisos.para_usuarios([x.responsavel], f"RNC {x.numero} vencida", texto, f"/qualidade/nc/{x.id}",
                                     f"nc-{x.id}")
        else:
            n = avisos.avisar("nc", f"RNC {x.numero} vencida (sem responsável)", texto, f"/qualidade/nc/{x.id}",
                              f"nc-{x.id}")
        linhas.append(f"RNC {x.numero} vencida ({n} aparelho(s))")
    return linhas
