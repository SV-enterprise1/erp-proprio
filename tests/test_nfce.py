"""NFC-e (modelo 65) no PDV: configuração do CSC, montagem, numeração própria, emissão pelo PDV com o provedor de
teste e o XML real (assinado + QR Code) e o DANFCE gerados pela PyNFe/BrazilFiscalReport."""
import re
from decimal import Decimal

from lxml import etree
from werkzeug.datastructures import MultiDict

from erp.models import NotaFiscal, Produto, db
from erp.services import fiscal, nfe_provedores as prov, vendas
from erp.tenant import usar_empresa
from tests.test_nfe import CONFIG, DEST, BaseNfe, ProvedorTeste, certificado_de_teste

CSC = "0123456789ABCDEF0123456789ABCDEF"
NFCE = {**CONFIG, "csc_id_2": "000001", "csc_2": CSC, "nfce_serie": "2"}


class BaseNfce(BaseNfe):
    def configurar_nfce(self, **extra):
        return self.configurar(**{**NFCE, **extra})

    def venda_pdv(self, forma="dinheiro", recebido=None, itens=((Decimal("10.00"), 2),)):
        v = vendas.nova("pdv", self.u1)
        for n, (preco, q) in enumerate(itens):
            p = Produto(nome=f"Item {n}", codigo=f"I{n}", preco=preco, estoque=50, ncm="21011110")
            db.session.add(p)
            db.session.flush()
            vendas.incluir(v, p, q)
        if recebido is not None:
            v.recebido = Decimal(recebido)
        vendas.confirmar(v, forma)
        db.session.commit()
        return v


class TestConfigNfce(BaseNfce):
    def test_csc_cifrado_e_validado(self):
        with usar_empresa(self.e1):
            c = self.configurar()
            self.assertIn("CSC da NFC-e (homologação)", fiscal.faltando_nfce(c))
            self.assertIn("CSC", fiscal.ler_config(c, MultiDict({**NFCE, "csc_2": "curto"})))
            db.session.rollback()
            c = self.configurar_nfce()
            self.assertEqual(fiscal.faltando_nfce(c), [])
            self.assertNotEqual(c.csc_2, CSC)
            self.assertEqual(fiscal.decifrar(c.csc_2), CSC)
            # salvar de novo sem digitar o CSC mantém o guardado
            self.assertIsNone(fiscal.ler_config(c, MultiDict({**NFCE, "csc_2": ""})))
            self.assertEqual(fiscal.decifrar(c.csc_2), CSC)


