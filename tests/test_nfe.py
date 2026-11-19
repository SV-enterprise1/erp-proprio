"""NF-e: configuração, montagem (impostos), numeração, emissão/eventos com um provedor de teste e o XML assinado
de verdade pela PyNFe com um certificado gerado aqui (sem falar com a SEFAZ)."""
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from werkzeug.datastructures import MultiDict

from erp.models import Cliente, ConfigFiscal, NotaFiscal, PerfilFiscal, Produto, db
from erp.services import fiscal, nfe_provedores as prov, vendas
from erp.tenant import usar_empresa
from tests.test_erp import Base

CNPJ = "11222333000181"
CONFIG = {"razao_social": "Empresa Um Ltda", "cnpj": CNPJ, "ie": "110042490114", "crt": "1", "logradouro": "Rua A",
          "numero": "10", "bairro": "Centro", "municipio": "São Paulo", "cod_municipio": "3550308", "uf": "SP",
          "cep": "01001000", "ambiente": "2", "serie": "1", "proximo_1": "1", "proximo_2": "1"}
DEST = {"nome": "Cliente Teste", "documento": "12345678909", "indicador_ie": "9", "logradouro": "Rua B",
        "numero": "5", "bairro": "Bairro", "municipio": "Rio de Janeiro", "cod_municipio": "3304557", "uf": "RJ",
        "cep": "20040002", "mod_frete": "9", "volumes": "1", "consumidor_final": "on"}


class ProvedorTeste(prov.Provedor):
    """Responde como a SEFAZ, sem rede. `roteiro` define as próximas respostas da emissão."""
    nome = "teste"
    roteiro = []
    emitidas = []

    def __init__(self, certificado=b"", senha=""):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *e):
        pass

    def configurado(self):
        return True, ""

    consultas = []  # respostas da consulta: "autorizada" | "217" (não consta) | "erro"
    transmissoes = []  # respostas da transmissão de contingência: "autorizada" | "rejeitada" | "erro"
    substituicoes = []  # (chave cancelada, chave que a substituiu)

    @staticmethod
    def _chave(d):
        return f"35{d.modelo:02d}{d.numero:039d}{'9' if d.contingencia else '1'}"

    def emitir(self, d):
        ProvedorTeste.emitidas.append(d)
        status = ProvedorTeste.roteiro.pop(0) if ProvedorTeste.roteiro else "autorizada"
        chave = self._chave(d)
        if status == "autorizada":
            return prov.Resposta(ok=True, status="autorizada", cstat="100", motivo="Autorizado", chave=chave,
                                 protocolo="135000000000001", xml="<nfeProc/>")
        if status == "erro":  # mandou e não teve resposta
            return prov.Resposta(ok=False, status="erro", motivo="Sem resposta da SEFAZ (Timeout).", chave=chave,
                                 xml=f'<NFe xmlns="{prov.NS}"><infNFe Id="NFe{chave}"/></NFe>')
        return prov.Resposta(ok=False, status="rejeitada", cstat="225", motivo="Falha no schema", chave=chave)

    def gerar_xml(self, d):
        from lxml import etree
        return etree.fromstring(f'<NFe xmlns="{prov.NS}"><infNFe Id="NFe{self._chave(d)}"/></NFe>')

    def transmitir(self, uf, ambiente, xml, modelo=65):
        status = ProvedorTeste.transmissoes.pop(0) if ProvedorTeste.transmissoes else "autorizada"
        if status == "autorizada":
            return prov.Resposta(ok=True, status="autorizada", cstat="100", motivo="Autorizado",
                                 protocolo="135000000000009", xml="<nfeProc/>")
        if status == "erro":
            return prov.Resposta(ok=False, status="erro", motivo="Sem resposta")
        return prov.Resposta(ok=False, status="rejeitada", cstat="225", motivo="Falha no schema")

    def consultar(self, uf, ambiente, chave, xml_enviado="", modelo=55):
        status = ProvedorTeste.consultas.pop(0) if ProvedorTeste.consultas else "erro"
        if status == "autorizada":
            return prov.Resposta(ok=True, status="autorizada", cstat="100", motivo="Autorizado", chave=chave,
                                 protocolo="135000000000005", xml="<nfeProc/>")
        if status == "217":
            return prov.Resposta(ok=False, status="rejeitada", cstat="217", motivo="NF-e nao consta na base")
        raise prov.ErroProvedor("Sem resposta da SEFAZ.")

    def cancelar_substituicao(self, uf, ambiente, cnpj, chave, protocolo, justificativa, chave_ref):
        ProvedorTeste.substituicoes.append((chave, chave_ref))
        return prov.Resposta(ok=True, status="registrado", cstat="135", motivo="Evento registrado",
                             protocolo="135000000000003", xml="<procEventoNFe/>")

    def cancelar(self, uf, ambiente, cnpj, chave, protocolo, justificativa, modelo=55):
        return prov.Resposta(ok=True, status="registrado", cstat="135", motivo="Evento registrado",
                             protocolo="135000000000002", xml="<procEventoNFe/>")

    def carta_correcao(self, uf, ambiente, cnpj, chave, texto, sequencia, modelo=55):
        return self.cancelar(uf, ambiente, cnpj, chave, "", texto)

    def inutilizar(self, uf, ambiente, cnpj, serie, inicio, fim, justificativa, modelo=55):
        return prov.Resposta(ok=True, status="homologada", cstat="102", motivo="Inutilizado", protocolo="1", xml="<i/>")


