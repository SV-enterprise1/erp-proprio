"""NFS-e no padrão nacional (Sistema Nacional NFS-e / Sefin Nacional), para serviço (montagem, instalação, mão de obra).

Fluxo: monta a DPS (Declaração de Prestação de Serviço) em XML, assina com o certificado A1 da empresa (o mesmo da
NF-e), compacta (gzip + base64) e manda por POST /nfse, com o certificado também na conexão (TLS mútuo). A Sefin
devolve a NFS-e com a chave de acesso (50 dígitos) e o número. O DANFSe (PDF) vem do ADN. Cancelamento é um evento
(e101101) mandado para /nfse/{chave}/eventos.

Ambiente 2 = produção restrita (teste, sem valor fiscal); 1 = produção. O município da empresa precisa ter aderido
ao emissor nacional (desde 2026 é o padrão), e a empresa precisa estar habilitada no cadastro nacional (CNC)."""
import base64
import gzip
import os
import re
import tempfile
from datetime import timedelta
from decimal import Decimal

from lxml import etree

from erp.models import NotaServico, agora_utc, db
from erp.services import fiscal

NS = "http://www.sped.fazenda.gov.br/nfse"
VERSAO = "1.00"
VER_APLIC = "erp-proprio 1.0"
URL = {1: "https://sefin.nfse.gov.br/SefinNacional", 2: "https://sefin.producaorestrita.nfse.gov.br/SefinNacional"}
DANFSE = {1: "https://adn.nfse.gov.br/danfse/{}", 2: "https://adn.producaorestrita.nfse.gov.br/danfse/{}"}
AMBIENTES = {1: "Produção", 2: "Produção restrita (teste)"}
MOTIVOS_CANCELAMENTO = {"1": "Erro na emissão", "2": "Serviço não prestado", "9": "Outros"}
# itens comuns da LC 116 para metalúrgica (código de tributação nacional: item, subitem e desdobramento)
SERVICOS = {"070201": "7.02 Execução de obras de construção civil, montagem e instalação (empreitada)",
            "070501": "7.05 Reparação, conservação e reforma de edifícios",
            "140101": "14.01 Manutenção e conserto de máquinas e equipamentos",
            "140501": "14.05 Serviços em bens de terceiros (corte, dobra, solda, pintura, galvanização...)",
            "140601": "14.06 Instalação e montagem de aparelhos, máquinas e equipamentos",
            "071701": "7.17 Escoramento, contenção de encostas e congêneres"}


class ErroNFSe(Exception):
    pass


def _so_digitos(v):
    return re.sub(r"\D", "", v or "")


def proximo(c):
    return c.nfse_proximo_1 if c.nfse_ambiente == 1 else c.nfse_proximo_2


def faltando(c):
    f = []
    if not c or len(_so_digitos(c.cnpj)) != 14:
        f.append("CNPJ da empresa")
    if c and len(_so_digitos(c.cod_municipio)) != 7:
        f.append("código IBGE do município da empresa")
    if c and not c.certificado:
        f.append("certificado A1")
    if c and not re.fullmatch(r"\d{6}", c.nfse_ctribnac or ""):
        f.append("código de tributação nacional do serviço (6 dígitos)")
    return f


def _sub(pai, tag, texto=None):
    el = etree.SubElement(pai, f"{{{NS}}}{tag}")
    if texto is not None:
        el.text = str(texto)
    return el


def _dec(v):
    return f"{Decimal(v).quantize(Decimal('0.01')):.2f}"


def _limpo(texto, limite):
    return " ".join((texto or "").split())[:limite]


