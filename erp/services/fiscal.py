"""NF-e (modelo 55) a partir das vendas, uma configuração fiscal por empresa.

Adaptado do fiscal do site da DEPIS: dados do emitente, regras fiscais (CFOP, ICMS, IPI, PIS, COFINS), montagem da
nota, numeração sem repetir, emissão, consulta, cancelamento, carta de correção, inutilização, DANFE e XMLs para o
contador. O envio é de nfe_provedores.py (direto na SEFAZ com o certificado A1 de cada empresa).

Comece em HOMOLOGAÇÃO (testes, sem valor fiscal). Só depois de conferir com o contador, troque para PRODUÇÃO.
"""
import base64
import hashlib
import io
import re
import zipfile
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from flask import current_app
from sqlalchemy import select, update

from erp.models import ConfigFiscal, NotaEvento, NotaFiscal, PerfilFiscal, agora_utc, db
from erp.services import nfe_provedores as prov
from erp.services.vendas import FORMAS
from erp.tenant import empresa_atual_id
from erp.util import cnpj_valido, cpf_valido, numero, so_digitos

CENTAVO = Decimal("0.01")
CEM = Decimal(100)
UFS = ["AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB", "PE", "PI", "PR",
       "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO"]
SUL_SUDESTE = {"SP", "RJ", "MG", "PR", "SC", "RS"}
STATUS = {"processando": "Processando", "autorizada": "Autorizada", "rejeitada": "Rejeitada", "denegada": "Denegada",
          "cancelada": "Cancelada", "erro": "Sem resposta", "inutilizada": "Número inutilizado",
          "contingencia": "Contingência (a transmitir)"}
MOTIVO_SEM_RESPOSTA = "Sem comunicacao com a SEFAZ no momento da venda (falha de internet ou do servidor)"
MOTIVO_CONTINGENCIA = "SEFAZ indisponivel: NFC-e emitida em contingencia offline"
AMBIENTES = {2: "Homologação (testes, sem valor fiscal)", 1: "Produção (nota com valor fiscal)"}
CRT = {"1": "Simples Nacional", "2": "Simples Nacional, excesso de sublimite", "3": "Regime normal (Presumido ou Real)"}
SITUACOES = {"101": "101 · Simples, com permissão de crédito", "102": "102 · Simples, sem permissão de crédito",
             "103": "103 · Simples, isenção por faixa de receita", "300": "300 · Imune",
             "400": "400 · Não tributada pelo Simples",
             "500": "500 · ICMS já cobrado por substituição tributária (Simples)",
             "00": "00 · Tributada integralmente", "40": "40 · Isenta", "41": "41 · Não tributada",
             "60": "60 · ICMS já cobrado por substituição tributária"}
ORIGENS = {0: "0 · Nacional", 1: "1 · Estrangeira, importação direta", 2: "2 · Estrangeira, comprada no Brasil",
           3: "3 · Nacional com mais de 40% de conteúdo importado", 4: "4 · Nacional, processos básicos",
           5: "5 · Nacional com até 40% de conteúdo importado", 6: "6 · Estrangeira sem similar (CAMEX), importação direta",
           7: "7 · Estrangeira sem similar (CAMEX), comprada no Brasil", 8: "8 · Nacional com mais de 70% importado"}
IPI_CST = {"": "Sem IPI (comércio não equiparado à indústria)", "50": "50 · Saída tributada", "51": "51 · Alíquota zero",
           "52": "52 · Isenta", "53": "53 · Não tributada", "54": "54 · Imune", "55": "55 · Suspensão",
           "99": "99 · Outras saídas"}
PIS_CST = {"01": "01 · Tributável, alíquota básica", "04": "04 · Monofásica (revenda a alíquota zero)",
           "06": "06 · Alíquota zero", "07": "07 · Isenta", "08": "08 · Sem incidência", "09": "09 · Suspensão",
           "49": "49 · Outras operações de saída", "99": "99 · Outras operações"}
MOD_FRETE = {"0": "Por conta do emitente (CIF)", "1": "Por conta do destinatário (FOB)", "9": "Sem frete"}
INDICADOR_IE = {"1": "Contribuinte do ICMS (tem inscrição estadual)", "2": "Contribuinte isento de inscrição",
                "9": "Não contribuinte (pessoa física ou empresa sem IE)"}
# forma de pagamento da venda -> tPag da NF-e
TPAG = {"dinheiro": "01", "credito": "03", "debito": "04", "prazo": "05", "boleto": "15", "pix": "17"}
FRASE_SIMPLES = "DOCUMENTO EMITIDO POR ME OU EPP OPTANTE PELO SIMPLES NACIONAL. NAO GERA DIREITO A CREDITO FISCAL DE IPI."
CAMPOS_EMITENTE = {"razao_social": "Razão social", "nome_fantasia": "Nome fantasia", "cnpj": "CNPJ",
                   "ie": "Inscrição estadual", "crt": "Regime tributário", "logradouro": "Rua", "numero": "Número",
                   "complemento": "Complemento", "bairro": "Bairro", "municipio": "Cidade",
                   "cod_municipio": "Código IBGE da cidade", "uf": "Estado", "cep": "CEP", "telefone": "Telefone"}
OPCIONAIS = ("nome_fantasia", "complemento", "telefone")


def _q(v):
    return Decimal(v).quantize(CENTAVO, ROUND_HALF_UP)


def _campo(f, k, limite=60):
    return " ".join((f.get(k) or "").split())[:limite]


# ---------- senha do certificado (cifrada com a SECRET_KEY) ----------
def _fernet():
    from cryptography.fernet import Fernet
    chave = hashlib.sha256(("nfe-certificado|" + current_app.config["SECRET_KEY"]).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(chave))


def cifrar(texto):
    return _fernet().encrypt((texto or "").encode()).decode() if texto else ""


def decifrar(texto):
    if not texto:
        return ""
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(texto.encode()).decode()
    except InvalidToken:  # a SECRET_KEY mudou: é preciso enviar o certificado de novo
        return ""


# ---------- configuração da empresa ----------
def config():
    """A configuração fiscal da empresa logada (criada vazia na primeira vez)."""
    c = ConfigFiscal.query.first()
    if not c:
        from erp.models import Empresa
        emp = db.session.get(Empresa, empresa_atual_id())
        c = ConfigFiscal(razao_social=(emp.nome if emp else "")[:60], cnpj=(emp.documento or "") if emp else "",
                         uf=(emp.uf or "") if emp else "")
        db.session.add(c)
        db.session.flush()
    return c


def faltando(c=None):
    """Lista do que falta para emitir (vazia = pronto)."""
    c = c or config()
    faltam = [rotulo for k, rotulo in CAMPOS_EMITENTE.items() if k not in OPCIONAIS and not getattr(c, k)]
    if not perfil_padrao():
        faltam.append("regra fiscal padrão")
    if not c.certificado and current_app.config.get("NFE_PROVEDOR", "sefaz") == "sefaz":
        faltam.append("certificado digital A1")
    return faltam


