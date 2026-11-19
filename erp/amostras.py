"""Arquivos de exemplo (NF-e de fornecedor e extrato OFX) para a demonstração e os testes. Não são documentos
reais: a chave e o CNPJ são fictícios e o XML não tem assinatura."""
from datetime import date, timedelta
from decimal import Decimal

NS = "http://www.portalfiscal.inf.br/nfe"


def chave(cnpj, numero, serie=1, quando=None, uf="35"):
    quando = quando or date.today()
    base = f"{uf}{quando:%y%m}{cnpj:0>14}55{serie:03d}{numero:09d}1{numero:08d}"
    pesos, soma = [2, 3, 4, 5, 6, 7, 8, 9], 0
    for i, d in enumerate(reversed(base)):
        soma += int(d) * pesos[i % 8]
    dv = 11 - soma % 11
    return base + str(0 if dv >= 10 else dv)


def xml_nfe(numero, itens, emitente=("11222333000181", "ACOS EXEMPLO LTDA"), destinatario="11444777000161",
            emissao=None, duplicatas=None, frete="0.00", protocolo=True):
    """itens = [(cProd, xProd, NCM, uCom, qCom, vUnCom, vIPI)]."""
    emissao = emissao or date.today()
    ch = chave(emitente[0], numero, quando=emissao)
    dets, vprod, vipi = [], Decimal(0), Decimal(0)
    for n, (cod, desc, ncm, un, q, vun, ipi) in enumerate(itens, 1):
        total = (Decimal(q) * Decimal(vun)).quantize(Decimal("0.01"))
        vprod += total
        vipi += Decimal(ipi)
        dets.append(f'<det nItem="{n}"><prod><cProd>{cod}</cProd><cEAN>SEM GTIN</cEAN><xProd>{desc}</xProd>'
                    f'<NCM>{ncm}</NCM><CFOP>5101</CFOP><uCom>{un}</uCom><qCom>{q}</qCom><vUnCom>{vun}</vUnCom>'
                    f'<vProd>{total}</vProd><cEANTrib>SEM GTIN</cEANTrib><uTrib>{un}</uTrib><qTrib>{q}</qTrib>'
                    f'<vUnTrib>{vun}</vUnTrib><indTot>1</indTot></prod><imposto><ICMS><ICMS00><orig>0</orig>'
                    f'<CST>00</CST></ICMS00></ICMS><IPI><cEnq>999</cEnq><IPITrib><CST>50</CST>'
                    f'<vIPI>{Decimal(ipi):.2f}</vIPI></IPITrib></IPI></imposto></det>')
    vnf = vprod + vipi + Decimal(frete)
    if duplicatas is None:
        duplicatas = [(emissao + timedelta(days=28), vnf)]
    dups = "".join(f"<dup><nDup>{k:03d}</nDup><dVenc>{v:%Y-%m-%d}</dVenc><vDup>{Decimal(x):.2f}</vDup></dup>"
                   for k, (v, x) in enumerate(duplicatas, 1))
    prot = (f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><chNFe>{ch}</chNFe><dhRecbto>{emissao}T10:00:00-03:00'
            f'</dhRecbto><nProt>135000000000001</nProt><cStat>100</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo>'
            f'</infProt></protNFe>') if protocolo else ""
    return (f'<?xml version="1.0" encoding="UTF-8"?><nfeProc xmlns="{NS}" versao="4.00"><NFe><infNFe Id="NFe{ch}" '
            f'versao="4.00"><ide><cUF>35</cUF><natOp>VENDA</natOp><mod>55</mod><serie>1</serie><nNF>{numero}</nNF>'
            f'<dhEmi>{emissao}T09:00:00-03:00</dhEmi><tpNF>1</tpNF></ide><emit><CNPJ>{emitente[0]}</CNPJ>'
            f'<xNome>{emitente[1]}</xNome><enderEmit><UF>SP</UF><fone>1133334444</fone></enderEmit></emit>'
            f'<dest><CNPJ>{destinatario}</CNPJ><xNome>CLIENTE</xNome></dest>{"".join(dets)}<total><ICMSTot>'
            f'<vProd>{vprod:.2f}</vProd><vFrete>{Decimal(frete):.2f}</vFrete><vSeg>0.00</vSeg><vDesc>0.00</vDesc>'
            f'<vIPI>{vipi:.2f}</vIPI><vST>0.00</vST><vOutro>0.00</vOutro><vNF>{vnf:.2f}</vNF></ICMSTot></total>'
            f'<cobr>{dups}</cobr></infNFe></NFe>{prot}</nfeProc>')


def ofx(transacoes, saldo, quando=None, banco="336", conta="12345-6"):
    """transacoes = [(fitid, data, valor, histórico)] -> extrato OFX 1.0 (SGML), como exportam C6 e Itaú."""
    quando = quando or date.today()
    linhas = "".join(f"<STMTTRN><TRNTYPE>{'CREDIT' if Decimal(v) > 0 else 'DEBIT'}<DTPOSTED>{d:%Y%m%d}120000"
                     f"<TRNAMT>{Decimal(v):.2f}<FITID>{f}<MEMO>{h}</STMTTRN>\n" for f, d, v, h in transacoes)
    return ("OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nENCODING:USASCII\nCHARSET:1252\n\n<OFX><BANKMSGSRSV1>"
            f"<STMTTRNRS><STMTRS><CURDEF>BRL<BANKACCTFROM><BANKID>{banco}<ACCTID>{conta}<ACCTTYPE>CHECKING"
            f"</BANKACCTFROM><BANKTRANLIST><DTSTART>{quando:%Y%m%d}<DTEND>{quando:%Y%m%d}\n{linhas}</BANKTRANLIST>"
            f"<LEDGERBAL><BALAMT>{Decimal(saldo):.2f}<DTASOF>{quando:%Y%m%d}</LEDGERBAL></STMTRS></STMTTRNRS>"
            "</BANKMSGSRSV1></OFX>")