def montar_dps(c, n, cliente, agora=None):
    """XML da DPS (sem assinatura) para a NotaServico n."""
    agora = agora or (agora_utc() - timedelta(hours=3, minutes=1))  # um minuto atrás: a Sefin recusa hora futura
    cnpj = _so_digitos(c.cnpj)
    c_mun = _so_digitos(c.cod_municipio)
    ident = f"DPS{c_mun}2{cnpj.zfill(14)}{str(n.serie).zfill(5)}{str(n.numero_dps).zfill(15)}"
    raiz = etree.Element(f"{{{NS}}}DPS", nsmap={None: NS}, versao=VERSAO)
    inf = _sub(raiz, "infDPS")
    inf.set("Id", ident)
    _sub(inf, "tpAmb", n.ambiente)
    _sub(inf, "dhEmi", agora.strftime("%Y-%m-%dT%H:%M:%S-03:00"))
    _sub(inf, "verAplic", VER_APLIC)
    _sub(inf, "serie", n.serie)
    _sub(inf, "nDPS", n.numero_dps)
    _sub(inf, "dCompet", (n.competencia or agora.date()).isoformat())
    _sub(inf, "tpEmit", 1)  # o próprio prestador emite
    _sub(inf, "cLocEmi", c_mun)
    prest = _sub(inf, "prest")
    _sub(prest, "CNPJ", cnpj)
    fone = _so_digitos(c.telefone)
    if 6 <= len(fone) <= 20:
        _sub(prest, "fone", fone)
    reg = _sub(prest, "regTrib")
    simples = c.crt in ("1", "2")
    _sub(reg, "opSimpNac", 3 if simples else 1)  # 3 = ME/EPP do Simples; 1 = não optante
    if simples:
        _sub(reg, "regApTribSN", 1)  # tributos apurados pelo Simples
    _sub(reg, "regEspTrib", 0)
    doc = _so_digitos(cliente.documento if cliente else "")
    if cliente and len(doc) in (11, 14):
        toma = _sub(inf, "toma")
        _sub(toma, "CNPJ" if len(doc) == 14 else "CPF", doc)
        _sub(toma, "xNome", _limpo(cliente.nome, 300))
        cmun_t, cep_t = _so_digitos(cliente.cod_municipio), _so_digitos(cliente.cep)
        if len(cmun_t) == 7 and len(cep_t) == 8 and cliente.endereco:
            end = _sub(toma, "end")
            nac = _sub(end, "endNac")
            _sub(nac, "cMun", cmun_t)
            _sub(nac, "CEP", cep_t)
            _sub(end, "xLgr", _limpo(cliente.endereco, 255))
            _sub(end, "nro", _limpo(cliente.numero, 60) or "S/N")
            if cliente.complemento:
                _sub(end, "xCpl", _limpo(cliente.complemento, 156))
            _sub(end, "xBairro", _limpo(cliente.bairro, 60) or "Centro")
        fone_t = _so_digitos(cliente.telefone)
        if 6 <= len(fone_t) <= 20:
            _sub(toma, "fone", fone_t)
        if cliente.email and "@" in cliente.email:
            _sub(toma, "email", _limpo(cliente.email, 80))
    serv = _sub(inf, "serv")
    loc = _sub(serv, "locPrest")
    _sub(loc, "cLocPrestacao", _so_digitos(n.local_prestacao) or c_mun)
    cs = _sub(serv, "cServ")
    _sub(cs, "cTribNac", n.ctribnac)
    if re.fullmatch(r"\d{3}", c.nfse_ctribmun or ""):
        _sub(cs, "cTribMun", c.nfse_ctribmun)
    _sub(cs, "xDescServ", _limpo(n.descricao, 2000))
    val = _sub(inf, "valores")
    _sub(_sub(val, "vServPrest"), "vServ", _dec(n.valor))
    trib = _sub(val, "trib")
    tm = _sub(trib, "tribMun")
    _sub(tm, "tribISSQN", 1)  # operação tributável
    if n.aliquota is not None:
        _sub(tm, "pAliq", _dec(n.aliquota))
    _sub(tm, "tpRetISSQN", 2 if n.iss_retido else 1)  # 2 = retido pelo tomador
    tot = _sub(trib, "totTrib")
    if simples and c.nfse_ptottrib_sn is not None:
        _sub(tot, "pTotTribSN", _dec(c.nfse_ptottrib_sn))
    else:
        _sub(tot, "indTotTrib", 0)  # não informa o total aproximado de tributos
    return raiz


# ---------- certificado ----------
def _pfx(c):
    fd, caminho = tempfile.mkstemp(suffix=".pfx")
    with os.fdopen(fd, "wb") as f:
        f.write(c.certificado)
    return caminho


def assinar(c, xml):
    from pynfe.processamento.assinatura import AssinaturaA1
    caminho = _pfx(c)
    try:
        return AssinaturaA1(caminho, fiscal.decifrar(c.certificado_senha)).assinar(xml, retorna_string=True)
    finally:
        os.remove(caminho)