def faltando_nfce(c=None):
    """O que falta para emitir NFC-e no ambiente atual (vazia = pronto)."""
    c = c or config()
    faltam = faltando(c)
    if not (getattr(c, f"csc_id_{c.ambiente}") and getattr(c, f"csc_{c.ambiente}")):
        faltam.append(f"CSC da NFC-e ({'produção' if c.ambiente == 1 else 'homologação'})")
    return faltam


def ler_config(c, f):
    """Valida e grava a configuração fiscal. Devolve erro ou None."""
    d = {k: _campo(f, k) for k in CAMPOS_EMITENTE}
    for k in ("cnpj", "cod_municipio", "cep", "telefone"):
        d[k] = so_digitos(d[k], 14)
    ie = (f.get("ie") or "").strip().upper()
    d["ie"] = "ISENTO" if ie == "ISENTO" else so_digitos(ie)
    d["uf"] = d["uf"].upper()
    if not d["razao_social"]:
        return "Informe a razão social."
    if not cnpj_valido(d["cnpj"]):
        return "CNPJ da empresa inválido."
    if not d["ie"] or (d["ie"] != "ISENTO" and not 2 <= len(d["ie"]) <= 14):
        return "Informe a inscrição estadual (só números)."
    if d["crt"] not in CRT:
        return "Escolha o regime tributário."
    for k in ("logradouro", "numero", "bairro", "municipio"):
        if not d[k]:
            return f"Informe {CAMPOS_EMITENTE[k].lower()} do endereço da empresa."
    if len(d["cod_municipio"]) != 7:
        return "O código IBGE da cidade tem 7 números (use Buscar pelo CEP)."
    if d["uf"] not in UFS:
        return "Estado inválido."
    if len(d["cep"]) != 8:
        return "CEP da empresa inválido."
    try:
        ambiente = int(f.get("ambiente") or 2)
        serie = int(f.get("serie") or 1)
        proximos = {a: int(f.get(f"proximo_{a}") or 1) for a in (1, 2)}
        nfce_serie = int(f.get("nfce_serie") or 1)
        nfce_proximos = {a: int(f.get(f"nfce_proximo_{a}") or 1) for a in (1, 2)}
        icms = numero(f.get("icms_interno"), CENTAVO) if (f.get("icms_interno") or "").strip() else None
    except (ValueError, ArithmeticError):
        return "Série, próximo número e alíquota precisam ser números."
    if ambiente not in AMBIENTES:
        ambiente = 2
    if not (0 <= serie <= 889 and 0 <= nfce_serie <= 889):
        return "A série vai de 0 a 889."
    if not all(1 <= n <= 999_999_999 for n in list(proximos.values()) + list(nfce_proximos.values())):
        return "O próximo número vai de 1 a 999.999.999."
    cscs = {}
    for a in (1, 2):
        csc_id, csc = so_digitos(f.get(f"csc_id_{a}"), 6), (f.get(f"csc_{a}") or "").strip()
        if csc and not 16 <= len(csc) <= 36:
            return "O CSC da NFC-e tem de 16 a 36 caracteres (copie do site da SEFAZ)."
        if csc and not csc_id:
            return "Informe o identificador do CSC (ID do token, ex.: 000001)."
        cscs[a] = (csc_id, csc)
    if icms is not None and not 0 <= icms <= 40:
        return "Alíquota interna de ICMS inválida."
    rt_cnpj = so_digitos(f.get("rt_cnpj"))
    if rt_cnpj and not cnpj_valido(rt_cnpj):
        return "CNPJ do responsável técnico inválido."
    for k, v in d.items():
        setattr(c, k, v)
    c.ambiente, c.serie, c.nfce_serie, c.icms_interno = ambiente, serie, nfce_serie, icms
    for modelo, prefixo, nums, s in ((55, "proximo", proximos, serie), (65, "nfce_proximo", nfce_proximos, nfce_serie)):
        for amb, n in nums.items():  # nunca volta para um número já usado na série
            usado = db.session.query(db.func.max(NotaFiscal.numero)).filter_by(
                modelo=modelo, ambiente=amb, serie=s).scalar()
            setattr(c, f"{prefixo}_{amb}", max(n, (usado or 0) + 1))
    for a, (csc_id, csc) in cscs.items():
        if csc_id:
            setattr(c, f"csc_id_{a}", csc_id)
        if csc:  # vazio = mantém o que já estava guardado
            setattr(c, f"csc_{a}", cifrar(csc))
        if f.get(f"apagar_csc_{a}"):
            setattr(c, f"csc_id_{a}", "")
            setattr(c, f"csc_{a}", "")
    if f.get("contingencia_auto_no_form"):
        c.nfce_contingencia_auto = bool(f.get("nfce_contingencia_auto"))
    c.natureza = _campo(f, "natureza") or "Venda de mercadoria"
    c.info = (f.get("info") or "").strip()[:2000]
    c.rt_cnpj, c.rt_fone = rt_cnpj, so_digitos(f.get("rt_fone"))
    c.rt_contato, c.rt_email = _campo(f, "rt_contato"), _campo(f, "rt_email")
    if not perfil_padrao():
        criar_perfil_padrao(c)
    return None


def salvar_certificado(c, dados, senha):
    """Guarda o .pfx (e a senha cifrada) depois de conferir que abre. Devolve erro ou None."""
    if not dados or len(dados) > 100_000:
        return "Envie o arquivo .pfx do certificado A1 (até 100 KB)."
    titular, venc = prov.ler_certificado(dados, senha)
    if titular is None:
        return venc
    c.certificado, c.certificado_senha = dados, cifrar(senha)
    c.certificado_titular, c.certificado_validade = titular[:300], venc
    return None


def consultar_cep(cep):
    """Endereço pelo CEP (ViaCEP): {logradouro, bairro, municipio, uf, cod_municipio, cep} ou None."""
    cep = so_digitos(cep, 8)
    if len(cep) != 8 or current_app.config.get("TESTING"):
        return None
    import requests
    try:
        r = requests.get(f"https://viacep.com.br/ws/{cep}/json/", timeout=5)
        j = r.json() if r.status_code == 200 else {}
    except Exception:
        return None
    if not j or j.get("erro"):
        return None
    return {"logradouro": j.get("logradouro", ""), "bairro": j.get("bairro", ""), "municipio": j.get("localidade", ""),
            "uf": j.get("uf", ""), "cod_municipio": j.get("ibge", ""), "cep": cep}


# ---------- regras fiscais ----------
def criar_perfil_padrao(c):
    if c.crt == "3":
        p = PerfilFiscal(nome="Revenda (regime normal)", padrao=True, icms_situacao="00", pis_cst="01",
                         pis_aliquota=Decimal("0.65"), cofins_cst="01", cofins_aliquota=Decimal("3.00"))
    else:
        p = PerfilFiscal(nome="Revenda (Simples Nacional)", padrao=True, icms_situacao="102", pis_cst="99",
                         cofins_cst="99")
    db.session.add(p)
    return p


def perfil_padrao():
    return PerfilFiscal.query.filter_by(padrao=True).first()


def perfil_de(p, cache=None):
    cache = {} if cache is None else cache
    pid = p.perfil_fiscal_id or 0
    if pid not in cache:
        cache[pid] = (PerfilFiscal.query.filter_by(id=pid).first() if pid else None) or perfil_padrao()
    return cache[pid]