prov.PROVEDORES["teste"] = ProvedorTeste


class BaseNfe(Base):
    def setUp(self):
        super().setUp()
        self.app.config["NFE_PROVEDOR"] = "teste"
        ProvedorTeste.roteiro, ProvedorTeste.emitidas = [], []
        ProvedorTeste.consultas, ProvedorTeste.transmissoes, ProvedorTeste.substituicoes = [], [], []

    def configurar(self, **extra):
        c = fiscal.config()
        erro = fiscal.ler_config(c, MultiDict({**CONFIG, **extra}))
        self.assertIsNone(erro)
        db.session.commit()
        return c

    def venda(self, forma="pix", prazo="", desconto="0", itens=((Decimal("10.00"), 3), (Decimal("5.00"), 2))):
        cli = Cliente(nome="Cliente Teste", documento="12345678909")
        db.session.add(cli)
        v = vendas.nova("pedido", self.u1, cli)
        for n, (preco, q) in enumerate(itens):
            p = Produto(nome=f"Produto {n}", codigo=f"P{n}", preco=preco, estoque=100, ncm="48025610")
            db.session.add(p)
            db.session.flush()
            vendas.incluir(v, p, q)
        v.desconto = Decimal(desconto)
        vendas.confirmar(v, forma, prazo)
        db.session.commit()
        return v


class TestConfig(BaseNfe):
    def test_config_valida_e_cria_regra_padrao(self):
        with usar_empresa(self.e1):
            c = fiscal.config()
            self.assertIn("CNPJ", fiscal.faltando(c))
            self.assertEqual(fiscal.ler_config(c, MultiDict({**CONFIG, "cnpj": "11111111111111"})), "CNPJ da empresa inválido.")
            db.session.rollback()
            c = self.configurar()
            self.assertEqual(fiscal.faltando(c), [])
            self.assertEqual(fiscal.perfil_padrao().icms_situacao, "102")
        with usar_empresa(self.e2):  # a outra empresa não vê a configuração nem a regra
            self.assertIsNone(ConfigFiscal.query.first())
            self.assertIsNone(fiscal.perfil_padrao())

    def test_certificado_sefaz_faltando(self):
        self.app.config["NFE_PROVEDOR"] = "sefaz"
        with usar_empresa(self.e1):
            c = self.configurar()
            self.assertIn("certificado digital A1", fiscal.faltando(c))


