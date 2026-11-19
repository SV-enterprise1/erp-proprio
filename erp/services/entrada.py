"""Notas de fornecedores (NF-e de entrada): leitura do XML, conferência dos itens (qual produto é, conversão da
unidade do fornecedor para a nossa), entrada no estoque ligada à OS e contas a pagar pelas duplicatas da nota.
As notas chegam por upload (XML ou ZIP) ou direto da SEFAZ (distribuição DF-e, com o certificado A1)."""
import io
import zipfile
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from flask import current_app
from lxml import etree

from erp.models import (Compra, CompraItem, Fornecedor, NotaEntrada, OrdemServico, Produto, agora_utc, db)
from erp.services import almox, compras, correspondencia
from erp.util import CEM, CENTAVO, MILESIMO, ZERO, numero, so_digitos

NS = {"n": "http://www.portalfiscal.inf.br/nfe"}
STATUS = {"resumo": "Só o resumo (falta baixar o XML)", "pendente": "A conferir", "lancada": "Lançada",
          "ignorada": "Ignorada", "cancelada": "Cancelada pelo fornecedor"}
LIMITE_ARQUIVO = 3 * 1024 * 1024


class ErroEntrada(Exception):
    pass


def _t(no, caminho):
    if no is None:
        return ""
    x = no.find(caminho, NS)
    return (x.text or "").strip() if x is not None and x.text else ""


def _d(no, caminho):
    v = _t(no, caminho)
    try:
        return Decimal(v) if v else ZERO
    except ArithmeticError:
        return ZERO


def _data(texto):
    try:
        return date.fromisoformat((texto or "")[:10])
    except ValueError:
        return None


def _parse(xml):
    if isinstance(xml, str):
        xml = xml.encode("utf-8")
    try:
        # sem rede e sem entidades externas: o arquivo vem de fora
        return etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False))
    except etree.XMLSyntaxError:
        raise ErroEntrada("Arquivo não é um XML válido.")


def ler_xml(xml):
    """Dados da NF-e (nfeProc ou NFe). Levanta ErroEntrada."""
    raiz = _parse(xml)
    inf = raiz.find(".//n:infNFe", NS)
    if inf is None:
        raise ErroEntrada("O XML não é de uma NF-e (modelo 55).")
    chave = so_digitos(inf.get("Id", ""), 44)
    ide, emit, dest = inf.find("n:ide", NS), inf.find("n:emit", NS), inf.find("n:dest", NS)
    if _t(ide, "n:mod") not in ("55", ""):
        raise ErroEntrada("Só NF-e modelo 55 (cupom NFC-e não dá entrada de compra).")
    tot = inf.find("n:total/n:ICMSTot", NS)
    itens = []
    for det in inf.findall("n:det", NS):
        prod, imp = det.find("n:prod", NS), det.find("n:imposto", NS)
        ipi = _d(imp, "n:IPI/n:IPITrib/n:vIPI")
        st = sum((_d(x, "n:vICMSST") for x in (imp.find("n:ICMS", NS) if imp is not None else [])), ZERO) \
            if imp is not None and imp.find("n:ICMS", NS) is not None else ZERO
        ean = _t(prod, "n:cEAN")
        itens.append({"n": int(det.get("nItem", len(itens) + 1)), "codigo": _t(prod, "n:cProd"),
                      "ean": ean if ean.isdigit() else "", "descricao": _t(prod, "n:xProd"),
                      "ncm": _t(prod, "n:NCM"), "cfop": _t(prod, "n:CFOP"),
                      "unidade": _t(prod, "n:uCom").upper()[:6], "quantidade": _d(prod, "n:qCom"),
                      "valor_unitario": _d(prod, "n:vUnCom"), "valor": _d(prod, "n:vProd"),
                      "desconto": _d(prod, "n:vDesc"), "frete": _d(prod, "n:vFrete"), "seguro": _d(prod, "n:vSeg"),
                      "outros": _d(prod, "n:vOutro"), "ipi": ipi, "st": st})
    dups = [{"numero": _t(d, "n:nDup"), "vencimento": _data(_t(d, "n:dVenc")), "valor": _d(d, "n:vDup")}
            for d in inf.findall("n:cobr/n:dup", NS)]
    prot = raiz.find(".//n:protNFe/n:infProt", NS)
    return {"chave": chave, "numero": int(_t(ide, "n:nNF") or 0), "serie": int(_t(ide, "n:serie") or 0),
            "emissao": _data(_t(ide, "n:dhEmi") or _t(ide, "n:dEmi")), "natureza": _t(ide, "n:natOp"),
            "tipo": _t(ide, "n:tpNF"),  # 0 entrada (devolução), 1 saída
            "emitente": {"cnpj": _t(emit, "n:CNPJ") or _t(emit, "n:CPF"), "nome": _t(emit, "n:xNome"),
                         "fantasia": _t(emit, "n:xFant"), "uf": _t(emit, "n:enderEmit/n:UF"),
                         "fone": _t(emit, "n:enderEmit/n:fone")},
            "destinatario": _t(dest, "n:CNPJ") or _t(dest, "n:CPF"),
            "itens": itens, "duplicatas": dups,
            "total": {"produtos": _d(tot, "n:vProd"), "frete": _d(tot, "n:vFrete"), "seguro": _d(tot, "n:vSeg"),
                      "desconto": _d(tot, "n:vDesc"), "ipi": _d(tot, "n:vIPI"), "st": _d(tot, "n:vST"),
                      "outros": _d(tot, "n:vOutro"), "nota": _d(tot, "n:vNF")},
            "autorizada": _t(prot, "n:cStat") in ("100", "150") if prot is not None else None,
            "protocolo": _t(prot, "n:nProt") if prot is not None else ""}