def _pct(f, k, rotulo, vazio=Decimal(0)):
    texto = (f.get(k) or "").strip()
    if not texto:
        return vazio, None
    try:
        v = numero(texto, CENTAVO)
    except ValueError:
        return None, f"Confira {rotulo} (número, como 18 ou 3,65)."
    if not 0 <= v <= 100:
        return None, f"{rotulo.capitalize()} vai de 0 a 100%."
    return v, None


def ler_perfil(perfil, f):
    """Grava a regra fiscal. Devolve erro ou None."""
    nome = _campo(f, "nome")
    if not nome:
        return "Dê um nome à regra (ex.: Revenda, Produtos com ST)."
    cfops = [so_digitos(f.get(k)) for k in ("cfop_estadual", "cfop_interestadual")]
    if not all(len(c) == 4 for c in cfops) or cfops[0][0] != "5" or cfops[1][0] != "6":
        return "CFOP com 4 números: dentro do estado começa com 5 (ex.: 5102) e para outro estado com 6 (6102)."
    if f.get("icms_situacao") not in SITUACOES:
        return "Escolha a situação do ICMS (CSOSN ou CST)."
    valores = {}
    for k, rotulo, vazio in (("icms_aliquota", "a alíquota do ICMS", None), ("credito_sn", "o crédito do Simples", Decimal(0)),
                             ("ipi_aliquota", "a alíquota do IPI", Decimal(0)), ("pis_aliquota", "a alíquota do PIS", Decimal(0)),
                             ("cofins_aliquota", "a alíquota da COFINS", Decimal(0))):
        valores[k], erro = _pct(f, k, rotulo, vazio)
        if erro:
            return erro
    perfil.nome, perfil.cfop_estadual, perfil.cfop_interestadual = nome, cfops[0], cfops[1]
    perfil.icms_situacao = f["icms_situacao"]
    perfil.ipi_cst = f.get("ipi_cst") if f.get("ipi_cst") in IPI_CST else ""
    perfil.pis_cst = f.get("pis_cst") if f.get("pis_cst") in PIS_CST else "99"
    perfil.cofins_cst = f.get("cofins_cst") if f.get("cofins_cst") in PIS_CST else "99"
    perfil.ipi_enquadramento = so_digitos(f.get("ipi_enquadramento"))[:3] or "999"
    perfil.info_adicional = (f.get("info_adicional") or "").strip()[:500]
    for k, v in valores.items():
        setattr(perfil, k, v)
    if f.get("padrao") or not perfil_padrao():
        for outro in PerfilFiscal.query.filter_by(padrao=True).all():
            outro.padrao = False
        perfil.padrao = True
    return None


def ler_fiscal_produto(p, f):
    """Campos fiscais do cadastro do produto (NCM, CEST, origem, regra). Devolve erro ou None."""
    ncm, cest, ean = so_digitos(f.get("ncm")), so_digitos(f.get("cest")), so_digitos(f.get("ean"))
    if ncm and len(ncm) != 8:
        return "O NCM tem 8 números (ex.: 4802.56.10)."
    if cest and len(cest) != 7:
        return "O CEST tem 7 números."
    if ean and len(ean) not in (8, 12, 13, 14):
        return "O código de barras (EAN/GTIN) tem 8, 12, 13 ou 14 números."
    try:
        origem = int(f.get("origem") or 0)
    except ValueError:
        origem = -1
    if origem not in ORIGENS:
        return "Origem da mercadoria inválida."
    perfil = int(f["perfil_fiscal_id"]) if (f.get("perfil_fiscal_id") or "").isdigit() else None
    if perfil and not PerfilFiscal.query.filter_by(id=perfil).first():
        perfil = None
    p.ncm, p.cest, p.ean, p.origem, p.perfil_fiscal_id = ncm, cest, ean, origem, perfil
    return None


# ---------- montagem da nota ----------
def _ratear(total, pesos):
    """Divide `total` proporcional aos pesos, em centavos (a sobra vai para o último)."""
    total = _q(total)
    soma = sum(pesos, Decimal(0))
    if not total or not soma:
        return [Decimal(0)] * len(pesos)
    partes = [_q(total * p / soma) for p in pesos[:-1]]
    return partes + [total - sum(partes, Decimal(0))]


def aliquota_icms(c, uf_dest):
    """Interna da empresa dentro do estado; interestadual (7% do Sul/Sudeste para N/NE/CO/ES, 12% no resto)."""
    if c.uf == uf_dest:
        return Decimal(c.icms_interno) if c.icms_interno is not None else None
    return Decimal(7) if c.uf in SUL_SUDESTE and uf_dest not in SUL_SUDESTE else Decimal(12)


def _resp_tecnico(c):
    rt = {"cnpj": c.rt_cnpj or c.cnpj, "contato": c.rt_contato or c.razao_social[:60],
          "email": c.rt_email, "fone": c.rt_fone or c.telefone}
    return rt if rt["email"] and rt["fone"] else {}


def preparar(v):
    """Valores iniciais do formulário: o cadastro do cliente da venda (com o endereço pelo CEP, se faltar)."""
    cli = v.cliente
    if not cli:
        return {"nome": (v.cliente_nome or "")[:60], "indicador_ie": "9", "consumidor_final": "on",
                "mod_frete": "0" if v.acrescimo else "9", "volumes": "1"}
    end = {} if cli.cod_municipio else (consultar_cep(cli.cep) or {})
    doc = so_digitos(cli.documento)
    return {"nome": cli.nome[:60], "documento": doc, "ie": cli.ie or "",
            "indicador_ie": "1" if cli.ie and len(doc) == 14 else "9", "email": cli.email or "",
            "logradouro": (cli.endereco or end.get("logradouro", ""))[:60], "numero": cli.numero or "",
            "complemento": cli.complemento or "", "bairro": (cli.bairro or end.get("bairro", ""))[:60],
            "municipio": (cli.municipio or end.get("municipio", ""))[:60],
            "cod_municipio": cli.cod_municipio or end.get("cod_municipio", ""), "uf": cli.uf or end.get("uf", ""),
            "cep": cli.cep or "", "telefone": so_digitos(cli.telefone)[:14],
            "consumidor_final": "on" if len(doc) == 11 or not cli.ie else "",
            "mod_frete": "0" if v.acrescimo else "9", "volumes": "1"}


