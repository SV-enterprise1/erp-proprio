"""NFS-e no padrão nacional (DPS montada e assinada, envio com a Sefin simulada, rejeição, DANFSe e cancelamento) e
o DRE gerencial mês a mês com ponto de equilíbrio."""
import base64
import gzip
import json
from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock

import requests
from lxml import etree

from erp.models import Cliente, Lancamento, NotaServico, OrdemServico, db
from erp.services import almox, dre_mensal, fiscal, nfse
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox
from tests.test_nfe import certificado_de_teste

NS = {"n": "http://www.sped.fazenda.gov.br/nfse", "ds": "http://www.w3.org/2000/09/xmldsig#"}


class Resp:
    def __init__(self, status, dados=None, conteudo=b""):
        self.status_code, self.dados, self.content = status, dados, conteudo

    def json(self):
        if self.dados is None:
            raise ValueError
        return self.dados


def gz64(texto):
    return base64.b64encode(gzip.compress(texto.encode())).decode()


def abrir(corpo, campo):
    return etree.fromstring(gzip.decompress(base64.b64decode(corpo[campo])))


class TestNFSe(BaseAlmox):
    def preparar(self):
        with usar_empresa(self.e1):
            c = self.configurar()
            self.assertIsNone(fiscal.salvar_certificado(c, certificado_de_teste(), "1234"))
            cl = Cliente(nome="Construtora Alfa Ltda", documento="11444777000161", cod_municipio="3550308",
                         cep="01310100", endereco="Av. Paulista", numero="1000", bairro="Bela Vista",
                         email="fiscal@alfa.com.br")
            db.session.add(cl)
            db.session.flush()
            o = almox.nova_os("Montagem de mezanino metálico", "Ana", cliente_id=cl.id)
            o.valor_venda = Decimal("2500")
            db.session.commit()
            self.assertIn("código de tributação nacional do serviço (6 dígitos)", nfse.faltando(c))
            return o.id

    def test_emite_rejeita_cancela(self):
        oid = self.preparar()
        h = self.cliente_http("um@x.com")
        h.post("/fiscal/nfse/config", data={"_csrf": h.token, "ambiente": "2", "serie": "1", "ctribnac": "070201",
                                            "aliquota": "3,5", "descricao": "Serviço de montagem."})
        form = h.get(f"/fiscal/nfse/nova?os={oid}").get_data(as_text=True)
        self.assertIn("Montagem de mezanino metálico - OS", form)
        self.assertIn('name="valor" value="2500"', form)
        self.assertNotIn("style=", form)
        self.assertIn("Emitir NFS-e", h.get(f"/os/{oid}").get_data(as_text=True))
        # 1ª tentativa: rejeitada
        erro = Resp(400, {"erros": [{"Codigo": "E0312", "Descricao": "Contribuinte não habilitado"}]})
        with mock.patch.object(requests, "request", return_value=erro):
            r = h.post("/fiscal/nfse/nova", data={"_csrf": h.token, "os": oid, "valor": "2.500,00",
                                                  "descricao": "Montagem de mezanino", "ctribnac": "070201",
                                                  "aliquota": "3,5", "competencia": hoje().isoformat()},
                       follow_redirects=True)
        self.assertIn("[E0312] Contribuinte não habilitado", r.get_data(as_text=True))
        # 2ª: autorizada
        nota_xml = '<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse"><infNFSe><nNFSe>15</nNFSe></infNFSe></NFSe>'
        chave = "3" * 50
        ok = Resp(201, {"chaveAcesso": chave, "nfseXmlGZipB64": gz64(nota_xml), "alertas": []})
        arquivos = []

        def responde(metodo, url, **kw):
            import os
            arquivos.extend(kw["cert"])
            self.assertTrue(all(os.path.exists(p) for p in kw["cert"]))  # certificado na conexão (TLS mútuo)
            return ok
        with mock.patch.object(requests, "request", side_effect=responde) as req:
            h.post("/fiscal/nfse/nova", data={"_csrf": h.token, "os": oid, "valor": "2.500,00", "retido": "1",
                                              "descricao": "Montagem de mezanino", "ctribnac": "070201",
                                              "aliquota": "3,5", "competencia": hoje().isoformat()})
        import os
        self.assertFalse(any(os.path.exists(p) for p in arquivos))  # PEM temporários apagados
        metodo, url = req.call_args.args
        self.assertEqual((metodo, url), ("POST", "https://sefin.producaorestrita.nfse.gov.br/SefinNacional/nfse"))
        dps = abrir(req.call_args.kwargs["json"], "dpsXmlGZipB64")
        inf = dps.find("n:infDPS", NS)
        self.assertEqual(len(inf.get("Id")), 45)
        self.assertTrue(inf.get("Id").startswith("DPS35503082" + "11222333000181" + "00001"))
        valor = lambda caminho: dps.findtext(caminho, namespaces=NS)  # noqa: E731
        self.assertEqual(valor("n:infDPS/n:tpAmb"), "2")
        self.assertEqual(valor("n:infDPS/n:nDPS"), "2")  # o 1 foi da rejeitada
        self.assertEqual(valor("n:infDPS/n:prest/n:regTrib/n:opSimpNac"), "3")
        self.assertEqual(valor("n:infDPS/n:toma/n:CNPJ"), "11444777000161")
        self.assertEqual(valor("n:infDPS/n:toma/n:end/n:endNac/n:cMun"), "3550308")
        self.assertEqual(valor("n:infDPS/n:serv/n:cServ/n:cTribNac"), "070201")
        self.assertEqual(valor("n:infDPS/n:valores/n:vServPrest/n:vServ"), "2500.00")
        self.assertEqual(valor("n:infDPS/n:valores/n:trib/n:tribMun/n:pAliq"), "3.50")
        self.assertEqual(valor("n:infDPS/n:valores/n:trib/n:tribMun/n:tpRetISSQN"), "2")
        ref = dps.find("ds:Signature/ds:SignedInfo/ds:Reference", NS)
        self.assertEqual(ref.get("URI"), "#" + inf.get("Id"))
        self.assertTrue(dps.findtext("ds:Signature/ds:SignatureValue", namespaces=NS))
        with usar_empresa(self.e1):
            n = NotaServico.query.filter_by(status="autorizada").one()
            self.assertEqual((n.numero, n.chave), ("15", chave))
            self.assertIn("NFS-e 15 emitida", " ".join(e.texto for e in db.session.get(OrdemServico, oid).eventos))
            nid = n.id
        # DANFSe
        with mock.patch.object(requests, "request", return_value=Resp(200, conteudo=b"%PDF-1.7 danfse")) as req:
            pdf = h.get(f"/fiscal/nfse/{nid}/danfse")
        self.assertEqual(pdf.data, b"%PDF-1.7 danfse")
        self.assertEqual(req.call_args.args[1], f"https://adn.producaorestrita.nfse.gov.br/danfse/{chave}")
        # cancelamento
        r = h.post(f"/fiscal/nfse/{nid}", data={"_csrf": h.token, "codigo": "1", "motivo": "curto"},
                   follow_redirects=True)
        self.assertIn("pelo menos 15 letras", r.get_data(as_text=True))
        with mock.patch.object(requests, "request", return_value=Resp(201, {})) as req:
            h.post(f"/fiscal/nfse/{nid}", data={"_csrf": h.token, "codigo": "1",
                                                "motivo": "Valor do serviço informado errado"})
        self.assertTrue(req.call_args.args[1].endswith(f"/nfse/{chave}/eventos"))
        ev = abrir(req.call_args.kwargs["json"], "pedidoRegistroEventoXmlGZipB64")
        self.assertEqual(ev.findtext("n:infPedReg/n:chNFSe", namespaces=NS), chave)
        self.assertEqual(ev.findtext("n:infPedReg/n:e101101/n:cMotivo", namespaces=NS), "1")
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(NotaServico, nid).status, "cancelada")
        lista = h.get("/fiscal/nfse/").get_data(as_text=True)
        self.assertIn("cancelada", lista)
        self.assertNotIn("style=", lista)

    def test_permissao_e_validacoes(self):
        oid = self.preparar()
        with usar_empresa(self.e1):
            c = fiscal.config()
            c.nfse_ctribnac = "070201"
            o = db.session.get(OrdemServico, oid)
            o.cliente.documento = ""
            with self.assertRaises(nfse.ErroNFSe) as e:
                nfse.emitir(c, o, o.cliente, Decimal(100), "x", "", None)
            self.assertIn("CPF ou CNPJ", str(e.exception))
            with self.assertRaises(nfse.ErroNFSe):
                nfse.emitir(c, o, None, Decimal(0), "x", "", None)
        self.usuario("almoxarife", "alm@x.com")
        self.assertEqual(self.cliente_http("alm@x.com").get("/fiscal/nfse/").status_code, 403)


