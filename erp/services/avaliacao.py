"""Pesquisa de satisfação: depois da entrega, o cliente dá nota de 0 a 10 e comenta pelo portal. Nota 9 ou 10 vira
convite para avaliar no Google; nota até 6 avisa na hora para alguém ligar para o cliente. O painel mostra o NPS
(% de promotores − % de detratores)."""
from datetime import timedelta
from urllib.parse import quote

from erp.models import AvaliacaoCliente, Empresa, OrdemServico, db
from erp.util import hoje


class ErroAvaliacao(Exception):
    pass


def pode_avaliar(o):
    return bool(o.entrega_em) or o.status == "encerrada"


def registrar(o, nota, comentario="", nome="", pode_publicar=False):
    from erp.services import almox, avisos
    if not pode_avaliar(o):
        raise ErroAvaliacao("A avaliação abre depois da entrega.")
    if AvaliacaoCliente.query.filter_by(os_id=o.id).first():
        raise ErroAvaliacao("Esta obra já foi avaliada. Obrigado!")
    try:
        nota = int(nota)
    except (TypeError, ValueError):
        raise ErroAvaliacao("Escolha uma nota de 0 a 10.")
    if not 0 <= nota <= 10:
        raise ErroAvaliacao("Escolha uma nota de 0 a 10.")
    a = AvaliacaoCliente(os_id=o.id, nota=nota, comentario=(comentario or "").strip()[:3000],
                         nome=" ".join((nome or "").split())[:120], pode_publicar=bool(pode_publicar))
    db.session.add(a)
    almox.registrar(o, "cliente", f"Cliente avaliou: nota {nota}" + (f" · {a.comentario[:200]}" if a.comentario else ""),
                    a.nome or "cliente")
    titulo = (f"Atenção: nota {nota} na OS {o.numero}" if nota <= 6 else f"Nota {nota} na OS {o.numero}")
    avisos.avisar("avaliacao_cliente", titulo, f"{o.cliente.nome if o.cliente else ''}: {a.comentario[:150] or 'sem comentário'}",
                  f"/os/avaliacoes", f"avaliacao-{o.id}")
    return a


def classe(nota):
    return "promotor" if nota >= 9 else ("neutro" if nota >= 7 else "detrator")


def painel(dias=365):
    de = hoje() - timedelta(days=dias)
    from datetime import datetime
    lista = (AvaliacaoCliente.query.filter(AvaliacaoCliente.criado_em >= datetime.combine(de, datetime.min.time()))
             .options(db.joinedload(AvaliacaoCliente.os).joinedload(OrdemServico.cliente))
             .order_by(AvaliacaoCliente.criado_em.desc()).all())
    n = len(lista)
    prom = sum(1 for a in lista if a.nota >= 9)
    detr = sum(1 for a in lista if a.nota <= 6)
    entregues = OrdemServico.query.filter(OrdemServico.entrega_em.isnot(None), OrdemServico.interna.is_(False)).count()
    return {"lista": lista, "n": n, "nps": round((prom - detr) * 100 / n) if n else None,
            "media": round(sum(a.nota for a in lista) / n, 1) if n else None, "promotores": prom, "detratores": detr,
            "neutros": n - prom - detr, "pendentes_tratar": [a for a in lista if a.nota <= 6 and not a.tratada],
            "taxa_resposta": round(n * 100 / entregues) if entregues else None}


def whatsapp(o, url):
    from erp.services.pedido_preco import numero_whatsapp
    e = db.session.get(Empresa, o.empresa_id)
    texto = (f"Olá! Aqui é da {e.nome}. Como foi a obra \"{o.descricao}\" (OS {o.numero})? Leva 10 segundos: dê uma nota "
             f"de 0 a 10 por este link:\n{url}#avaliar\n\nObrigado!")
    n = numero_whatsapp(o.cliente.telefone if o.cliente else "")
    return f"https://wa.me/{n}?text={quote(texto)}" if n else f"https://wa.me/?text={quote(texto)}"