def ler_destinatario(f):
    d = {k: _campo(f, k) for k in ("nome", "logradouro", "numero", "complemento", "bairro", "municipio")}
    d.update(documento=so_digitos(f.get("documento")), ie=so_digitos(f.get("ie")), cep=so_digitos(f.get("cep")),
             cod_municipio=so_digitos(f.get("cod_municipio")), uf=(f.get("uf") or "").strip().upper(),
             email=_campo(f, "email"), telefone=so_digitos(f.get("telefone"))[:14],
             indicador_ie=f.get("indicador_ie") if f.get("indicador_ie") in INDICADOR_IE else "9")
    erros = []
    if not d["nome"]:
        erros.append("Informe o nome ou a razão social do destinatário.")
    if not ((len(d["documento"]) == 11 and cpf_valido(d["documento"])) or
            (len(d["documento"]) == 14 and cnpj_valido(d["documento"]))):
        erros.append("CPF ou CNPJ do destinatário inválido.")
    if d["indicador_ie"] == "1" and not 2 <= len(d["ie"]) <= 14:
        erros.append("Destinatário contribuinte precisa da inscrição estadual.")
    for k, rotulo in (("logradouro", "a rua"), ("numero", "o número"), ("bairro", "o bairro"), ("municipio", "a cidade")):
        if not d[k]:
            erros.append(f"Informe {rotulo} do destinatário.")
    if len(d["cod_municipio"]) != 7:
        erros.append("O código IBGE da cidade do destinatário tem 7 números (use Buscar pelo CEP).")
    if d["uf"] not in UFS:
        erros.append("Estado do destinatário inválido.")
    if len(d["cep"]) != 8:
        erros.append("CEP do destinatário inválido.")
    return d, erros


def _itens_e_texto(v, c, uf_d, info_extra=""):
    """Itens da nota (com impostos pela regra fiscal de cada produto) e as informações complementares.
    Devolve (itens, texto, avisos, erros)."""
    uf_e = c.uf
    itens_venda = sorted(v.itens, key=lambda i: i.id or 0)
    brutos = [_q(Decimal(i.preco) * Decimal(i.quantidade)) for i in itens_venda]
    descontos = _ratear(Decimal(v.desconto or 0), brutos)
    fretes = _ratear(Decimal(v.acrescimo or 0), brutos) if v.acrescimo else [Decimal(0)] * len(brutos)
    cache, itens, avisos, infos, erros = {}, [], [], [], []
    for i, bruto, desc, fr in zip(itens_venda, brutos, descontos, fretes):
        p = i.produto
        perfil = perfil_de(p, cache)
        if not p.ncm:
            erros.append(f"{p.nome}: falta o NCM no cadastro do produto.")
            continue
        sit = perfil.icms_situacao
        item = prov.Item(codigo=(p.codigo or str(p.id))[:60], descricao=p.nome[:120], ncm=p.ncm, cest=p.cest or "",
                         ean=p.ean or "", origem=p.origem or 0, unidade=p.unidade or "UN",
                         cfop=perfil.cfop_estadual if uf_e == uf_d else perfil.cfop_interestadual,
                         quantidade=Decimal(i.quantidade), valor_unitario=Decimal(i.preco), valor_total=bruto,
                         desconto=desc, frete=fr, icms_situacao=sit)
        liquido = bruto - desc
        if sit == "00":
            aliq = perfil.icms_aliquota if perfil.icms_aliquota is not None else aliquota_icms(c, uf_d)
            if aliq is None:
                erros.append(f"Falta a alíquota interna de ICMS de {uf_e} (na Configuração fiscal ou na regra).")
                continue
            item.icms_aliquota, item.icms_base = Decimal(aliq), liquido + fr
            item.icms_valor = _q(item.icms_base * item.icms_aliquota / CEM)
        elif sit == "101":
            item.credito_sn_aliquota = Decimal(perfil.credito_sn or 0)
            item.credito_sn_valor = _q(liquido * item.credito_sn_aliquota / CEM)
        if perfil.ipi_cst:
            item.ipi_cst, item.ipi_enquadramento = perfil.ipi_cst, perfil.ipi_enquadramento or "999"
            if perfil.ipi_cst in ("50", "99") and perfil.ipi_aliquota:
                item.ipi_base, item.ipi_aliquota = liquido + fr, Decimal(perfil.ipi_aliquota)
                item.ipi_valor = _q(item.ipi_base * item.ipi_aliquota / CEM)
        for imposto in ("pis", "cofins"):
            cst, aliq = getattr(perfil, f"{imposto}_cst"), Decimal(getattr(perfil, f"{imposto}_aliquota") or 0)
            setattr(item, f"{imposto}_cst", cst)
            if cst in ("01", "02"):
                setattr(item, f"{imposto}_base", liquido)
                setattr(item, f"{imposto}_aliquota", aliq)
                setattr(item, f"{imposto}_valor", _q(liquido * aliq / CEM))
        if perfil.info_adicional and perfil.info_adicional not in infos:
            infos.append(perfil.info_adicional)
        itens.append(item)
    if erros:
        return [], [], [], erros
    ipi = sum((i.ipi_valor for i in itens), Decimal(0))
    if ipi:
        avisos.append(f"O IPI soma R$ {ipi:.2f} ao total da nota (a venda foi fechada sem IPI).".replace(".", ","))
    credito = sum((i.credito_sn_valor for i in itens), Decimal(0))
    texto = [c.info] if c.info else []
    if c.crt in ("1", "2") and FRASE_SIMPLES not in (c.info or ""):
        texto.append(FRASE_SIMPLES)
    if credito:
        texto.append(f"PERMITE O APROVEITAMENTO DO CREDITO DE ICMS NO VALOR DE R$ {credito:.2f}, CORRESPONDENTE A "
                     f"ALIQUOTA DE {itens[0].credito_sn_aliquota:.2f}%, NOS TERMOS DO ART. 23 DA LC 123/2006."
                     .replace(".", ",", 1))
    texto += infos
    if (info_extra or "").strip():
        texto.append(info_extra.strip()[:1000])
    texto.append(f"Venda {v.numero}")
    return itens, texto, avisos, []


def _emitente(c):
    return prov.Emitente(cnpj=c.cnpj, ie=c.ie, razao_social=c.razao_social[:60], crt=c.crt,
                         nome_fantasia=(c.nome_fantasia or "")[:60],
                         endereco=prov.Endereco(c.logradouro, c.numero, c.bairro, c.municipio, c.cod_municipio, c.uf,
                                                c.cep, c.complemento or "", c.telefone or ""))


