"""Gera notas de fornecedor (XML) e extratos (OFX) FICTÍCIOS em exemplos/ficticios/, no jeito que cada tipo de
fornecedor e banco costuma mandar: usina em mm e kg, revenda com abreviações em polegada, loja de solda com caixa
e marca, nota para outro CNPJ, sem protocolo, NFC-e, XML quebrado e um ZIP com repetida. Nada aqui é documento real.

Uso: python exemplos/gerar_ficticios.py
"""
import os
import sys
import zipfile
from datetime import date, timedelta
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from erp.amostras import NS, chave  # noqa: E402

PASTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ficticios")
HOJE = date.today()
EMPRESA = "11444777000161"  # CNPJ da Metalúrgica Demo


def nota(numero, emitente, itens, frete="0", duplicatas=None, destinatario=EMPRESA, protocolo=True, modelo="55"):
    """itens: (cProd, xProd, NCM, uCom, qCom, vUnCom, vIPI, vDesc, vICMSST)."""
    emissao = HOJE - timedelta(days=2)
    ch = chave(emitente[0], numero, quando=emissao)
    if modelo == "65":
        ch = ch[:20] + "65" + ch[22:]
    dets, tot = [], {k: Decimal(0) for k in ("prod", "ipi", "desc", "st")}
    for n, (cod, desc, ncm, un, q, vun, ipi, dsc, st) in enumerate(itens, 1):
        vprod = (Decimal(q) * Decimal(vun)).quantize(Decimal("0.01"))
        tot["prod"] += vprod
        tot["ipi"] += Decimal(ipi)
        tot["desc"] += Decimal(dsc)
        tot["st"] += Decimal(st)
        icms = (f"<ICMS10><orig>0</orig><CST>10</CST><vBCST>{vprod}</vBCST><vICMSST>{Decimal(st):.2f}</vICMSST></ICMS10>"
                if Decimal(st) else "<ICMS00><orig>0</orig><CST>00</CST></ICMS00>")
        dets.append(f'<det nItem="{n}"><prod><cProd>{cod}</cProd><cEAN>SEM GTIN</cEAN><xProd>{desc}</xProd>'
                    f'<NCM>{ncm}</NCM><CFOP>5101</CFOP><uCom>{un}</uCom><qCom>{q}</qCom><vUnCom>{vun}</vUnCom>'
                    f'<vProd>{vprod}</vProd>' + (f'<vDesc>{Decimal(dsc):.2f}</vDesc>' if Decimal(dsc) else "") +
                    f'<indTot>1</indTot></prod><imposto><ICMS>{icms}</ICMS><IPI><cEnq>999</cEnq><IPITrib><CST>50</CST>'
                    f'<vIPI>{Decimal(ipi):.2f}</vIPI></IPITrib></IPI></imposto></det>')
    vnf = tot["prod"] - tot["desc"] + tot["ipi"] + tot["st"] + Decimal(frete)
    if duplicatas is None:
        duplicatas = [28]
    partes = [(vnf / len(duplicatas)).quantize(Decimal("0.01"))] * len(duplicatas)
    partes[-1] = vnf - sum(partes[:-1])
    dups = "".join(f"<dup><nDup>{k:03d}</nDup><dVenc>{emissao + timedelta(days=dias):%Y-%m-%d}</dVenc>"
                   f"<vDup>{v:.2f}</vDup></dup>" for k, (dias, v) in enumerate(zip(duplicatas, partes), 1))
    prot = (f'<protNFe versao="4.00"><infProt><tpAmb>1</tpAmb><chNFe>{ch}</chNFe><nProt>135{numero:012d}</nProt>'
            f'<cStat>100</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>') if protocolo else ""
    return (f'<?xml version="1.0" encoding="UTF-8"?><nfeProc xmlns="{NS}" versao="4.00"><NFe><infNFe Id="NFe{ch}" '
            f'versao="4.00"><ide><cUF>35</cUF><natOp>VENDA DE PRODUCAO DO ESTABELECIMENTO</natOp><mod>{modelo}</mod>'
            f'<serie>1</serie><nNF>{numero}</nNF><dhEmi>{emissao}T08:15:00-03:00</dhEmi><tpNF>1</tpNF></ide>'
            f'<emit><CNPJ>{emitente[0]}</CNPJ><xNome>{emitente[1]}</xNome><xFant>{emitente[2]}</xFant><enderEmit>'
            f'<UF>{emitente[3]}</UF><fone>1140028922</fone></enderEmit></emit><dest><CNPJ>{destinatario}</CNPJ>'
            f'<xNome>METALURGICA DEMO LTDA</xNome></dest>{"".join(dets)}<total><ICMSTot><vProd>{tot["prod"]:.2f}</vProd>'
            f'<vST>{tot["st"]:.2f}</vST><vFrete>{Decimal(frete):.2f}</vFrete><vSeg>0.00</vSeg><vDesc>{tot["desc"]:.2f}'
            f'</vDesc><vIPI>{tot["ipi"]:.2f}</vIPI><vOutro>0.00</vOutro><vNF>{vnf:.2f}</vNF></ICMSTot></total>'
            f'<cobr>{dups}</cobr></infNFe></NFe>{prot}</nfeProc>')