class TestDREMensal(BaseAlmox):
    def test_meses_e_equilibrio(self):
        inicio = hoje().replace(day=1)
        passado = (inicio - timedelta(days=1)).replace(day=1)
        with usar_empresa(self.e1):
            cl = Cliente(nome="Alfa")
            db.session.add(cl)
            db.session.flush()
            p = self.material(custo_medio=Decimal(10))
            almox.estoque.movimentar(p, Decimal(100), "cadastro", custo=Decimal(10))
            o = almox.nova_os("Portão", "Ana", cliente_id=cl.id)
            almox.retirar(o, p, Decimal(30), "João", "Ana")  # R$ 300 de material
            o.valor_venda = Decimal(2000)
            almox.encerrar(o, "Ana")
            o.encerrada_em = datetime.combine(passado + timedelta(days=4), datetime.min.time()) + timedelta(hours=15)
            db.session.add_all([
                Lancamento(tipo="pagar", descricao="Aluguel", categoria="Aluguel", valor=Decimal(800),
                           vencimento=passado + timedelta(days=9)),
                Lancamento(tipo="pagar", descricao="Aço", categoria="Compra de mercadoria", valor=Decimal(999),
                           vencimento=passado + timedelta(days=9)),
                Lancamento(tipo="receber", descricao="Sucata", valor=Decimal(100), vencimento=passado + timedelta(days=3))])
            db.session.commit()
            r = dre_mensal.calcular(3)
            col = r["colunas"][-2]
            self.assertEqual(col["inicio"], passado)
            self.assertEqual((col["os"], col["receita_os"], col["outras_receitas"], col["receita"]),
                             (1, Decimal("2000.00"), Decimal("100.00"), Decimal("2100.00")))
            self.assertEqual(col["material"], Decimal("300.00"))
            self.assertEqual(col["despesas"], {"Aluguel": Decimal(800)})  # compra de mercadoria fica de fora
            self.assertEqual(col["resultado"], col["margem"] - Decimal(800))
            self.assertIsNotNone(r["equilibrio"]["faturamento"])
        h = self.cliente_http("um@x.com")
        html = h.get("/relatorios/dre-mensal?meses=3").get_data(as_text=True)
        self.assertIn("Ponto de equilíbrio", html)
        self.assertIn("Aluguel", html)
        self.assertNotIn("style=", html)
        self.assertTrue(h.get("/relatorios/dre-mensal?planilha=1").data.startswith(b"PK"))
        self.usuario("almoxarife", "alm@x.com")
        self.assertEqual(self.cliente_http("alm@x.com").get("/relatorios/dre-mensal").status_code, 302)