def montar(v, f, numero_nota=0, c=None):
    """Monta a nota da venda com o formulário de emissão. Devolve (DadosNota, avisos, erros)."""
    c = c or config()
    falta = [x for x in faltando(c) if x != "certificado digital A1"]
    erros = [f"Configure em Nota fiscal > Configuração: {', '.join(falta)}."] if falta else []
    if v.status != "confirmada":
        erros.append("Só venda confirmada pode ter nota fiscal.")
    dest, erros_dest = ler_destinatario(f)
    erros += erros_dest
    if erros:
        return None, [], erros
    uf_e, uf_d = c.uf, dest["uf"]
    consumidor_final = 1 if (f.get("consumidor_final") or dest["indicador_ie"] == "9") else 0
    if uf_e != uf_d and consumidor_final and dest["indicador_ie"] == "9" and c.crt == "3":
        erros.append("Venda a consumidor não contribuinte de outro estado precisa do DIFAL na nota (grupo ICMSUFDest), "
                     "que ainda não está pronto neste sistema. Emita esta pelo emissor da contabilidade.")
    mod_frete = int(f.get("mod_frete")) if f.get("mod_frete") in MOD_FRETE else 9
    try:
        volumes = max(int(f.get("volumes") or 0), 0)
    except ValueError:
        volumes = 0
    itens, texto, avisos, erros_itens = _itens_e_texto(v, c, uf_d, f.get("info"))
    erros += erros_itens
    if erros:
        return None, [], erros
    end_d = prov.Endereco(dest["logradouro"], dest["numero"], dest["bairro"], dest["municipio"], dest["cod_municipio"],
                          uf_d, dest["cep"], dest["complemento"], dest["telefone"])
    dados = prov.DadosNota(
        ambiente=c.ambiente, serie=c.serie, numero=numero_nota, emissao=prov.agora_brasilia(),
        natureza=(c.natureza or "Venda de mercadoria")[:60],
        emitente=_emitente(c),
        destinatario=prov.Destinatario(nome=dest["nome"], documento=dest["documento"],
                                       indicador_ie=int(dest["indicador_ie"]), ie=dest["ie"], email=dest["email"],
                                       endereco=end_d),
        itens=itens, pagamentos=[], id_destino=1 if uf_e == uf_d else 2, consumidor_final=consumidor_final,
        mod_frete=mod_frete, volumes=volumes, info_complementar=" ".join(texto)[:5000], resp_tecnico=_resp_tecnico(c))
    total = dados.total
    a_prazo = v.forma in ("prazo", "boleto")
    dados.pagamentos = [prov.Pagamento(tipo=TPAG.get(v.forma, "99"), valor=total, a_prazo=a_prazo,
                                       descricao="Combinado com o vendedor")]
    parcelas = [l for l in v.lancamentos if l.tipo == "receber"] if a_prazo else []
    if parcelas:
        valores = _ratear(total, [Decimal(l.valor) for l in parcelas])
        dados.duplicatas = [prov.Duplicata(numero=str(n).zfill(3), vencimento=l.vencimento, valor=x)
                            for n, (l, x) in enumerate(zip(parcelas, valores), 1)]
    return dados, avisos, []


def ler_documento(texto):
    """CPF/CNPJ do "CPF na nota" (vazio = consumidor não identificado). Devolve (documento, erro)."""
    doc = so_digitos(texto)
    if not doc:
        return "", None
    if (len(doc) == 11 and cpf_valido(doc)) or (len(doc) == 14 and cnpj_valido(doc)):
        return doc, None
    return "", "CPF/CNPJ da nota inválido."


def montar_nfce(v, documento="", numero_nota=0, c=None):
    """NFC-e (modelo 65) da venda do PDV: sempre dentro do estado, consumidor final, destinatário só com o
    CPF/CNPJ (ou sem). Devolve (DadosNota, avisos, erros)."""
    c = c or config()
    falta = [x for x in faltando_nfce(c) if x != "certificado digital A1"]
    erros = [f"Configure em Nota fiscal > Configuração: {', '.join(falta)}."] if falta else []
    if v.status != "confirmada":
        erros.append("Só venda confirmada pode ter nota fiscal.")
    doc, erro = ler_documento(documento)
    if erro:
        erros.append(erro)
    if erros:
        return None, [], erros
    itens, texto, avisos, erros = _itens_e_texto(v, c, c.uf)
    if erros:
        return None, [], erros
    dest = prov.Destinatario(nome="", documento=doc, indicador_ie=9, endereco=None) if doc else None
    a_prazo = v.forma in ("prazo", "boleto")
    dados = prov.DadosNota(
        ambiente=c.ambiente, serie=c.nfce_serie, numero=numero_nota, emissao=prov.agora_brasilia(),
        natureza=(c.natureza or "Venda de mercadoria")[:60], emitente=_emitente(c), destinatario=dest, itens=itens,
        pagamentos=[], id_destino=1, consumidor_final=1, mod_frete=9, info_complementar=" ".join(texto)[:5000],
        resp_tecnico=_resp_tecnico(c), modelo=65, csc_id=getattr(c, f"csc_id_{c.ambiente}"),
        csc=decifrar(getattr(c, f"csc_{c.ambiente}")))
    total = dados.total
    pago = total
    if v.forma == "dinheiro" and v.recebido is not None and Decimal(v.recebido) > total:
        pago = Decimal(v.recebido)  # o pagamento é o que o cliente entregou; a diferença é o troco
        dados.troco = _q(pago - total)
    dados.pagamentos = [prov.Pagamento(tipo=TPAG.get(v.forma, "99"), valor=_q(pago), a_prazo=a_prazo,
                                       descricao="Combinado com o vendedor")]
    return dados, avisos, []


# ---------- numeração ----------
def reservar_numero(c, ambiente, modelo=55):
    """Próximo número da série sem repetir, mesmo com dois cliques ao mesmo tempo (UPDATE só se ninguém mudou)."""
    prefixo = "nfce_proximo" if modelo == 65 else "proximo"
    coluna = getattr(ConfigFiscal, f"{prefixo}_{ambiente}")
    serie = c.nfce_serie if modelo == 65 else c.serie
    for _ in range(50):
        atual = db.session.execute(select(coluna).where(ConfigFiscal.id == c.id)).scalar()
        r = db.session.execute(update(ConfigFiscal).where(ConfigFiscal.id == c.id, coluna == atual)
                               .values({coluna: atual + 1}).execution_options(synchronize_session=False))
        if r.rowcount == 1 and not NotaFiscal.query.filter_by(modelo=modelo, ambiente=ambiente, serie=serie,
                                                              numero=atual).first():
            db.session.expire(c, ["proximo_1", "proximo_2", "nfce_proximo_1", "nfce_proximo_2"])
            return atual
    raise RuntimeError("Não foi possível reservar o número da nota. Tente de novo.")


# ---------- emissão e eventos ----------
def _provedor(c):
    return prov.provedor(c.certificado or b"", decifrar(c.certificado_senha))


def nota_aberta(v, modelo=55):
    """A nota da venda que ainda pode ser (re)enviada: rejeitada, sem resposta ou processando."""
    return next((n for n in reversed(v.notas) if n.modelo == modelo and n.status in ("rejeitada", "erro", "processando")),
                None)


def nota_valida(v, ambiente, modelo=None):
    """A nota autorizada da venda no ambiente (de qualquer modelo, ou só do `modelo`)."""
    return next((n for n in v.notas if n.status == "autorizada" and n.ambiente == ambiente
                 and (modelo is None or n.modelo == modelo)), None)


def _aplicar(nota, r):
    nota.status, nota.cstat, nota.motivo = r.status, r.cstat or "", (r.motivo or "")[:500]
    nota.chave = r.chave or nota.chave
    nota.protocolo = r.protocolo or nota.protocolo
    if r.xml:
        nota.xml = r.xml
    if r.status == "autorizada":
        nota.autorizada_em = agora_utc()


def danfe_pdf(xml, modelo=55):
    """DANFE (A4) ou DANFCE (bobina de 80 mm) em PDF a partir do XML autorizado (BrazilFiscalReport)."""
    if modelo == 65:
        from brazilfiscalreport.danfce import Danfce
        return bytes(Danfce(xml=xml).output())
    from brazilfiscalreport.danfe import Danfe
    return bytes(Danfe(xml=xml).output())