USINA = ("60111222000150", "SIDERURGICA FICTICIA DO SUL S.A.", "SIDERFIC", "RS")
REVENDA = ("33444555000166", "COMERCIAL DE FERRO E ACO FICTICIO LTDA", "FERRO FICTICIO", "SP")
SOLDA = ("22333444000177", "CASA DA SOLDA FICTICIA EIRELI", "CASA DA SOLDA", "SP")
OUTRA = ("55666777000188", "DISTRIBUIDORA FICTICIA DE PERFIS LTDA", "PERFIS FIC", "PR")

NOTAS = {
    # usina: mm, kg e a palavra "laminado"
    "01_usina_mm_kg.xml": nota(70451, USINA, [
        ("100254", "CANTONEIRA LAMINADA ABAS IGUAIS 25,40 X 3,17 MM ASTM A36 6000MM", "72162100", "KG", "357.000", "8.12", "0", "0", "0"),
        ("100381", "CANTONEIRA LAMINADA ABAS IGUAIS 38,10 X 4,76 MM ASTM A36 6000MM", "72162100", "KG", "192.960", "8.05", "0", "0", "0"),
        ("200617", "BARRA CHATA LAMINADA 38,10 X 6,35 MM SAE 1020 6000MM", "72142000", "KG", "113.400", "7.98", "0", "0", "0"),
        ("410475", "CHAPA GROSSA LQ ASTM A36 4,75 X 1200 X 3000 MM", "72085200", "KG", "805.200", "7.60", "0", "0", "0"),
    ], frete="380.00", duplicatas=[30, 60, 90]),
    # revenda: polegada abreviada, barra/chapa como unidade, metalon, bitola #, item fora do cadastro, desconto
    "02_revenda_abreviada.xml": nota(18823, REVENDA, [
        ("CT118", "CANT 1 X 1/8 BR 6MTS", "72162100", "BR", "20", "74.90", "0", "35.00", "0"),
        ("MT3016", "TUBO METALON 30X30 #16 6M", "73066100", "PC", "15", "84.50", "0", "0", "0"),
        ("UE10050", "PERFIL U ENRIJ 100X50X17 #14 6M", "72166110", "BR", "8", "239.00", "0", "40.00", "0"),
        ("CH18", "CHAPA FINA FQ 1/8 1,20X3,00", "72085300", "CH", "2", "735.00", "0", "0", "0"),
        ("PS1220", "PARAFUSO SEXTAVADO 1/2 X 2 ZINCADO", "73181500", "UN", "100", "1.35", "0", "0", "0"),
    ], duplicatas=[28]),
    # loja de solda: caixa com 25, marca em vez do nome técnico, ST
    "03_solda_caixa_marca.xml": nota(5512, SOLDA, [
        ("DC7", "DISCO CORTE INOX 180X1,6X22,23 7POL CX C/25", "68042211", "CX", "2", "142.50", "14.25", "0", "18.40"),
        ("OK4600", "ELETRODO OK 46.00 2,5MM LATA 5KG", "83111000", "LT", "4", "128.00", "0", "0", "21.10"),
        ("ER70", "ARAME SOLDA MIG ER70S-6 1,0MM CARRETEL 15KG", "72292000", "RL", "3", "262.00", "0", "0", "0"),
        ("LV01", "LUVA RASPA CANO LONGO", "42032100", "PR", "24", "13.20", "0", "0", "0"),
    ], frete="45.00", duplicatas=[21, 42]),
    "04_outro_cnpj.xml": nota(901, OUTRA, [("PU", "PERFIL U 100X50 #14", "72166110", "BR", "4", "230.00", "0", "0", "0")],
                              destinatario="99888777000166"),
    "05_sem_protocolo.xml": nota(902, OUTRA, [("CT", "CANTONEIRA 1X1/8", "72162100", "BR", "5", "75.00", "0", "0", "0")],
                                 protocolo=False),
    "06_nfce.xml": nota(77, SOLDA, [("LV01", "LUVA RASPA", "42032100", "PR", "1", "13.20", "0", "0", "0")], modelo="65"),
    "07_quebrado.xml": '<?xml version="1.0"?><nfeProc><NFe><infNFe Id="NFe123"',
}