class _TLS:
    """Certificado e chave em arquivos PEM temporários, para o requests (TLS mútuo)."""

    def __init__(self, c):
        self.c = c

    def __enter__(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.serialization import pkcs12
        chave, cert, extras = pkcs12.load_key_and_certificates(
            self.c.certificado, fiscal.decifrar(self.c.certificado_senha).encode())
        fd1, self.cert = tempfile.mkstemp(suffix=".pem")
        fd2, self.chave = tempfile.mkstemp(suffix=".pem")
        with os.fdopen(fd1, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
            for x in extras or []:
                f.write(x.public_bytes(serialization.Encoding.PEM))
        with os.fdopen(fd2, "wb") as f:
            f.write(chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        return (self.cert, self.chave)

    def __exit__(self, *a):
        for p in (self.cert, self.chave):
            try:
                os.remove(p)
            except OSError:
                pass


def _gz64(texto):
    return base64.b64encode(gzip.compress(texto.encode("utf-8"))).decode()


def _de_gz64(texto):
    return gzip.decompress(base64.b64decode(texto)).decode("utf-8")


def _erros(dados):
    lista = dados.get("erros") or dados.get("Erros") or []
    if isinstance(lista, dict):
        lista = [lista]
    partes = []
    for e in lista:
        if isinstance(e, dict):
            cod = e.get("Codigo") or e.get("codigo") or ""
            desc = e.get("Descricao") or e.get("descricao") or ""
            comp = e.get("Complemento") or e.get("complemento") or ""
            partes.append(" ".join(x for x in (f"[{cod}]" if cod else "", desc, f"({comp})" if comp else "") if x))
    return "; ".join(partes) or (dados.get("message") or dados.get("mensagem") or "")


def _pedir(c, metodo, caminho, base=None, **kw):
    import requests
    with _TLS(c) as cert:
        try:
            return requests.request(metodo, (base or URL[c.nfse_ambiente]) + caminho, cert=cert, timeout=60,
                                    headers={"User-Agent": "erp-proprio", "Accept": "application/json"}, **kw)
        except requests.RequestException as e:
            raise ErroNFSe(f"A Sefin Nacional não respondeu ({type(e).__name__}); tente de novo em instantes.")


# ---------- emissão ----------
def emitir(c, os_=None, cliente=None, valor=None, descricao="", ctribnac="", aliquota=None, iss_retido=False,
           local_prestacao="", competencia=None, autor=""):
    """Gera a DPS, manda e grava a NotaServico (autorizada ou rejeitada, com a mensagem)."""
    from erp.services import treino
    if treino.em_treino():
        raise ErroNFSe(treino.SEM_NOTA)
    falta = faltando(c)
    if falta:
        raise ErroNFSe("Complete a configuração da NFS-e: " + ", ".join(falta) + ".")
    valor = Decimal(valor or 0)
    if valor <= 0:
        raise ErroNFSe("Informe o valor do serviço.")
    if not _limpo(descricao, 2000):
        raise ErroNFSe("Descreva o serviço prestado.")
    ctribnac = _so_digitos(ctribnac) or c.nfse_ctribnac
    if not re.fullmatch(r"\d{6}", ctribnac):
        raise ErroNFSe("Código de tributação nacional: 6 dígitos (ex.: 070201).")
    if local_prestacao and len(_so_digitos(local_prestacao)) != 7:
        raise ErroNFSe("Local da prestação: código IBGE do município, 7 dígitos.")
    doc = _so_digitos(cliente.documento if cliente else "")
    if cliente and len(doc) not in (11, 14):
        raise ErroNFSe(f"Cadastre o CPF ou CNPJ de {cliente.nome} para emitir a NFS-e.")
    amb = c.nfse_ambiente
    numero = proximo(c)
    if amb == 1:
        c.nfse_proximo_1 += 1
    else:
        c.nfse_proximo_2 += 1
    n = NotaServico(os_id=os_.id if os_ else None, cliente_id=cliente.id if cliente else None, ambiente=amb,
                    serie=(c.nfse_serie or "1").strip() or "1", numero_dps=numero, valor=valor,
                    aliquota=aliquota, iss_retido=bool(iss_retido), ctribnac=ctribnac,
                    local_prestacao=_so_digitos(local_prestacao), descricao=_limpo(descricao, 2000),
                    competencia=competencia, autor=(autor or "")[:120], status="erro")
    db.session.add(n)
    db.session.flush()
    xml = assinar(c, montar_dps(c, n, cliente))
    n.xml_dps = xml
    r = _pedir(c, "POST", "/nfse", json={"dpsXmlGZipB64": _gz64(xml)})
    try:
        dados = r.json()
    except ValueError:
        dados = {}
    if r.status_code in (200, 201) and dados.get("chaveAcesso"):
        n.status, n.chave = "autorizada", dados["chaveAcesso"]
        if dados.get("nfseXmlGZipB64"):
            n.xml_nfse = _de_gz64(dados["nfseXmlGZipB64"])
            achado = re.search(r"<nNFSe>(\d+)</nNFSe>", n.xml_nfse)
            n.numero = achado.group(1) if achado else ""
        alertas = _erros({"erros": dados.get("alertas") or []})
        n.mensagem = f"Alertas: {alertas}" if alertas else ""
        if os_:
            from erp.services import almox
            almox.registrar(os_, "fiscal", f"NFS-e {n.numero or n.chave} emitida ({AMBIENTES[amb]})", autor)
    else:
        n.status = "rejeitada"
        n.mensagem = (_erros(dados) or f"Resposta {r.status_code} da Sefin Nacional.")[:4000]
    return n


def danfse(c, n):
    if n.status not in ("autorizada", "cancelada") or not n.chave:
        raise ErroNFSe("Só nota autorizada tem DANFSe.")
    r = _pedir(c, "GET", "", base=DANFSE[n.ambiente].format(n.chave))
    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
        raise ErroNFSe(f"O ADN não devolveu o PDF agora (resposta {r.status_code}); tente de novo mais tarde.")
    return r.content


def montar_cancelamento(c, n, codigo, motivo, agora=None):
    agora = agora or (agora_utc() - timedelta(hours=3, minutes=1))
    raiz = etree.Element(f"{{{NS}}}pedRegEvento", nsmap={None: NS}, versao=VERSAO)
    inf = _sub(raiz, "infPedReg")
    inf.set("Id", f"PRE{n.chave}101101001")
    _sub(inf, "tpAmb", n.ambiente)
    _sub(inf, "verAplic", VER_APLIC)
    _sub(inf, "dhEvento", agora.strftime("%Y-%m-%dT%H:%M:%S-03:00"))
    _sub(inf, "CNPJAutor", _so_digitos(c.cnpj))
    _sub(inf, "chNFSe", n.chave)
    _sub(inf, "nPedRegEvento", 1)
    ev = _sub(inf, "e101101")
    _sub(ev, "xDesc", "Cancelamento de NFS-e")
    _sub(ev, "cMotivo", codigo)
    _sub(ev, "xMotivo", motivo)
    return raiz


def cancelar(c, n, codigo, motivo, autor=""):
    if n.status != "autorizada":
        raise ErroNFSe("Só nota autorizada pode ser cancelada.")
    if codigo not in MOTIVOS_CANCELAMENTO:
        raise ErroNFSe("Escolha o motivo do cancelamento.")
    motivo = _limpo(motivo, 255)
    if len(motivo) < 15:
        raise ErroNFSe("Explique o motivo do cancelamento (pelo menos 15 letras).")
    xml = assinar(c, montar_cancelamento(c, n, codigo, motivo))
    r = _pedir(c, "POST", f"/nfse/{n.chave}/eventos", json={"pedidoRegistroEventoXmlGZipB64": _gz64(xml)})
    try:
        dados = r.json()
    except ValueError:
        dados = {}
    if r.status_code not in (200, 201):
        raise ErroNFSe("A Sefin não aceitou o cancelamento: " + (_erros(dados) or f"resposta {r.status_code}"))
    n.status, n.cancelada_em = "cancelada", agora_utc()
    n.mensagem = f"Cancelada: {MOTIVOS_CANCELAMENTO[codigo]} - {motivo}"
    if n.os:
        from erp.services import almox
        almox.registrar(n.os, "fiscal", f"NFS-e {n.numero or n.chave} cancelada", autor)
    return n