def fornecedor_da_nota(dados):
    e = dados["emitente"]
    f = Fornecedor.query.filter_by(documento=e["cnpj"]).first() if e["cnpj"] else None
    if not f:
        f = Fornecedor(nome=(e["fantasia"] or e["nome"] or "Fornecedor")[:160], documento=e["cnpj"][:14],
                       uf=e["uf"][:2], telefone=e["fone"][:30], frete_pct=ZERO,
                       observacoes=f"Cadastrado pela nota {dados['numero']} ({e['nome']})")
        db.session.add(f)
        db.session.flush()
    return f


def registrar(xml, origem="upload", nsu="", autor=""):
    """Guarda a nota para conferência. Devolve (nota, novo?). Levanta ErroEntrada."""
    texto = xml.decode("utf-8", "replace") if isinstance(xml, bytes) else xml
    dados = ler_xml(texto)
    if len(dados["chave"]) != 44:
        raise ErroEntrada("Chave de acesso não encontrada no XML.")
    n = NotaEntrada.query.filter_by(chave=dados["chave"]).first()
    if n and n.status != "resumo":
        return n, False
    f = fornecedor_da_nota(dados)
    if not n:
        n = NotaEntrada(chave=dados["chave"], origem=origem, autor=(autor or "")[:120])
        db.session.add(n)
    n.numero, n.serie, n.emissao = dados["numero"], dados["serie"], dados["emissao"]
    n.emitente_cnpj, n.emitente_nome = dados["emitente"]["cnpj"][:14], dados["emitente"]["nome"][:160]
    n.valor, n.xml, n.fornecedor_id, n.status = dados["total"]["nota"], texto, f.id, "pendente"
    if nsu:
        n.nsu = nsu
    db.session.flush()
    return n, True


