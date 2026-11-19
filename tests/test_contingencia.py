"""Contingência offline da NFC-e (tpEmis 9): emissão sem a SEFAZ, transmissão depois, resolução da nota que ficou
sem resposta (cancelamento por substituição ou inutilização), e o XML real com QR Code offline."""
from datetime import timedelta
from decimal import Decimal

from lxml import etree

from erp.models import NotaFiscal, agora_utc, db
from erp.services import fiscal, nfe_provedores as prov, vendas
from erp.tenant import usar_empresa
from tests.test_nfce import NFCE, BaseNfce
from tests.test_nfe import ProvedorTeste, certificado_de_teste


class TestContingenciaAutomatica(BaseNfce):
    def test_sem_resposta_emite_offline_e_depois_cancela_por_substituicao(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            v = self.venda_pdv()
            ProvedorTeste.roteiro = ["erro"]
            ok, msg, _ = fiscal.emitir_nfce(v, "")
            self.assertTrue(ok, msg)
            self.assertIn("CONTINGÊNCIA", msg)
            original, cont = sorted(v.notas, key=lambda n: n.numero)
            self.assertEqual((original.numero, original.status), (1, "erro"))
            self.assertEqual((cont.numero, cont.status, cont.contingencia), (2, "contingencia", True))
            self.assertEqual(original.substituida_por_id, cont.id)
            self.assertEqual(cont.chave[-1], "9")
            # não emite outra nem deixa cancelar a venda enquanto a contingência não foi transmitida
            self.assertFalse(fiscal.emitir_nfce(v, "")[0])
            with self.assertRaises(vendas.ErroVenda):
                vendas.cancelar(v)
            # SEFAZ volta: a contingência é autorizada e a original (que tinha chegado) é cancelada por substituição
            ProvedorTeste.consultas = ["autorizada"]
            resumo, msg = fiscal.transmitir_pendentes()
            self.assertEqual((resumo["autorizadas"], resumo["canceladas"]), (1, 1), msg)
            self.assertEqual((cont.status, original.status), ("autorizada", "cancelada"))
            self.assertEqual(ProvedorTeste.substituicoes, [(original.chave, cont.chave)])
            self.assertEqual(fiscal.pendentes(), ([], []))

    def test_original_que_nao_chegou_tem_o_numero_inutilizado(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            v = self.venda_pdv()
            ProvedorTeste.roteiro = ["erro"]
            fiscal.emitir_nfce(v, "")
            ProvedorTeste.consultas = ["217"]
            resumo, _ = fiscal.transmitir_pendentes()
            self.assertEqual(resumo["inutilizadas"], 1)
            original = next(n for n in v.notas if n.numero == 1)
            self.assertEqual(original.status, "inutilizada")

    def test_sefaz_ainda_fora_mantem_pendente(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            ProvedorTeste.roteiro = ["erro", "erro"]
            fiscal.emitir_nfce(self.venda_pdv(), "")
            fiscal.emitir_nfce(self.venda_pdv(), "")
            ProvedorTeste.transmissoes = ["erro"]
            resumo, _ = fiscal.transmitir_pendentes()
            self.assertEqual((resumo["sem_resposta"], resumo["autorizadas"]), (1, 0))
            self.assertEqual(len(fiscal.pendentes()[0]), 2)  # parou na primeira, as duas continuam
            nota = fiscal.pendentes()[0][0]
            nota.criado_em = agora_utc() - timedelta(hours=21)
            db.session.commit()
            self.assertEqual(fiscal.atrasadas(), [nota])

    def test_opcao_automatica_desligada(self):
        with usar_empresa(self.e1):
            self.configurar_nfce(contingencia_auto_no_form="1")  # sem a caixa marcada
            ProvedorTeste.roteiro = ["erro"]
            ok, _, _ = fiscal.emitir_nfce(self.venda_pdv(), "")
            self.assertFalse(ok)
            self.assertEqual(NotaFiscal.query.filter_by(status="contingencia").count(), 0)


class TestContingenciaLigada(BaseNfce):
    def test_ligada_nao_chama_a_sefaz(self):
        with usar_empresa(self.e1):
            c = self.configurar_nfce()
            self.assertIsNotNone(fiscal.ligar_contingencia(c, "curto"))
            self.assertIsNone(fiscal.ligar_contingencia(c, "Internet da loja fora do ar"))
            db.session.commit()
            v = self.venda_pdv()
            ok, _, _ = fiscal.emitir_nfce(v, "12345678909")
            self.assertTrue(ok)
            self.assertEqual(ProvedorTeste.emitidas, [])
            self.assertEqual((v.notas[0].status, v.notas[0].justificativa), ("contingencia", "Internet da loja fora do ar"))

    def test_pdv_e_telas(self):
        with usar_empresa(self.e1):
            self.configurar_nfce()
            from erp.models import Produto
            p = Produto(nome="Café", codigo="CAF", preco=Decimal("20"), estoque=5, ncm="09012100")
            db.session.add(p)
            db.session.commit()
            pid = p.id
        c = self.cliente_http()
        c.post("/pdv/abrir", data={"abertura": "0", "_csrf": c.token})
        ProvedorTeste.roteiro = ["erro"]
        j = c.post("/pdv/finalizar", headers={"X-CSRF": c.token}, json={
            "itens": [{"id": pid, "qtd": 1}], "forma": "dinheiro", "recebido": 50, "nfce": True}).get_json()
        self.assertTrue(j["nfce_ok"] and j["contingencia"], j)
        self.assertIn("1 NFC-e em contingência", c.get("/pdv").get_data(as_text=True))
        self.assertIn("Transmitir agora", c.get("/fiscal/notas").get_data(as_text=True))
        # a próxima venda com a SEFAZ no ar transmite a pendente sozinha
        ProvedorTeste.consultas = ["autorizada"]
        j = c.post("/pdv/finalizar", headers={"X-CSRF": c.token}, json={
            "itens": [{"id": pid, "qtd": 1}], "forma": "pix", "nfce": True}).get_json()
        self.assertTrue(j["nfce_ok"] and not j["contingencia"])
        with usar_empresa(self.e1):
            self.assertEqual(fiscal.pendentes(), ([], []))
        r = c.post("/fiscal/config", data={"acao": "contingencia_ligar", "motivo": "SEFAZ fora do ar hoje",
                                           "_csrf": c.token})
        self.assertEqual(r.status_code, 302)
        self.assertIn("Contingência da NFC-e LIGADA", c.get("/pdv").get_data(as_text=True))
        c.post("/fiscal/config", data={"acao": "contingencia_desligar", "_csrf": c.token})
        self.assertNotIn("LIGADA", c.get("/pdv").get_data(as_text=True))


class TestXmlRealContingencia(BaseNfce):
    def test_xml_offline_qrcode_danfce_e_evento_de_substituicao(self):
        self.app.config["NFE_PROVEDOR"] = "sefaz"
        with usar_empresa(self.e1):
            c = self.configurar_nfce()
            fiscal.salvar_certificado(c, certificado_de_teste(), "1234")
            db.session.commit()
            v = self.venda_pdv(recebido="30")
            d, _, erros = fiscal.montar_nfce(v, "")
            self.assertEqual(erros, [])
            d.numero, d.contingencia = 4, fiscal.MOTIVO_SEM_RESPOSTA
            with fiscal._provedor(c) as p:
                nfe = p.gerar_xml(d)
                ns = {"n": prov.NS}
                chave = nfe.find(".//n:infNFe", ns).attrib["Id"][3:]
                self.assertEqual(chave[34], "9")  # tpEmis dentro da chave
                self.assertEqual(nfe.findtext(".//n:ide/n:tpEmis", namespaces=ns), "9")
                self.assertTrue(nfe.findtext(".//n:ide/n:dhCont", namespaces=ns))
                self.assertEqual(nfe.findtext(".//n:ide/n:xJust", namespaces=ns), fiscal.MOTIVO_SEM_RESPOSTA)
                qr = nfe.findtext(".//infNFeSupl/qrCode") or nfe.findtext(".//n:infNFeSupl/n:qrCode", namespaces=ns)
                partes = qr.split("p=")[1].split("|")
                self.assertEqual(len(partes), 8, qr)  # offline: chave|2|tpAmb|dia|vNF|digVal|idCSC|hash
                self.assertEqual(partes[4], "20.00")
                # cupom de contingência (sem protocolo ainda)
                pdf = fiscal.danfe_pdf(etree.tostring(nfe, encoding="unicode"), 65)
                self.assertTrue(pdf.startswith(b"%PDF"))
                # evento de cancelamento por substituição montado e assinado
                from pynfe.entidades.evento import EventoCancelarNota
                capturado = {}
                p._evento = lambda uf, amb, ev, modelo=55, ajustar=None: capturado.setdefault(
                    "xml", p.gerar_evento(amb, ev, ajustar))
                p.cancelar_substituicao("SP", 2, c.cnpj, "3" * 44, "135000000000001", "Substituida pela outra nota",
                                        chave)
            ev = capturado["xml"]
            texto = etree.tostring(ev, encoding="unicode")
            self.assertIn("<tpEvento>110112</tpEvento>", texto)
            self.assertIn("ID110112" + "3" * 44 + "01", texto)
            det = next(x for x in ev.iter() if etree.QName(x).localname == "detEvento")
            campos = {etree.QName(x).localname: x.text for x in det}
            self.assertEqual(list(campos), ["descEvento", "cOrgaoAutor", "tpAutor", "verAplic", "nProt", "xJust",
                                            "chNFeRef"])
            self.assertEqual(campos["descEvento"], "Cancelamento por substituicao")
            self.assertEqual((campos["chNFeRef"], campos["cOrgaoAutor"], campos["tpAutor"]), (chave, "35", "1"))
            self.assertIn("Signature", texto)