class TestMontagem(BaseNfe):
    def test_simples_interestadual_com_desconto_rateado(self):
        with usar_empresa(self.e1):
            self.configurar()
            v = self.venda(desconto="4.00")
            d, avisos, erros = fiscal.montar(v, MultiDict(DEST))
            self.assertEqual(erros, [])
            self.assertEqual([i.cfop for i in d.itens], ["6102", "6102"])
            self.assertEqual([i.desconto for i in d.itens], [Decimal("3.00"), Decimal("1.00")])
            self.assertEqual(d.total, Decimal("36.00"))
            self.assertEqual(d.total, v.total)
            self.assertEqual(d.id_destino, 2)
            self.assertIn(fiscal.FRASE_SIMPLES, d.info_complementar)
            self.assertEqual(d.pagamentos[0].tipo, "17")

    def test_regime_normal_calcula_icms_pis_cofins(self):
        with usar_empresa(self.e1):
            self.configurar(crt="3", icms_interno="18")
            v = self.venda(itens=((Decimal("100.00"), 1),))
            d, _, erros = fiscal.montar(v, MultiDict({**DEST, "uf": "SP", "cod_municipio": "3550308"}))
            self.assertEqual(erros, [])
            i = d.itens[0]
            self.assertEqual((i.cfop, i.icms_situacao, i.icms_valor), ("5102", "00", Decimal("18.00")))
            self.assertEqual((i.pis_valor, i.cofins_valor), (Decimal("0.65"), Decimal("3.00")))
            # outro estado: 12% do Sudeste para o Sudeste
            d, _, _ = fiscal.montar(v, MultiDict({**DEST, "consumidor_final": "", "indicador_ie": "1",
                                                  "documento": CNPJ, "ie": "123456"}))
            self.assertEqual(d.itens[0].icms_aliquota, Decimal(12))

    def test_venda_a_prazo_gera_duplicatas(self):
        with usar_empresa(self.e1):
            self.configurar()
            v = self.venda(forma="prazo", prazo="30/60")
            d, _, _ = fiscal.montar(v, MultiDict(DEST))
            self.assertEqual(len(d.duplicatas), 2)
            self.assertEqual(sum(x.valor for x in d.duplicatas), d.total)
            self.assertTrue(d.pagamentos[0].a_prazo)

    def test_erros_de_cadastro(self):
        with usar_empresa(self.e1):
            self.configurar()
            v = self.venda()
            v.itens[0].produto.ncm = ""
            _, _, erros = fiscal.montar(v, MultiDict({**DEST, "documento": "123"}))
            self.assertTrue(any("CPF ou CNPJ" in e for e in erros))
            _, _, erros = fiscal.montar(v, MultiDict(DEST))
            self.assertTrue(any("NCM" in e for e in erros))