def _nfe_do_xml(xml):
    """O elemento NFe (assinado) dentro do XML guardado."""
    if not xml:
        return ""
    from lxml import etree
    raiz = etree.fromstring(xml.encode(), etree.XMLParser(resolve_entities=False, no_network=True))
    nfe = raiz if raiz.tag.endswith("}NFe") else raiz.find(f".//{{{prov.NS}}}NFe")
    return etree.tostring(nfe, encoding="unicode") if nfe is not None else ""


def _enviar(v, c, dados, avisos, autor):
    """Reserva o número (ou reaproveita o da nota rejeitada), envia e grava. Devolve (ok, mensagem, avisos)."""
    modelo, nome = dados.modelo, ("NFC-e" if dados.modelo == 65 else "NF-e")
    with _provedor(c) as p:
        ok, msg = p.configurado()
        if not ok:
            return False, msg, []
        nota = nota_aberta(v, modelo)
        if nota and nota.status in ("erro", "processando") and nota.chave:  # pode ter chegado: confere antes
            try:
                r = p.consultar(c.uf, nota.ambiente, nota.chave, _nfe_do_xml(nota.xml), modelo=modelo)
            except prov.ErroProvedor as e:
                return False, str(e), []
            except Exception as e:
                return False, f"Sem resposta da SEFAZ ({e.__class__.__name__}). Tente de novo.", []
            if r.status == "autorizada" and r.xml:
                _aplicar(nota, r)
                db.session.commit()
                return True, f"A {nome} {nota.numero} já estava autorizada na SEFAZ (protocolo {nota.protocolo}).", avisos
        if nota and (nota.ambiente != dados.ambiente or nota.serie != dados.serie):
            nota.status = "erro"  # mudou o ambiente ou a série: a numeração é outra
            nota = None
        if not nota:
            nota = NotaFiscal(venda=v, modelo=modelo, ambiente=dados.ambiente, serie=dados.serie,
                              numero=reservar_numero(c, dados.ambiente, modelo))
            db.session.add(nota)
        destino = dados.destinatario
        nota.status, nota.valor = "processando", _q(dados.total)
        nota.destinatario = ((destino.nome or destino.documento) if destino else "Consumidor")[:160]
        nota.provedor, nota.autor = p.nome, autor[:120]
        dados.numero = nota.numero
        db.session.commit()  # o número fica reservado mesmo se a SEFAZ demorar
        try:
            r = p.emitir(dados)
        except prov.ErroProvedor as e:
            r = prov.Resposta(ok=False, status="erro", motivo=str(e))
        except Exception as e:
            current_app.logger.exception("Emissão da %s %s", nome, nota.numero)
            r = prov.Resposta(ok=False, status="erro", motivo=f"Falha ao montar ou enviar a nota: {e}")
    _aplicar(nota, r)
    db.session.commit()
    if r.status == "autorizada":
        return True, f"{nome} {nota.numero} autorizada (protocolo {nota.protocolo}).", avisos
    if r.status == "denegada":
        return False, f"{nome} {nota.numero} DENEGADA pela SEFAZ ({r.cstat}: {r.motivo}). O número fica usado.", avisos
    if r.status == "erro":
        return False, f"{nome} {nota.numero}: {r.motivo}", avisos
    return False, (f"{nome} {nota.numero} rejeitada ({r.cstat}: {r.motivo}). Corrija e envie de novo "
                   "(o número é o mesmo)."), avisos


def emitir(v, f, autor=""):
    """Emite (ou reenvia) a NF-e da venda. Devolve (ok, mensagem, avisos)."""
    from erp.services import treino
    if treino.em_treino():
        return False, treino.SEM_NOTA, []
    c = config()
    if _ja_tem_nota(v, c.ambiente):
        return False, "Esta venda já tem nota fiscal.", []
    dados, avisos, erros = montar(v, f, c=c)
    if erros:
        return False, " ".join(erros), []
    return _enviar(v, c, dados, avisos, autor)


def _ja_tem_nota(v, ambiente):
    """Nota autorizada ou NFC-e em contingência esperando transmissão."""
    return nota_valida(v, ambiente) or next((n for n in v.notas if n.status == "contingencia"), None)


def emitir_nfce(v, documento="", autor=""):
    """Emite (ou reenvia) a NFC-e da venda do PDV. Sem resposta da SEFAZ (ou com a contingência ligada), emite
    offline (tpEmis 9) para transmitir depois. Devolve (ok, mensagem, avisos)."""
    from erp.services import treino
    if treino.em_treino():
        return False, treino.SEM_NOTA, []
    c = config()
    if _ja_tem_nota(v, c.ambiente):
        return False, "Esta venda já tem nota fiscal.", []
    dados, avisos, erros = montar_nfce(v, documento, c=c)
    if erros:
        return False, " ".join(erros), []
    if c.nfce_offline:
        return emitir_contingencia(v, c, dados, avisos, c.nfce_offline_motivo or MOTIVO_CONTINGENCIA, autor)
    ok, msg, avisos = _enviar(v, c, dados, avisos, autor)
    if ok:
        return ok, msg, avisos
    falhou = nota_aberta(v, 65)
    if c.nfce_contingencia_auto and falhou and falhou.status == "erro" and falhou.chave and falhou.xml:
        # pode ter chegado na SEFAZ: sai outra nota (outro número) em contingência; depois a primeira é cancelada
        # por substituição (se foi autorizada) ou tem o número inutilizado (se não chegou)
        dados, avisos, erros = montar_nfce(v, documento, c=c)
        if erros:
            return False, " ".join(erros), []
        return emitir_contingencia(v, c, dados, avisos, MOTIVO_SEM_RESPOSTA, autor, substitui=falhou)
    return ok, msg, avisos


def emitir_contingencia(v, c, dados, avisos, motivo, autor="", substitui=None):
    """NFC-e em contingência offline: assinada aqui, sem falar com a SEFAZ, com o QR Code offline. O cupom sai na
    hora e a nota é transmitida depois (prazo de 24 horas). Devolve (ok, mensagem, avisos)."""
    from lxml import etree
    motivo = " ".join((motivo or MOTIVO_CONTINGENCIA).split())[:256]
    if len(motivo) < 15:
        motivo = MOTIVO_CONTINGENCIA
    with _provedor(c) as p:
        ok, msg = p.configurado()
        if not ok:
            return False, msg, []
        nota = NotaFiscal(venda=v, modelo=65, contingencia=True, justificativa=motivo, ambiente=dados.ambiente,
                          serie=dados.serie, numero=reservar_numero(c, dados.ambiente, 65), status="processando")
        db.session.add(nota)
        db.session.flush()
        dados.numero, dados.contingencia = nota.numero, motivo
        try:
            xml = p.gerar_xml(dados)
        except Exception as e:
            current_app.logger.exception("NFC-e em contingência %s", nota.numero)
            nota.status, nota.motivo = "erro", f"Não foi possível montar a nota em contingência: {e}"[:500]
            db.session.commit()
            return False, f"NFC-e {nota.numero}: {nota.motivo}", []
    destino = dados.destinatario
    nota.xml = etree.tostring(xml, encoding="unicode")
    nota.chave = xml.find(".//n:infNFe", {"n": prov.NS}).attrib["Id"][3:]
    nota.status, nota.valor, nota.provedor, nota.autor = "contingencia", _q(dados.total), p.nome, autor[:120]
    nota.destinatario = ((destino.nome or destino.documento) if destino else "Consumidor")[:160]
    nota.motivo = "Emitida em contingência: transmita em até 24 horas."
    if substitui:
        substitui.substituida_por_id = nota.id
    db.session.commit()
    return True, (f"NFC-e {nota.numero} emitida EM CONTINGÊNCIA (sem comunicação com a SEFAZ). O cupom já vale; "
                  "a nota será transmitida quando a SEFAZ responder (prazo de 24 horas)."), avisos


