"""Proposta da OS em PDF: textos editáveis, valor de venda, sem custos nem margem, e acesso."""
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp.models import Cliente, Empresa, OrdemServico, db
from erp.services import almox, orcamento as orc, proposta
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


def texto_do_pdf(conteudo):
    """Texto das páginas (o fpdf2 grava os textos sem compressão de fonte; basta procurar nos bytes)."""
    import re
    import zlib
    partes = []
    for bloco in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", conteudo, re.S):
        try:
            partes.append(zlib.decompress(bloco))
        except zlib.error:
            partes.append(bloco)
    return b" ".join(partes).decode("latin-1")


class TestProposta(BaseAlmox):
    def os_pronta(self):
        c = Cliente(nome="Construtora Horizonte", documento="11222333000181", municipio="Campinas", uf="SP")
        db.session.add(c)
        db.session.flush()
        o = almox.nova_os("Escada metálica com guarda-corpo", "Ana", cliente_id=c.id)
        orc.salvar_orcamento(o, MultiDict({"novos": "1", "novo_0_grupo": "mao_de_obra", "novo_0_descricao": "Soldador",
                                           "novo_0_qtd": "40", "novo_0_valor": "45", "taxas_novas": "1",
                                           "taxa_nova_0_nome": "Comissão secreta", "taxa_nova_0_pct": "3",
                                           "taxa_nova_0_base": "venda", "valor_venda": "18.400"}))
        proposta.salvar(o, MultiDict({"proposta_escopo": "Fabricação e montagem — pintura “esmalte”.",
                                      "proposta_prazo": "20 dias úteis", "proposta_pagamento": "30% no aceite",
                                      "proposta_validade": "15", "proposta_garantia": "12 meses"}))
        db.session.commit()
        return o

    def test_pdf_tem_o_que_o_cliente_precisa_e_nada_de_custo(self):
        with usar_empresa(self.e1):
            o = self.os_pronta()
            pdf = proposta.gerar_pdf(o, db.session.get(Empresa, self.e1), "Ana")
            self.assertTrue(pdf.startswith(b"%PDF"))
            texto = texto_do_pdf(pdf)
            for esperado in ("PROPOSTA", "Construtora Horizonte", "11.222.333/0001-81", "Escada met",
                             "18.400,00", "20 dias", "30% no aceite", "15 dias", "12 meses", "Fabrica"):
                self.assertIn(esperado, texto, esperado)
            for proibido in ("Soldador", "Comiss", "1.800", "margem"):
                self.assertNotIn(proibido, texto, proibido)
            self.assertIsNotNone(o.proposta_emitida_em)
            self.assertIn("Proposta gerada", " ".join(e.texto for e in o.eventos))

    def test_validacoes(self):
        with usar_empresa(self.e1):
            o = self.os_pronta()
            with self.assertRaises(proposta.ErroProposta):
                proposta.salvar(o, MultiDict({"proposta_validade": "abc"}))
            interna = almox.nova_os("Manutenção", "Ana", interna=True)
            with self.assertRaises(proposta.ErroProposta):
                proposta.gerar_pdf(interna, o.cliente, "Ana")
            sem_valor = almox.nova_os("Sem valor", "Ana", cliente_id=o.cliente_id)
            with self.assertRaises(proposta.ErroProposta):
                proposta.gerar_pdf(sem_valor, o.cliente, "Ana")

    def test_tela_e_acesso(self):
        with usar_empresa(self.e1):
            oid = self.os_pronta().id
            self.usuario("almoxarife", "almox@x.com")
        c = self.cliente_http()
        r = c.post(f"/os/{oid}/orcamento", data={"acao": "salvar_proposta", "proposta_escopo": "Novo escopo",
                                                 "proposta_validade": "10", "_csrf": c.token}, follow_redirects=True)
        self.assertIn("Proposta salva", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            self.assertEqual((o.proposta_escopo, o.proposta_validade, o.proposta_prazo), ("Novo escopo", 10, ""))
        r = c.get(f"/os/{oid}/proposta.pdf")
        self.assertEqual((r.status_code, r.mimetype), (200, "application/pdf"))
        a = self.cliente_http("almox@x.com")
        self.assertEqual(a.get(f"/os/{oid}/proposta.pdf").status_code, 302)
        self.assertEqual(self.cliente_http("dois@x.com").get(f"/os/{oid}/proposta.pdf").status_code, 404)
