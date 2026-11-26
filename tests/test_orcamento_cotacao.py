"""Orçamento → cotação: produto na linha do orçamento, preenchimento automático e cotação só do que falta."""
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp.models import Cotacao, OSOrcamentoItem, db
from erp.services import almox, cotacao, orcamento as orc
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestOrcamentoCotacao(BaseAlmox):
    def montar(self):
        cant = self.material(nome="Cantoneira 1x1/8", codigo="CANT", estoque=Decimal(10),
                             custo_medio=Decimal("12.50"))
        tubo = self.material(nome="Tubo 40x40", descricao_tecnica="TUBO QUADRADO 40X40 #18", codigo="TB40",
                             estoque=Decimal(0))
        o = almox.nova_os("Escada", "Ana")
        orc.salvar_orcamento(o, MultiDict({
            "novos": "4",
            "novo_0_grupo": "material", "novo_0_produto": orc.rotulo_produto(cant), "novo_0_qtd": "30",
            "novo_1_grupo": "material", "novo_1_produto": "TB40", "novo_1_qtd": "12", "novo_1_valor": "20",
            "novo_2_grupo": "material", "novo_2_descricao": "Eletrodo especial XPTO", "novo_2_qtd": "5",
            "novo_3_grupo": "mao_de_obra", "novo_3_descricao": "Solda", "novo_3_qtd": "10", "novo_3_valor": "50"}))
        db.session.commit()
        return o, cant, tubo

    def test_produto_preenche_descricao_unidade_e_custo(self):
        with usar_empresa(self.e1):
            o, cant, tubo = self.montar()
            linha = OSOrcamentoItem.query.filter_by(produto_id=cant.id).one()
            self.assertEqual((linha.descricao, linha.unidade, linha.valor_unitario),
                             (cant.nome_tecnico, "M", Decimal("12.5")))
            self.assertEqual(OSOrcamentoItem.query.filter_by(produto_id=tubo.id).one().valor_unitario, Decimal(20))
            with self.assertRaises(orc.ErroOrcamento):
                orc.salvar_orcamento(o, MultiDict({"novos": "1", "novo_0_grupo": "material",
                                                   "novo_0_produto": "NAO-EXISTE", "novo_0_qtd": "1"}))
            db.session.rollback()
            with self.assertRaises(orc.ErroOrcamento):  # produto só em material
                orc.salvar_orcamento(o, MultiDict({"novos": "1", "novo_0_grupo": "mao_de_obra",
                                                   "novo_0_produto": "CANT", "novo_0_qtd": "1"}))

    def test_cotacao_so_do_que_falta(self):
        with usar_empresa(self.e1):
            o, cant, tubo = self.montar()
            c, n, avisos = cotacao.do_orcamento(o, "Ana", so_falta=True)
            db.session.commit()
            itens = {i.produto.id: i.quantidade for i in c.itens}
            self.assertEqual(itens, {cant.id: Decimal(20), tubo.id: Decimal(12)})  # 30 − 10 em estoque
            self.assertEqual(c.os_id, o.id)
            self.assertTrue(any("Eletrodo especial" in a for a in avisos))  # sem produto: avisa
            c2, _, _ = cotacao.do_orcamento(o, "Ana", so_falta=False)
            self.assertEqual({i.produto.id: i.quantidade for i in c2.itens}, {cant.id: Decimal(30), tubo.id: Decimal(12)})

    def test_nada_a_comprar_e_sem_material(self):
        with usar_empresa(self.e1):
            cant = self.material(nome="Chapa", codigo="CH", estoque=Decimal(100))
            o = almox.nova_os("Pouco", "Ana")
            orc.salvar_orcamento(o, MultiDict({"novos": "1", "novo_0_grupo": "material", "novo_0_produto": "CH",
                                               "novo_0_qtd": "5"}))
            with self.assertRaises(cotacao.ErroCotacao) as e:
                cotacao.do_orcamento(o, "Ana")
            self.assertIn("já cobre", str(e.exception))
            vazia = almox.nova_os("Sem material", "Ana")
            with self.assertRaises(cotacao.ErroCotacao):
                cotacao.do_orcamento(vazia, "Ana")

    def test_tela(self):
        with usar_empresa(self.e1):
            o, *_ = self.montar()
            oid = o.id
        c = self.cliente_http()
        html = c.get(f"/os/{oid}/orcamento").get_data(as_text=True)
        self.assertIn("Gerar cotação de compra do material", html)
        self.assertIn('<datalist id="produtos">', html)
        r = c.post(f"/os/{oid}/orcamento", data={"acao": "gerar_cotacao", "so_falta": "1", "_csrf": c.token})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/compras/cotacoes/", r.headers["Location"])
        with usar_empresa(self.e1):
            self.assertEqual(Cotacao.query.filter_by(os_id=oid).count(), 1)