def ofx_itau():
    """Itaú: OFX 1 (SGML), valores com vírgula, histórico em NAME e MEMO."""
    d = HOJE
    tr = [("ITAU20261119001", d, "9250,00", "PIX TRANSF CONSTRUTORA HO19/11", "12.345.678/0001-90"),
          ("ITAU20261119002", d, "3712,35", "BOLETO RECEBIDO AGRO SILOS DO VALE", ""),
          ("ITAU20261119003", d, "-2350,00", "PAG CONTA ENERGIA ELETRICA", ""),
          ("ITAU20261119004", d, "-27,80", "TAR MANUT CONTA", ""),
          ("ITAU20261119005", d, "8400,00", "TED RECEBIDA AGRO SILOS", "")]
    linhas = "".join(f"<STMTTRN>\n<TRNTYPE>{'CREDIT' if not v.startswith('-') else 'DEBIT'}\n<DTPOSTED>{dt:%Y%m%d}100000[-03:EST]\n"
                     f"<TRNAMT>{v}\n<FITID>{f}\n<CHECKNUM>{f[-6:]}\n<NAME>{n}\n<MEMO>{m or n}\n</STMTTRN>\n"
                     for f, dt, v, n, m in tr)
    return ("OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nSECURITY:NONE\nENCODING:USASCII\nCHARSET:1252\n\n<OFX>\n"
            "<SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS><LANGUAGE>POR</SONRS></SIGNONMSGSRSV1>\n"
            "<BANKMSGSRSV1><STMTTRNRS><TRNUID>1<STMTRS><CURDEF>BRL<BANKACCTFROM><BANKID>0341<ACCTID>12345-6"
            f"<ACCTTYPE>CHECKING</BANKACCTFROM><BANKTRANLIST><DTSTART>{d:%Y%m%d}<DTEND>{d:%Y%m%d}\n{linhas}"
            f"</BANKTRANLIST><LEDGERBAL><BALAMT>21480,55<DTASOF>{d:%Y%m%d}</LEDGERBAL></STMTRS></STMTTRNRS>"
            "</BANKMSGSRSV1></OFX>\n")


def ofx_c6():
    """C6: OFX 2 (XML com as tags fechadas)."""
    d = HOJE
    tr = [("c6-8f2a01", d - timedelta(days=1), "4200.00", "Pix recebido de INDUSTRIA PLASTICA NORTE"),
          ("c6-8f2a02", d, "-6800.00", "Pagamento de boleto - ALUGUEL GALPAO"),
          ("c6-8f2a03", d, "-14.90", "Tarifa de servicos")]
    linhas = "".join(f"<STMTTRN><TRNTYPE>{'CREDIT' if not v.startswith('-') else 'DEBIT'}</TRNTYPE>"
                     f"<DTPOSTED>{dt:%Y%m%d}000000[-3:BRT]</DTPOSTED><TRNAMT>{v}</TRNAMT><FITID>{f}</FITID>"
                     f"<MEMO>{m}</MEMO></STMTTRN>" for f, dt, v, m in tr)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<?OFX OFXHEADER="200" VERSION="211" SECURITY="NONE" '
            'OLDFILEUID="NONE" NEWFILEUID="NONE"?>\n<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>BRL</CURDEF>'
            '<BANKACCTFROM><BANKID>336</BANKID><ACCTID>0001234567</ACCTID><ACCTTYPE>CHECKING</ACCTTYPE></BANKACCTFROM>'
            f'<BANKTRANLIST>{linhas}</BANKTRANLIST><LEDGERBAL><BALAMT>38485.10</BALAMT><DTASOF>{d:%Y%m%d}</DTASOF>'
            '</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>')


def main():
    os.makedirs(PASTA, exist_ok=True)
    for nome, xml in NOTAS.items():
        with open(os.path.join(PASTA, nome), "w", encoding="utf-8") as f:
            f.write(xml)
    with zipfile.ZipFile(os.path.join(PASTA, "08_lote_com_repetida.zip"), "w") as z:
        z.writestr("nota_a.xml", NOTAS["01_usina_mm_kg.xml"])
        z.writestr("nota_a_copia.xml", NOTAS["01_usina_mm_kg.xml"])
        z.writestr("leia-me.txt", "nao e xml")
    with open(os.path.join(PASTA, "extrato_itau.ofx"), "w", encoding="latin-1") as f:
        f.write(ofx_itau())
    with open(os.path.join(PASTA, "extrato_c6.ofx"), "w", encoding="utf-8") as f:
        f.write(ofx_c6())
    print(f"Arquivos fictícios em {PASTA}")


if __name__ == "__main__":
    main()
