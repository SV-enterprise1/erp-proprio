"""Ensaios não destrutivos (END) das juntas soldadas: o laudo de cada método, por junta. Reprovado abre a não
conformidade sozinho e deixa a junta com reparo pendente até o reensaio aprovado."""
from erp.models import EnsaioSolda, SoldaOS, db
from erp.util import hoje

METODOS = {"VT": "Visual (VT)", "LP": "Líquido penetrante (LP)", "PM": "Partícula magnética (PM)",
           "US": "Ultrassom (US)", "RX": "Radiografia (RX)"}


class ErroEnsaio(Exception):
    pass


def _txt(v, n):
    return " ".join((v or "").split())[:n]


def registrar(o, f, data, arquivo=None, autor=""):
    """Grava o ensaio. Reprovado: abre a RNC. Aprovado depois de um reprovado: vira o reensaio dele."""
    from erp.services import almox, nc
    from erp.services.pessoas import ErroPessoas, _arquivo
    s = SoldaOS.query.filter_by(id=int(f.get("solda") or 0), os_id=o.id).first()
    if s is None:
        raise ErroEnsaio("Escolha a junta soldada desta OS.")
    metodo = f.get("metodo")
    if metodo not in METODOS:
        raise ErroEnsaio("Escolha o método do ensaio.")
    resultado = f.get("resultado")
    if resultado not in ("aprovado", "reprovado"):
        raise ErroEnsaio("Escolha o resultado: aprovado ou reprovado.")
    data = data or hoje()
    if data > hoje():
        raise ErroEnsaio("A data do ensaio está no futuro.")
    if data < s.data:
        raise ErroEnsaio("O ensaio está antes da data da solda.")
    inspetor = _txt(f.get("inspetor"), 120)
    if not inspetor:
        raise ErroEnsaio("Informe quem fez o ensaio (inspetor).")
    defeito = _txt(f.get("defeito"), 300)
    if resultado == "reprovado" and len(defeito) < 3:
        raise ErroEnsaio("Descreva o defeito encontrado (ex.: trinca de 8 mm no cordão de raiz).")
    anterior = situacao(s).get(metodo)
    x = EnsaioSolda(os_id=o.id, solda_id=s.id, metodo=metodo, data=data, resultado=resultado, defeito=defeito,
                    extensao=_txt(f.get("extensao"), 20) or "100%", criterio=_txt(f.get("criterio"), 120),
                    inspetor=inspetor, qualificacao=_txt(f.get("qualificacao"), 80), laudo=_txt(f.get("laudo"), 40),
                    reensaio_de=anterior.id if anterior and anterior.resultado == "reprovado" else None,
                    autor=(autor or "")[:120])
    try:
        _arquivo(x, arquivo)
    except ErroPessoas as e:
        raise ErroEnsaio(str(e))
    db.session.add(x)
    db.session.flush()
    almox.registrar(o, "qualidade", f"Ensaio {METODOS[metodo]} da junta {s.junta}: {resultado}"
                    + (f" ({defeito})" if defeito else "") + (" · reensaio depois do reparo" if x.reensaio_de else ""),
                    autor)
    if resultado == "reprovado":
        nc.abrir(f"Junta {s.junta} reprovada no {METODOS[metodo]}", "ensaio",
                 f"{defeito}. Inspetor: {inspetor}" + (f", laudo {x.laudo}" if x.laudo else "") + ".",
                 os_id=o.id, gravidade="alta" if metodo in ("US", "RX") else "media", autor=autor, ensaio_id=x.id)
    return x


def situacao(s):
    """O último ensaio de cada método da junta: {método: ensaio}."""
    ultimo = {}
    for e in EnsaioSolda.query.filter_by(solda_id=s.id).order_by(EnsaioSolda.data, EnsaioSolda.id).all():
        ultimo[e.metodo] = e
    return ultimo


def da_os(o):
    """Juntas da OS com os ensaios e se há reparo pendente."""
    from erp.services import soldagem
    soldas = soldagem.da_os(o)
    todos = {}
    for e in EnsaioSolda.query.filter_by(os_id=o.id).order_by(EnsaioSolda.data, EnsaioSolda.id).all():
        todos.setdefault(e.solda_id, []).append(e)
    linhas = []
    for s in soldas:
        lista = todos.get(s.id, [])
        ultimo = {}
        for e in lista:
            ultimo[e.metodo] = e
        pendente = [m for m, e in ultimo.items() if e.resultado == "reprovado"]
        linhas.append({"s": s, "ensaios": lista, "ultimo": ultimo, "reparo": pendente})
    return {"linhas": linhas, "reparos": sum(1 for l in linhas if l["reparo"]),
            "ensaiadas": sum(1 for l in linhas if l["ultimo"]), "total": len(linhas)}