def pendentes():
    """NFC-e em contingência esperando transmissão e notas sem resposta que foram substituídas."""
    return (NotaFiscal.query.filter_by(status="contingencia").order_by(NotaFiscal.id).all(),
            NotaFiscal.query.filter(NotaFiscal.substituida_por_id.isnot(None),
                                    NotaFiscal.status.in_(("erro", "processando", "autorizada"))).all())


def atrasadas():
    """Contingências com mais de 20 horas sem transmitir (o prazo é de 24 horas)."""
    limite = agora_utc() - timedelta(hours=20)
    return [n for n in pendentes()[0] if n.criado_em < limite]


def transmitir_pendentes(limite=50, autor="sistema"):
    """Transmite as NFC-e em contingência (as mais antigas primeiro) e resolve as notas que elas substituíram.
    Para no primeiro sinal de que a SEFAZ continua fora. Devolve (resumo, mensagem)."""
    em_contingencia, substituidas = pendentes()
    resumo = {"autorizadas": 0, "rejeitadas": 0, "sem_resposta": 0, "canceladas": 0, "inutilizadas": 0}
    if not em_contingencia and not substituidas:
        return resumo, "Nenhuma NFC-e em contingência para transmitir."
    c = config()
    with _provedor(c) as p:
        ok, msg = p.configurado()
        if not ok:
            return resumo, msg
        for n in em_contingencia[:limite]:
            try:
                r = p.transmitir(c.uf, n.ambiente, _nfe_do_xml(n.xml), 65)
                if r.cstat in ("204", "539"):  # duplicidade: já tinha chegado; busca o protocolo
                    r = p.consultar(c.uf, n.ambiente, n.chave, _nfe_do_xml(n.xml), modelo=65)
            except Exception as e:
                r = prov.Resposta(ok=False, status="erro", motivo=f"Sem resposta ({e.__class__.__name__}).")
            if r.status == "erro":
                resumo["sem_resposta"] += 1
                n.motivo = (r.motivo or "Sem resposta da SEFAZ.")[:500]
                db.session.commit()
                break  # a SEFAZ continua fora: tenta de novo mais tarde
            if r.status == "autorizada":
                _aplicar(n, r)
                resumo["autorizadas"] += 1
            else:
                n.status, n.cstat, n.motivo = "rejeitada", r.cstat or "", (r.motivo or "")[:500]
                resumo["rejeitadas"] += 1
            db.session.commit()
        if not resumo["sem_resposta"]:
            for o in substituidas:
                _resolver_substituida(p, c, o, resumo, autor)
    partes = [f"{v} {k.replace('_', ' ')}" for k, v in resumo.items() if v]
    return resumo, ("Transmissão: " + ", ".join(partes) + "." if partes else "Nada mudou.")


def _resolver_substituida(p, c, o, resumo, autor):
    """A nota que ficou sem resposta e foi trocada pela contingência: se a SEFAZ a autorizou, cancela por
    substituição; se ela nem chegou, inutiliza o número (para não ficar buraco na numeração)."""
    sub = o.substituta
    if not sub or sub.status != "autorizada":
        return  # o evento de substituição aponta para a nota de contingência já autorizada
    justificativa = f"Substituida pela NFC-e {sub.numero} emitida em contingencia por falta de resposta da SEFAZ"
    try:
        if o.status != "autorizada":
            r = p.consultar(c.uf, o.ambiente, o.chave, _nfe_do_xml(o.xml), modelo=65)
            if r.status == "autorizada" and r.xml:
                _aplicar(o, r)
            elif r.status == "cancelada":
                o.status, o.cancelada_em = "cancelada", agora_utc()
                db.session.commit()
                return
            elif r.cstat == "217":  # a SEFAZ não tem a nota: o número fica inutilizado
                r = p.inutilizar(c.uf, o.ambiente, c.cnpj, o.serie, o.numero, o.numero,
                                 f"Numero nao usado: venda emitida na NFC-e {sub.numero} em contingencia", modelo=65)
                _evento(None, "inutilizacao", f"NFC-e série {o.serie}, número {o.numero}: substituída pela "
                                              f"{sub.numero} (contingência)", r, autor, modelo=65)
                if r.ok:
                    o.status = "inutilizada"
                    resumo["inutilizadas"] += 1
                db.session.commit()
                return
            else:
                return  # sem resposta clara: tenta de novo na próxima transmissão
        r = p.cancelar_substituicao(c.uf, o.ambiente, c.cnpj, o.chave, o.protocolo, justificativa, sub.chave)
        if not r.ok:  # alguns estados ainda aceitam o cancelamento comum dentro do prazo
            r = p.cancelar(c.uf, o.ambiente, c.cnpj, o.chave, o.protocolo, justificativa, modelo=65)
        _evento(o, "cancelamento", justificativa, r, autor)
        if r.ok:
            o.status, o.cancelada_em = "cancelada", agora_utc()
            resumo["canceladas"] += 1
        db.session.commit()
    except Exception as e:  # rede: fica para a próxima
        db.session.rollback()
        current_app.logger.warning("Resolver a NFC-e %s substituída: %s", o.numero, e)


def ligar_contingencia(c, motivo):
    motivo = " ".join((motivo or "").split())
    if not 15 <= len(motivo) <= 256:
        return "Escreva o motivo da contingência com 15 a 256 caracteres (ex.: SEFAZ fora do ar)."
    c.nfce_offline, c.nfce_offline_desde, c.nfce_offline_motivo = True, agora_utc(), motivo
    return None


def desligar_contingencia(c):
    c.nfce_offline, c.nfce_offline_desde = False, None


def _chamar(acao):
    """Executa `acao(provedor, config)` tratando falta de configuração e falhas de rede. Devolve (Resposta|None, erro)."""
    c = config()
    with _provedor(c) as p:
        ok, msg = p.configurado()
        if not ok:
            return None, msg
        try:
            return acao(p, c), None
        except prov.ErroProvedor as e:
            return None, str(e)
        except Exception as e:
            return None, f"Sem resposta da SEFAZ ({e.__class__.__name__}). Tente de novo."


