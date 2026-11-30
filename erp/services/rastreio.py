"""Rastreabilidade do material: certificado da usina (corrida/lote, norma) guardado na entrada e ligado às OS que
usaram o material (pela saída do almoxarifado ou à mão). Os certificados entram no data book da OS."""
from erp.models import CertificadoMaterial, MovimentoEstoque, OrdemServico, OSCertificado, db

TIPOS_ARQUIVO = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
LIMITE = 10 * 1024 * 1024


class ErroRastreio(Exception):
    pass


def _t(v, n):
    return " ".join((v or "").split())[:n]


def cadastrar(p, corrida, norma="", usina="", nota="", fornecedor_id=None, data=None, obs="", arquivo=None, autor=""):
    corrida = _t(corrida, 60)
    if not corrida:
        raise ErroRastreio("Informe a corrida (ou lote) que está no certificado.")
    c = CertificadoMaterial(produto_id=p.id, corrida=corrida, norma=_t(norma, 120), usina=_t(usina, 120),
                            nota=_t(nota, 60), fornecedor_id=fornecedor_id or None, data=data, obs=_t(obs, 300),
                            autor=(autor or "")[:120])
    if arquivo and arquivo[1]:
        nome = arquivo[0].rsplit("/", 1)[-1][:160]
        ext = ("." + nome.rsplit(".", 1)[-1].lower()) if "." in nome else ""
        if ext not in TIPOS_ARQUIVO:
            raise ErroRastreio("Certificado: envie PDF ou foto (JPG, PNG).")
        if len(arquivo[1]) > LIMITE:
            raise ErroRastreio("Certificado passa de 10 MB.")
        c.arquivo_nome, c.arquivo_mime, c.arquivo = nome, TIPOS_ARQUIVO[ext], arquivo[1]
    db.session.add(c)
    db.session.flush()
    return c


def do_produto(p):
    return (CertificadoMaterial.query.filter_by(produto_id=p.id)
            .order_by(CertificadoMaterial.data.desc().nullslast(), CertificadoMaterial.id.desc()).all())


def ligar(o, c, autor=""):
    if OSCertificado.query.filter_by(os_id=o.id, certificado_id=c.id).first():
        return None
    x = OSCertificado(os_id=o.id, certificado_id=c.id, autor=(autor or "")[:120])
    db.session.add(x)
    from erp.services import almox
    almox.registrar(o, "qualidade", f"Certificado ligado: {c.produto.nome} corrida {c.corrida}", autor)
    return x


def da_os(o):
    """Certificados da OS: pelas saídas de material (com lote) e os ligados à mão. [{"c", "origem", "qtd"}]"""
    saida = {}
    for m in MovimentoEstoque.query.filter(MovimentoEstoque.os_id == o.id,
                                           MovimentoEstoque.certificado_id.isnot(None)).all():
        x = saida.setdefault(m.certificado_id, {"c": db.session.get(CertificadoMaterial, m.certificado_id),
                                                "origem": "saída", "qtd": 0})
        x["qtd"] += -m.quantidade  # retirada é negativa, devolução positiva
    for v in OSCertificado.query.filter_by(os_id=o.id).all():
        saida.setdefault(v.certificado_id, {"c": v.certificado, "origem": "ligado à mão", "qtd": None, "vinculo": v})
    return sorted((x for x in saida.values() if x["c"]), key=lambda x: (x["c"].produto.nome, x["c"].corrida))


def sem_certificado(o):
    """Materiais consumidos na OS que têm certificado cadastrado mas nenhum ligado à OS (pendência do data book)."""
    from erp.services import almox
    ligados = {x["c"].produto_id for x in da_os(o)}
    faltam = []
    for l in almox.resumo_os(o)["itens"]:
        if l["consumo"] > 0 and l["p"].id not in ligados and l["p"].tipo == "materia_prima":
            faltam.append(l["p"])
    return faltam


def usos(c):
    """Onde o certificado foi usado: [{"os", "qtd", "origem"}]."""
    por_os = {}
    for m in MovimentoEstoque.query.filter_by(certificado_id=c.id).all():
        if m.os_id:
            x = por_os.setdefault(m.os_id, {"os": db.session.get(OrdemServico, m.os_id), "qtd": 0, "origem": "saída"})
            x["qtd"] += -m.quantidade
    for v in OSCertificado.query.filter_by(certificado_id=c.id).all():
        por_os.setdefault(v.os_id, {"os": db.session.get(OrdemServico, v.os_id), "qtd": None, "origem": "ligado à mão"})
    return sorted(por_os.values(), key=lambda x: -x["os"].numero)