class TestEmissao(BaseNfe):
    def test_rejeitada_reenvia_com_o_mesmo_numero_e_cancela(self):
        with usar_empresa(self.e1):
            self.configurar()
            v = self.venda()
            ProvedorTeste.roteiro = ["rejeitada"]
            ok, msg, _ = fiscal.emitir(v, MultiDict(DEST), "Dono")
            self.assertFalse(ok)
            self.assertIn("rejeitada", msg)
            ok, msg, _ = fiscal.emitir(v, MultiDict(DEST), "Dono")
            self.assertTrue(ok, msg)
            self.assertEqual([d.numero for d in ProvedorTeste.emitidas], [1, 1])
            self.assertEqual(NotaFiscal.query.count(), 1)
            ok, _, _ = fiscal.emitir(v, MultiDict(DEST))
            self.assertFalse(ok)  # já tem nota autorizada
            with self.assertRaises(vendas.ErroVenda):
                vendas.cancelar(v)
            n = v.notas[0]
            self.assertFalse(fiscal.cancelar(n, "curto")[0])
            ok, _ = fiscal.cancelar(n, "Cliente desistiu da compra")
            self.assertTrue(ok)
            self.assertEqual(n.status, "cancelada")
            # próxima venda usa o número 2
            v2 = self.venda()
            fiscal.emitir(v2, MultiDict(DEST))
            self.assertEqual(v2.notas[0].numero, 2)

    def test_inutilizar_pula_a_numeracao(self):
        with usar_empresa(self.e1):
            c = self.configurar()
            ok, _ = fiscal.inutilizar(1, 3, "Números pulados por erro do sistema")
            self.assertTrue(ok)
            self.assertEqual(c.proximo_2, 4)

    def test_numeracao_separada_por_empresa(self):
        with usar_empresa(self.e1):
            self.configurar()
            fiscal.emitir(self.venda(), MultiDict(DEST))
        with usar_empresa(self.e2):
            self.configurar()
            v = self.venda()
            fiscal.emitir(v, MultiDict(DEST))
            self.assertEqual(v.notas[0].numero, 1)

    def test_telas(self):
        with usar_empresa(self.e1):
            self.configurar()
            v = self.venda()
            vid = v.id
        with usar_empresa(self.e2):
            self.configurar()
            outra = self.venda()
            fiscal.emitir(outra, MultiDict(DEST))
            nid_outra = outra.notas[0].id
        c = self.cliente_http()
        for url in ["/fiscal/config", "/fiscal/regras", "/fiscal/regras/nova", "/fiscal/notas", f"/vendas/{vid}/nfe"]:
            self.assertEqual(c.get(url).status_code, 200, url)
        self.assertIn("Emitir NF-e", c.get(f"/vendas/{vid}").get_data(as_text=True))
        r = c.post(f"/vendas/{vid}/nfe", data={**DEST, "_csrf": c.token, "salvar_cliente": "1"})
        self.assertEqual(r.status_code, 302)
        nid = int(re.search(r"/fiscal/notas/(\d+)", r.headers["Location"]).group(1))
        self.assertIn("Autorizada", c.get(f"/fiscal/notas/{nid}").get_data(as_text=True))
        self.assertEqual(c.get(f"/fiscal/notas/{nid}/xml").status_code, 200)
        self.assertEqual(c.get(f"/fiscal/notas/{nid_outra}").status_code, 404)
        self.assertEqual(c.get("/fiscal/notas/xmls").status_code, 200)
        with usar_empresa(self.e1):
            self.assertEqual(Cliente.query.filter_by(documento="12345678909").first().cod_municipio, "3304557")


def certificado_de_teste(cnpj=CNPJ, senha="1234"):
    """PFX autoassinado (só para montar e assinar o XML localmente)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
    from cryptography.x509.oid import NameOID
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"EMPRESA UM LTDA:{cnpj}")])
    agora = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora - timedelta(days=1))
            .not_valid_after(agora + timedelta(days=365)).sign(chave, hashes.SHA256()))
    return pkcs12.serialize_key_and_certificates(b"teste", chave, cert, None, BestAvailableEncryption(senha.encode()))


class TestXmlReal(BaseNfe):
    def test_certificado_e_xml_assinado_pela_pynfe(self):
        self.app.config["NFE_PROVEDOR"] = "sefaz"
        with usar_empresa(self.e1):
            c = self.configurar()
            pfx = certificado_de_teste()
            self.assertIsNotNone(fiscal.salvar_certificado(c, pfx, "errada"))
            self.assertIsNone(fiscal.salvar_certificado(c, pfx, "1234"))
            db.session.commit()
            self.assertNotEqual(c.certificado_senha, "1234")
            self.assertEqual(fiscal.decifrar(c.certificado_senha), "1234")
            self.assertEqual(fiscal.faltando(c), [])
            v = self.venda()
            d, _, erros = fiscal.montar(v, MultiDict(DEST))
            self.assertEqual(erros, [])
            d.numero = 7
            with fiscal._provedor(c) as p:
                self.assertEqual(p.configurado(), (True, ""))
                xml = p.gerar_xml(d)
                caminho = p.certificado
            import os
            self.assertFalse(os.path.exists(caminho))  # o arquivo temporário foi apagado
            chave = xml.find(".//n:infNFe", {"n": prov.NS}).attrib["Id"][3:]
            self.assertEqual(len(chave), 44)
            self.assertEqual(chave[6:20], CNPJ)
            from lxml import etree
            texto = etree.tostring(xml, encoding="unicode")
            self.assertIn("Signature", texto)
            self.assertIn("<vNF>", texto.replace("ns0:", ""))