def importar_arquivo(nome, conteudo, autor=""):
    """XML solto ou ZIP com vários. Devolve (novas, repetidas, erros[])."""
    novas = repetidas = 0
    erros = []
    arquivos = []
    if (nome or "").lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
                for info in z.infolist()[:500]:
                    if info.filename.lower().endswith(".xml") and info.file_size <= LIMITE_ARQUIVO:
                        arquivos.append((info.filename, z.read(info)))
        except zipfile.BadZipFile:
            return 0, 0, ["ZIP inválido."]
    else:
        arquivos.append((nome, conteudo))
    for nome_arq, dados in arquivos:
        try:
            with db.session.begin_nested():
                _, novo = registrar(dados, "upload", autor=autor)
            novas += novo
            repetidas += not novo
        except ErroEntrada as e:
            erros.append(f"{nome_arq}: {e}")
    return novas, repetidas, erros


# ---------- conferência ----------
def _cnpj_da_empresa():
    from erp.models import ConfigFiscal, Empresa
    from erp.tenant import empresa_atual_id
    c = ConfigFiscal.query.first()
    emp = db.session.get(Empresa, empresa_atual_id())
    return {x for x in ((c.cnpj if c else ""), (emp.documento if emp else "")) if x}


def conferencia(nota, usar_ia=False):
    """Itens da nota com o produto sugerido, os candidatos e o fator de conversão. Devolve (dados, linhas, avisos)."""
    dados = ler_xml(nota.xml)
    avisos = []
    if dados["destinatario"] and dados["destinatario"] not in _cnpj_da_empresa():
        avisos.append(f"Esta nota foi emitida para o CNPJ {dados['destinatario']}, que não é o desta empresa.")
    if dados["autorizada"] is False:
        avisos.append("O XML não mostra a nota como autorizada pela SEFAZ.")
    elif dados["autorizada"] is None:
        avisos.append("XML sem o protocolo de autorização (confira a chave no portal da SEFAZ).")
    if dados["tipo"] == "0":
        avisos.append("Nota de entrada emitida pelo fornecedor (devolução?): confira antes de lançar.")
    produtos = Produto.query.filter(Produto.ativo.is_(True)).all()
    linhas = []
    for it in dados["itens"]:
        cands = correspondencia.candidatos(it["descricao"], nota.fornecedor_id, it["codigo"], it["ean"],
                                           produtos=produtos)
        auto = correspondencia.automatico(cands)
        linhas.append({"it": it, "candidatos": cands, "produto": auto, "origem": cands[0][2] if auto else "",
                       "ia": None})
    duvidas = [l for l in linhas if not l["produto"]]
    if usar_ia and duvidas:
        try:
            sug = correspondencia.sugerir_com_ia(
                [{"indice": l["it"]["n"], "descricao": l["it"]["descricao"], "unidade": l["it"]["unidade"],
                  "codigo": l["it"]["codigo"]} for l in duvidas], produtos)
        except correspondencia.ErroIA as e:
            avisos.append(str(e))
            sug = {}
        for l in duvidas:
            if l["it"]["n"] in sug:
                p, conf, motivo = sug[l["it"]["n"]]
                l["ia"] = {"confianca": conf, "motivo": motivo}
                l["produto"], l["origem"] = p, f"IA ({conf})"
                if p not in [c[0] for c in l["candidatos"]]:
                    l["candidatos"].insert(0, (p, 0, "IA"))
    for l in linhas:
        p = l["produto"] or (l["candidatos"][0][0] if l["candidatos"] else None)  # em dúvida: o mais provável
        l["fator"], l["fator_motivo"] = (None, "")
        if p:
            a = next((a for a in p.apelidos if a.fornecedor_id == nota.fornecedor_id and
                      (a.codigo == l["it"]["codigo"] or a.texto == correspondencia.normalizar(l["it"]["descricao"]))),
                     None)
            if a:
                l["fator"], l["fator_motivo"] = Decimal(a.fator), "usado da última nota"
            else:
                l["fator"], l["fator_motivo"] = almox.fator_sugerido(p, l["it"]["unidade"], l["it"]["descricao"])
    return dados, linhas, avisos


def custo_do_item(it):
    """Valor que o item custa de fato: produtos − desconto + frete + seguro + outros + IPI + ST."""
    return (it["valor"] - it["desconto"] + it["frete"] + it["seguro"] + it["outros"] + it["ipi"] + it["st"])