def consultar(nota):
    if not nota.chave:
        return False, "Esta nota ainda não tem chave de acesso (não chegou a ser montada)."
    r, erro = _chamar(lambda p, c: p.consultar(c.uf, nota.ambiente, nota.chave, _nfe_do_xml(nota.xml),
                                               modelo=nota.modelo))
    if erro:
        return False, erro
    if r.status == "autorizada" and nota.status != "autorizada" and r.xml:
        _aplicar(nota, r)
        db.session.commit()
        return True, f"A SEFAZ confirma: {nota.nome} {nota.numero} autorizada."
    if r.status == "cancelada" and nota.status != "cancelada":
        nota.status, nota.cancelada_em = "cancelada", agora_utc()
        db.session.commit()
    return r.ok, f"SEFAZ: {r.cstat} · {r.motivo}"


def _evento(nota, tipo, texto, r, autor, sequencia=1, modelo=55):
    ev = NotaEvento(nota=nota, tipo=tipo, texto=texto[:1000], ok=r.ok, cstat=r.cstat, motivo=(r.motivo or "")[:500],
                    protocolo=r.protocolo, xml=r.xml, autor=autor[:120], sequencia=sequencia,
                    modelo=nota.modelo if nota else modelo)
    db.session.add(ev)
    return ev


def cancelar(nota, justificativa, autor=""):
    justificativa = " ".join((justificativa or "").split())
    if nota.status != "autorizada":
        return False, "Só nota autorizada pode ser cancelada."
    if not 15 <= len(justificativa) <= 255:
        return False, "Escreva o motivo do cancelamento com 15 a 255 caracteres."
    r, erro = _chamar(lambda p, c: p.cancelar(c.uf, nota.ambiente, c.cnpj, nota.chave, nota.protocolo, justificativa,
                                              modelo=nota.modelo))
    if erro:
        return False, erro
    _evento(nota, "cancelamento", justificativa, r, autor)
    if r.ok:
        nota.status, nota.cancelada_em = "cancelada", agora_utc()
    db.session.commit()
    if not r.ok:
        prazo = " A NFC-e só pode ser cancelada logo depois da emissão (o prazo varia por estado)." \
            if nota.modelo == 65 else ""
        return False, f"Cancelamento recusado ({r.cstat}: {r.motivo}).{prazo}"
    return True, (f"{nota.nome} {nota.numero} cancelada (protocolo {r.protocolo}). A venda continua confirmada: "
                  "cancele-a também se a mercadoria voltou.")


def carta_correcao(nota, texto, autor=""):
    texto = " ".join((texto or "").split())
    if nota.modelo == 65:
        return False, "A NFC-e não aceita carta de correção: cancele e emita outra."
    if nota.status != "autorizada":
        return False, "A carta de correção é só para nota autorizada."
    if not 15 <= len(texto) <= 1000:
        return False, "Escreva a correção com 15 a 1.000 caracteres."
    sequencia = sum(1 for ev in nota.eventos if ev.tipo == "correcao" and ev.ok) + 1
    if sequencia > 20:
        return False, "A SEFAZ aceita até 20 cartas de correção por nota."
    r, erro = _chamar(lambda p, c: p.carta_correcao(c.uf, nota.ambiente, c.cnpj, nota.chave, texto, sequencia))
    if erro:
        return False, erro
    _evento(nota, "correcao", texto, r, autor, sequencia)
    db.session.commit()
    return r.ok, (f"Carta de correção {sequencia} registrada." if r.ok else f"Carta recusada ({r.cstat}: {r.motivo}).")


def inutilizar(inicio, fim, justificativa, autor="", modelo=55):
    justificativa = " ".join((justificativa or "").split())
    c = config()
    modelo = 65 if modelo == 65 else 55
    amb, serie = c.ambiente, (c.nfce_serie if modelo == 65 else c.serie)
    nome = "NFC-e" if modelo == 65 else "NF-e"
    if not (1 <= inicio <= fim <= 999_999_999 and fim - inicio < 10_000):
        return False, "Informe a faixa de números (do menor para o maior)."
    if not 15 <= len(justificativa) <= 255:
        return False, "Escreva o motivo com 15 a 255 caracteres."
    mesma_serie = (NotaFiscal.modelo == modelo, NotaFiscal.ambiente == amb, NotaFiscal.serie == serie,
                   NotaFiscal.numero.between(inicio, fim))
    if NotaFiscal.query.filter(*mesma_serie, NotaFiscal.status.in_(("autorizada", "cancelada", "denegada"))).count():
        return False, ("Há notas autorizadas, canceladas ou denegadas nessa faixa: só número que nunca virou nota "
                       "pode ser inutilizado.")
    r, erro = _chamar(lambda p, c: p.inutilizar(c.uf, amb, c.cnpj, serie, inicio, fim, justificativa, modelo=modelo))
    if erro:
        return False, erro
    _evento(None, "inutilizacao", f"{nome} série {serie}, números {inicio} a {fim}"
                                  f"{' (homologação)' if amb == 2 else ''}: {justificativa}", r, autor, modelo=modelo)
    if r.ok:
        for n in NotaFiscal.query.filter(*mesma_serie).all():
            n.status = "inutilizada"
        campo = f"{'nfce_proximo' if modelo == 65 else 'proximo'}_{amb}"
        if getattr(c, campo) <= fim:
            setattr(c, campo, fim + 1)
    db.session.commit()
    return r.ok, (f"Números {inicio} a {fim} da {nome} inutilizados (protocolo {r.protocolo})." if r.ok
                  else f"Inutilização recusada ({r.cstat}: {r.motivo}).")


def status_sefaz(modelo=55):
    c = config()
    if not c.uf:
        return False, "Preencha o estado da empresa primeiro."
    r, erro = _chamar(lambda p, c: p.status_servico(c.uf, c.ambiente, modelo=modelo))
    if erro:
        return False, erro
    return r.ok, (f"SEFAZ {c.uf} {'NFC-e' if modelo == 65 else 'NF-e'} "
                  f"({AMBIENTES[c.ambiente].split(' (')[0].lower()}): {r.cstat} · {r.motivo}")


# ---------- arquivos para o contador ----------
def xmls_do_periodo(de, ate):
    """ZIP com os XMLs de produção (notas autorizadas/canceladas, eventos e inutilizações) do período."""
    inicio = datetime.combine(de, datetime.min.time()) + timedelta(hours=3)
    fim = datetime.combine(ate + timedelta(days=1), datetime.min.time()) + timedelta(hours=3)
    notas = NotaFiscal.query.filter(NotaFiscal.ambiente == 1, NotaFiscal.status.in_(("autorizada", "cancelada")),
                                    NotaFiscal.autorizada_em >= inicio, NotaFiscal.autorizada_em < fim).all()
    eventos = NotaEvento.query.filter(NotaEvento.ok.is_(True), NotaEvento.quando >= inicio,
                                      NotaEvento.quando < fim).all()
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as z:
        for n in notas:
            z.writestr(f"{n.chave}-{'nfce' if n.modelo == 65 else 'nfe'}.xml", n.xml or "")
        for ev in eventos:
            if (ev.nota and ev.nota.ambiente != 1) or (not ev.nota and "(homologação)" in ev.texto):
                continue
            nome = f"{ev.nota.chave}-{ev.tipo}-{ev.sequencia}.xml" if ev.nota else f"inutilizacao-{ev.id}.xml"
            z.writestr(nome, ev.xml or "")
    return saida.getvalue(), len(notas)