class TestMontagemNfce(BaseNfce):
    def test_dinheiro_com_troco_e_cpf_na_nota(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            v = self.venda_pdv(recebido="50")
            d, _, erros = fiscal.montar_nfce(v, "123.456.789-09")
            self.assertEqual(erros, [])
            self.assertEqual((d.modelo, d.serie, d.id_destino, d.consumidor_final), (65, 2, 1, 1))
            self.assertEqual(d.destinatario.documento, "12345678909")
            self.assertIsNone(d.destinatario.endereco)
            self.assertEqual(d.total, Decimal("20.00"))
            self.assertEqual((d.pagamentos[0].tipo, d.pagamentos[0].valor, d.troco), ("01", Decimal("50.00"), Decimal("30.00")))
            self.assertEqual(d.csc, CSC)
            self.assertEqual(d.itens[0].cfop, "5102")

    def test_sem_cpf_e_cpf_invalido(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            v = self.venda_pdv(forma="debito")
            d, _, erros = fiscal.montar_nfce(v, "")
            self.assertEqual(erros, [])
            self.assertIsNone(d.destinatario)
            self.assertEqual(d.pagamentos[0].tipo, "04")
            _, _, erros = fiscal.montar_nfce(v, "111")
            self.assertIn("CPF/CNPJ da nota inválido.", erros)

    def test_sem_csc_nao_monta(self):
        with usar_empresa(self.e1):
            self.configurar()
            _, _, erros = fiscal.montar_nfce(self.venda_pdv(), "")
            self.assertTrue(any("CSC" in e for e in erros))


class TestEmissaoNfce(BaseNfce):
    def test_numeracao_separada_da_nfe(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            ok, msg, _ = fiscal.emitir_nfce(self.venda_pdv(), "")
            self.assertTrue(ok, msg)
            ok, _, _ = fiscal.emitir_nfce(self.venda_pdv(), "")
            v = self.venda()  # venda com NF-e: série 1, número 1
            fiscal.emitir(v, MultiDict(DEST))
            notas = {(n.modelo, n.serie, n.numero) for n in NotaFiscal.query.all()}
            self.assertEqual(notas, {(65, 2, 1), (65, 2, 2), (55, 1, 1)})
            self.assertEqual(ProvedorTeste.emitidas[0].modelo, 65)

    def test_rejeitada_reenvia_mesmo_numero_e_nao_deixa_nfe_junto(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            v = self.venda_pdv()
            ProvedorTeste.roteiro = ["rejeitada"]
            self.assertFalse(fiscal.emitir_nfce(v, "")[0])
            self.assertTrue(fiscal.emitir_nfce(v, "")[0])
            self.assertEqual([d.numero for d in ProvedorTeste.emitidas], [1, 1])
            ok, msg, _ = fiscal.emitir(v, MultiDict(DEST))
            self.assertFalse(ok)
            self.assertIn("já tem nota fiscal", msg)
            nota = v.notas[0]
            self.assertFalse(fiscal.carta_correcao(nota, "Correção qualquer com texto longo")[0])
            self.assertTrue(fiscal.cancelar(nota, "Cliente desistiu no caixa")[0])

    def test_inutilizar_nfce(self):
        with usar_empresa(self.e1):
            c = self.configurar_nfce()
            ok, msg = fiscal.inutilizar(1, 5, "Números pulados por queda de energia", modelo=65)
            self.assertTrue(ok, msg)
            self.assertEqual((c.nfce_proximo_2, c.proximo_2), (6, 1))

    def test_pdv_emite_e_abre_o_cupom(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            p = Produto(nome="Café", codigo="CAF", preco=Decimal("20"), estoque=5, ncm="09012100")
            db.session.add(p)
            db.session.commit()
            pid = p.id
        c = self.cliente_http()
        c.post("/pdv/abrir", data={"abertura": "0", "_csrf": c.token})
        self.assertIn("Emitir NFC-e", c.get("/pdv").get_data(as_text=True))
        r = c.post("/pdv/finalizar", headers={"X-CSRF": c.token}, json={
            "itens": [{"id": pid, "qtd": 1}], "forma": "pix", "nfce": True, "cpf": "12345678909"})
        j = r.get_json()
        self.assertTrue(j["nfce_ok"], j)
        self.assertIn("/danfce", j["cupom"])
        # CPF inválido: a venda fica gravada e a nota não sai
        r = c.post("/pdv/finalizar", headers={"X-CSRF": c.token}, json={
            "itens": [{"id": pid, "qtd": 1}], "forma": "pix", "nfce": True, "cpf": "111"})
        j = r.get_json()
        self.assertTrue(j["ok"])
        self.assertFalse(j["nfce_ok"])
        vid = j["id"]
        self.assertIn("Emitir NFC-e", c.get(f"/vendas/{vid}").get_data(as_text=True))
        r = c.post(f"/vendas/{vid}/nfce", data={"documento": "", "_csrf": c.token})
        self.assertEqual(r.status_code, 302)
        with usar_empresa(self.e1):
            self.assertEqual(NotaFiscal.query.filter_by(modelo=65, status="autorizada").count(), 2)
        self.assertEqual(c.get("/fiscal/notas?modelo=65").status_code, 200)


class TestXmlRealNfce(BaseNfce):
    def test_xml_assinado_com_qrcode_e_danfce(self):
        self.app.config["NFE_PROVEDOR"] = "sefaz"
        with usar_empresa(self.e1):
            c = self.configurar_nfce()
            fiscal.salvar_certificado(c, certificado_de_teste(), "1234")
            db.session.commit()
            v = self.venda_pdv(recebido="50", itens=((Decimal("10.00"), 2), (Decimal("3.50"), 1)))
            d, _, erros = fiscal.montar_nfce(v, "12345678909")
            self.assertEqual(erros, [])
            d.numero = 3
            with fiscal._provedor(c) as p:
                nfe = p.gerar_xml(d)
            ns = {"n": prov.NS}
            texto = etree.tostring(nfe, encoding="unicode")
            chave = nfe.find(".//n:infNFe", ns).attrib["Id"][3:]
            self.assertEqual(chave[20:22], "65")
            self.assertEqual(nfe.findtext(".//n:ide/n:mod", namespaces=ns), "65")
            self.assertEqual(nfe.findtext(".//n:ide/n:indPres", namespaces=ns), "1")
            self.assertEqual(nfe.findtext(".//n:ide/n:tpImp", namespaces=ns), "4")
            self.assertEqual(nfe.findtext(".//n:dest/n:CPF", namespaces=ns), "12345678909")
            self.assertIsNone(nfe.find(".//n:dest/n:enderDest", ns))
            self.assertEqual(nfe.findtext(".//n:det/n:prod/n:xProd", namespaces=ns), prov.ITEM_HOMOLOGACAO_NFCE)
            self.assertEqual(nfe.findtext(".//n:pag/n:vTroco", namespaces=ns), "26.50")
            qr = nfe.findtext(".//infNFeSupl/qrCode") or nfe.findtext(".//n:infNFeSupl/n:qrCode", namespaces=ns)
            self.assertTrue(qr and chave in qr and "|2|2|1|" in qr, qr)
            self.assertIn("Signature", texto)
            # DANFCE a partir do nfeProc (nota + protocolo)
            proc = etree.Element(f"{{{prov.NS}}}nfeProc", versao="4.00", nsmap={None: prov.NS})
            proc.append(nfe)
            prot = etree.SubElement(etree.SubElement(proc, f"{{{prov.NS}}}protNFe", versao="4.00"),
                                    f"{{{prov.NS}}}infProt")
            for k, val in (("tpAmb", "2"), ("verAplic", "x"), ("chNFe", chave), ("dhRecbto", "2026-11-19T10:00:00-03:00"),
                           ("nProt", "135260000000001"), ("digVal", "x"), ("cStat", "100"), ("xMotivo", "Autorizado")):
                etree.SubElement(prot, f"{{{prov.NS}}}{k}").text = val
            pdf = fiscal.danfe_pdf(etree.tostring(proc, encoding="unicode"), 65)
            self.assertTrue(pdf.startswith(b"%PDF"))