def lancar(nota, f, autor=""):
    """Dá entrada da nota: produto e fator de cada item (do formulário), OS obrigatória, pedido de compra opcional.
    Devolve a compra recebida. Levanta ErroEntrada."""
    if nota.status not in ("pendente",):
        raise ErroEntrada("Esta nota já foi lançada ou ignorada.")
    dados = ler_xml(nota.xml)
    pedido = None
    if f.get("compra_id", type=int):
        pedido = Compra.query.filter_by(id=f.get("compra_id", type=int)).first()
        if not pedido or pedido.status not in compras.ABERTAS or pedido.fornecedor_id != nota.fornecedor_id:
            raise ErroEntrada("O pedido escolhido não está em aberto para este fornecedor.")
    o = OrdemServico.query.filter_by(id=f.get("os_id", type=int) or 0).first() or (pedido.os if pedido else None)
    try:
        almox.exigir_aberta(o)
    except almox.ErroAlmox as e:
        raise ErroEntrada(f"{e} Todo material comprado entra ligado a uma OS (para estoque, use uma OS interna).")
    lembrar = bool(f.get("lembrar"))
    por_produto = {}
    for it in dados["itens"]:
        n = it["n"]
        escolha = str(f.get(f"produto_{n}") or "").strip()
        if escolha == "novo":
            p = _produto_novo(it, f, n)
        elif escolha.isdigit():
            p = Produto.query.filter_by(id=int(escolha)).first()
        else:
            p = None
        if not p:
            raise ErroEntrada(f"Item {n} ({it['descricao']}): escolha o produto ou marque para criar um novo.")
        try:

            fator = numero(f.get(f"fator_{n}"), Decimal("0.000001"))
        except ValueError:
            raise ErroEntrada(f"Item {n}: informe quanto 1 {it['unidade'] or 'unidade'} da nota vale em "
                              f"{p.unidade} (ex.: 1 barra = 6 m).")
        if not 0 < fator < 1_000_000:
            raise ErroEntrada(f"Item {n}: fator de conversão inválido.")
        qtd = (it["quantidade"] * fator).quantize(MILESIMO, ROUND_HALF_UP)
        if qtd <= 0:
            raise ErroEntrada(f"Item {n}: quantidade zerada.")
        base = it["valor"] - it["desconto"]
        x = por_produto.setdefault(p.id, {"p": p, "qtd": ZERO, "base": ZERO, "ipi": ZERO, "st": ZERO})
        x["qtd"] += qtd
        x["base"] += base
        x["ipi"] += it["ipi"]
        x["st"] += it["st"]
        if lembrar:
            correspondencia.aprender(p, nota.fornecedor_id, it["codigo"], it["descricao"], it["unidade"], fator)
    t = dados["total"]
    frete = t["frete"] + t["seguro"] + t["outros"]
    fornecedor = db.session.get(Fornecedor, nota.fornecedor_id)
    c = pedido or compras.nova(fornecedor, autor=autor, os=o)
    if c.os_id is None:
        c.os_id = o.id
    receb = {"frete": str(frete), "nota": str(nota.numero), "atualizar_precos": "1"}
    usados = set()
    for x in por_produto.values():
        item = next((i for i in c.itens if i.produto_id == x["p"].id), None)
        if item is None:
            item = CompraItem(produto=x["p"], quantidade=x["qtd"], preco=ZERO)
            c.itens.append(item)
        item.preco = (x["base"] / x["qtd"]).quantize(Decimal("0.0001"), ROUND_HALF_UP)
        item.ipi_pct = (x["ipi"] * CEM / x["base"]).quantize(CENTAVO) if x["base"] else ZERO
        item.st_pct = (x["st"] * CEM / x["base"]).quantize(CENTAVO) if x["base"] else ZERO
        usados.add(item.produto_id)
    db.session.flush()
    for i in c.itens:
        receb[f"recebido_{i.id}"] = str(next((x["qtd"] for x in por_produto.values() if x["p"].id == i.produto_id),
                                             ZERO))
        receb[f"preco_{i.id}"] = str(i.preco)
    dups = [(d["numero"] or f"{k}/{len(dados['duplicatas'])}", d["vencimento"] or nota.emissao, d["valor"])
            for k, d in enumerate(dados["duplicatas"], 1) if d["valor"] > 0]
    if not dups:
        dups = [("", nota.emissao or agora_utc().date(), t["nota"])]
    c.chave_nfe = nota.chave
    ok, msg = compras.receber(c, _Form(receb), autor, duplicatas=dups, emissao=nota.emissao)
    if not ok:
        raise ErroEntrada(msg)
    nota.status, nota.compra_id, nota.lancada_em = "lancada", c.id, agora_utc()
    if pedido:
        faltou = [i for i in c.itens if not i.recebido]
        if faltou:
            almox.registrar(o, "recebimento", f"Pedido #{c.numero}: {len(faltou)} item(ns) do pedido não vieram na "
                            f"NF {nota.numero}", autor)
    return c


class _Form(dict):
    def get(self, k, default=None, type=None):
        v = super().get(k, default)
        return type(v) if type and v is not None else v


def _produto_novo(it, f, n):
    from erp.views.cadastros import UNIDADES
    nome = " ".join((f.get(f"novo_nome_{n}") or it["descricao"]).split()).upper()[:160]
    unidade = f.get(f"novo_unidade_{n}") if f.get(f"novo_unidade_{n}") in UNIDADES else (
        it["unidade"] if it["unidade"] in UNIDADES else "UN")
    tipo = f.get(f"novo_tipo_{n}") if f.get(f"novo_tipo_{n}") in almox.TIPOS_PRODUTO else "materia_prima"
    p = Produto(nome=nome, descricao_tecnica=nome, unidade=unidade, tipo=tipo, ncm=so_digitos(it["ncm"], 8),
                ean=it["ean"][:14], preco=ZERO, estoque=ZERO)
    db.session.add(p)
    db.session.flush()
    return p


def pedidos_abertos(nota):
    return (Compra.query.filter(Compra.fornecedor_id == nota.fornecedor_id, Compra.status.in_(compras.ABERTAS))
            .order_by(Compra.id.desc()).all())


# ---------- SEFAZ: notas emitidas contra o CNPJ (distribuição DF-e) ----------
ESPERA = timedelta(hours=1)  # regra da SEFAZ: sem documento novo, consultar de novo só depois de 1 hora


def buscar_na_sefaz(autor=""):
    """Baixa os resumos e XMLs de notas emitidas para o CNPJ da empresa. Devolve (ok, mensagem)."""
    from erp.services import fiscal, nfe_provedores as prov
    c = fiscal.config()
    sem_certificado = not c.certificado and current_app.config.get("NFE_PROVEDOR", "sefaz") == "sefaz"
    if sem_certificado or not c.cnpj or not c.uf:
        return False, "Configure o CNPJ, a UF e o certificado A1 em Nota fiscal > Configuração."
    agora = agora_utc()
    if c.dfe_espera_ate and agora < c.dfe_espera_ate:
        falta = int((c.dfe_espera_ate - agora).total_seconds() // 60) + 1
        return False, f"A SEFAZ só deixa consultar de novo daqui a {falta} minuto(s) (não há notas novas)."
    novas = canceladas = 0
    msg = ""
    try:
        with fiscal._provedor(c) as p:
            for _ in range(20):
                r = p.distribuicao(c.uf, c.ambiente, c.cnpj, c.dfe_ult_nsu)
                c.dfe_consulta_em = agora_utc()
                if r["cstat"] == "656":
                    c.dfe_espera_ate = agora_utc() + ESPERA
                    msg = "A SEFAZ pediu para esperar 1 hora antes de consultar de novo (consumo indevido)."
                    break
                if r["cstat"] not in ("137", "138"):
                    return False, f"SEFAZ: {r['cstat']} {r['motivo']}"
                for doc in r["docs"]:
                    a, b = _guardar_documento(doc, autor)
                    novas += a
                    canceladas += b
                c.dfe_ult_nsu = (r["ult_nsu"] or c.dfe_ult_nsu)[:15]
                if r["cstat"] == "137" or int(r["ult_nsu"] or 0) >= int(r["max_nsu"] or 0):
                    c.dfe_espera_ate = agora_utc() + ESPERA
                    break
    except prov.ErroProvedor as e:
        return False, str(e)
    except Exception:
        return False, "Sem resposta da SEFAZ. Tente de novo em alguns minutos."
    return True, msg or (f"{novas} nota(s) nova(s) da SEFAZ" + (f", {canceladas} cancelada(s)" if canceladas else "")
                         + ". Próxima consulta liberada em 1 hora.")


def _guardar_documento(doc, autor):
    """Um documento da distribuição. Devolve (nova, cancelada)."""
    schema, xml = doc.get("schema", ""), doc.get("xml", "")
    try:
        if schema.startswith("procNFe"):
            n, novo = registrar(xml, "sefaz", doc.get("nsu", ""), autor)
            return int(novo), 0
        raiz = _parse(xml)
        if schema.startswith("resNFe"):
            chave = _t(raiz, "n:chNFe")
            if len(chave) != 44 or NotaEntrada.query.filter_by(chave=chave).first():
                return 0, 0
            nota = NotaEntrada(chave=chave, origem="sefaz", nsu=doc.get("nsu", ""), status="resumo",
                               emitente_cnpj=(_t(raiz, "n:CNPJ") or _t(raiz, "n:CPF"))[:14],
                               emitente_nome=_t(raiz, "n:xNome")[:160], valor=_d(raiz, "n:vNF"),
                               emissao=_data(_t(raiz, "n:dhEmi")), numero=int(chave[25:34]), serie=int(chave[22:25]),
                               autor=(autor or "")[:120])
            if _t(raiz, "n:cSitNFe") == "3":
                nota.status = "cancelada"
            db.session.add(nota)
            return 1, 0
        if schema.startswith(("resEvento", "procEventoNFe")):
            chave, tipo = _t(raiz, ".//n:chNFe"), _t(raiz, ".//n:tpEvento")
            nota = NotaEntrada.query.filter_by(chave=chave).first() if chave else None
            if nota and tipo == "110111" and nota.status in ("resumo", "pendente"):
                nota.status = "cancelada"
                return 0, 1
    except ErroEntrada:
        pass
    return 0, 0


def baixar_xml(nota, autor=""):
    """Para nota que veio só como resumo: manifesta "ciência da operação" (libera o XML) e busca pela chave."""
    from erp.services import fiscal, nfe_provedores as prov
    c = fiscal.config()
    if nota.status != "resumo":
        return False, "Esta nota já tem o XML."
    try:
        with fiscal._provedor(c) as p:
            if not nota.manifestada:
                r = p.manifestar(c.uf, c.ambiente, c.cnpj, nota.chave, 2)
                if not r.ok and r.cstat != "573":  # 573 = já manifestada
                    return False, f"Ciência da operação recusada: {r.cstat} {r.motivo}"
                nota.manifestada = True
            r = p.distribuicao(c.uf, c.ambiente, c.cnpj, chave=nota.chave)
    except prov.ErroProvedor as e:
        return False, str(e)
    except Exception:
        return False, "Sem resposta da SEFAZ. Tente de novo em alguns minutos."
    for doc in r.get("docs", []):
        if doc.get("schema", "").startswith("procNFe"):
            registrar(doc["xml"], "sefaz", doc.get("nsu", ""), autor)
            return True, "XML baixado: confira os itens e dê entrada."
    return False, ("Ciência da operação registrada. A SEFAZ costuma liberar o XML em alguns minutos: tente baixar "
                   "de novo depois.")
