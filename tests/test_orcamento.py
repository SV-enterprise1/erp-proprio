"""Orçado × realizado da OS: orçamento com taxas editáveis, preço sugerido, custos realizados e a tela."""
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp.models import OrdemServico, OSCusto, OSTaxa, db
from erp.services import almox
from erp.services import orcamento as orc
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox

ORCAMENTO = {
    "novos": "3",
    "novo_0_grupo": "material", "novo_0_descricao": "Perfis e chapas", "novo_0_qtd": "1", "novo_0_valor": "1.000,00",
    "novo_1_grupo": "mao_de_obra", "novo_1_descricao": "Soldador", "novo_1_unidade": "h", "novo_1_qtd": "20",
    "novo_1_valor": "50",
    "novo_2_grupo": "terceiros", "novo_2_descricao": "", "novo_2_qtd": "", "novo_2_valor": "",
    "taxas_novas": "3",
    "taxa_nova_0_nome": "Impostos", "taxa_nova_0_pct": "10", "taxa_nova_0_base": "venda",
    "taxa_nova_1_nome": "Despesas administrativas", "taxa_nova_1_pct": "10", "taxa_nova_1_base": "custo",
    "taxa_nova_2_nome": "", "taxa_nova_2_pct": "", "taxa_nova_2_base": "venda",
    "margem_desejada": "15", "valor_venda": "",
}


class TestOrcamento(BaseAlmox):
    def os_com_orcamento(self):
        o = almox.nova_os("Escada metálica", "Ana")
        orc.salvar_orcamento(o, MultiDict(ORCAMENTO))
        db.session.commit()
        return o

    def test_preco_sugerido_e_resultado_orcado(self):
        with usar_empresa(self.e1):
            o = self.os_com_orcamento()
            self.assertEqual(len(o.orcamento), 2)  # a linha de terceiros sem descrição não entra
            self.assertEqual([t.nome for t in o.taxas], ["Impostos", "Despesas administrativas"])
            r = orc.calcular(o)
            # custo 1.000 + 20 h × 50 = 2.000; +10% sobre o custo = 2.200; ÷ (1 − (10% + 15%)) = 2.933,33
            self.assertEqual(r["orcado"]["custo"], Decimal("2000.00"))
            self.assertEqual(r["sugerido"], Decimal("2933.33"))
            self.assertEqual(r["venda"], Decimal("2933.33"))  # sem valor combinado, usa o sugerido
            self.assertEqual(r["orcado"]["total_taxas"], Decimal("493.33"))  # 293,33 de impostos + 200 adm.
            self.assertEqual(r["orcado"]["resultado"], Decimal("440.00"))  # 15% de margem
            self.assertEqual(r["orcado"]["margem"], Decimal("15.00"))
            self.assertEqual(r["horas"]["orcado"], Decimal(20))

    def test_tudo_editavel_e_apagavel(self):
        with usar_empresa(self.e1):
            o = self.os_com_orcamento()
            item = next(i for i in o.orcamento if i.grupo == "mao_de_obra")
            imp, adm = o.taxas
            orc.salvar_orcamento(o, MultiDict({
                f"item_{item.id}_grupo": "mao_de_obra", f"item_{item.id}_descricao": "Soldador",
                f"item_{item.id}_qtd": "30", f"item_{item.id}_valor": "55,50",
                **{f"item_{i.id}_descricao": "" for i in o.orcamento if i.id != item.id},  # apaga o material
                f"taxa_{imp.id}_nome": "ISS", f"taxa_{imp.id}_pct": "5", f"taxa_{imp.id}_base": "venda",
                f"taxa_{adm.id}_nome": "",  # apaga a taxa
                "margem_desejada": "", "valor_venda": "2.500,00"}))
            db.session.commit()
            o = db.session.get(OrdemServico, o.id)
            self.assertEqual([(i.descricao, i.quantidade, i.valor_unitario) for i in o.orcamento],
                             [("Soldador", Decimal(30), Decimal("55.5"))])
            self.assertEqual([(t.nome, t.percentual) for t in o.taxas], [("ISS", Decimal(5))])
            self.assertEqual(OSTaxa.query.count(), 1)
            r = orc.calcular(o)
            self.assertEqual(r["venda"], Decimal("2500.00"))  # o combinado manda
            self.assertEqual(r["orcado"]["resultado"], Decimal("2500") - Decimal("1665") - Decimal("125"))

    def test_numeros_como_se_digita_no_brasil(self):
        for texto, valor in (("3.800", "3800"), ("1.234.567", "1234567"), ("R$ 2.500", "2500"), ("3.800,50", "3800.5"),
                             ("3,8", "3.8"), ("3.8", "3.8"), ("12.50", "12.5"), ("45", "45")):
            self.assertEqual(orc._num(texto, None, "x"), Decimal(valor), texto)

    def test_linhas_extras_do_botao_mais(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Galpão", "Ana")
            f = {"novos": "6", "taxas_novas": "5"}
            for n in range(6):
                f.update({f"novo_{n}_grupo": "material", f"novo_{n}_descricao": f"Item {n}",
                          f"novo_{n}_qtd": "1", f"novo_{n}_valor": "10"})
            for n in range(5):
                f.update({f"taxa_nova_{n}_nome": f"Taxa {n}", f"taxa_nova_{n}_pct": "1",
                          f"taxa_nova_{n}_base": "venda"})
            orc.salvar_orcamento(o, MultiDict(f))
            db.session.commit()
            self.assertEqual(OSCusto.query.filter_by(os_id=o.id).count(), 6)
            self.assertEqual(OSTaxa.query.filter_by(os_id=o.id).count(), 5)
            outra = almox.nova_os("Vazia", "Ana")
            orc.salvar_orcamento(outra, MultiDict({"novos": "abc", "taxas_novas": "999999999"}))  # sem travar

    def test_erros_nao_gravam(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Portão", "Ana")
            with self.assertRaises(orc.ErroOrcamento) as e:
                orc.salvar_orcamento(o, MultiDict({"novos": "1", "novo_0_grupo": "material",
                                                   "novo_0_descricao": "Tubo", "novo_0_valor": "abc",
                                                   "taxas_novas": "1", "taxa_nova_0_nome": "Imposto",
                                                   "taxa_nova_0_pct": "120", "taxa_nova_0_base": "venda"}))
            self.assertIn("Tubo", str(e.exception))
            self.assertIn("Imposto", str(e.exception))

    def test_realizado_com_estoque_e_custos_lancados(self):
        with usar_empresa(self.e1):
            o = self.os_com_orcamento()
            p = self.material(estoque=Decimal(100), custo_medio=Decimal("12.00"))
            almox.retirar(o, p, 50, "João", "Ana")  # 50 m × 12 = 600
            orc.lancar_custo(o, MultiDict({"grupo": "mao_de_obra", "descricao": "Soldagem", "colaborador": "João",
                                           "qtd": "24", "valor": "50", "data": "2026-11-20"}), "Ana")
            orc.lancar_custo(o, MultiDict({"grupo": "terceiros", "descricao": "Pintura", "valor": "300"}), "Ana")
            db.session.commit()
            r = orc.calcular(o)
            por = {g["grupo"]: g for g in r["grupos"]}
            self.assertEqual(por["material"]["realizado"], Decimal("600.00"))
            self.assertEqual(por["mao_de_obra"]["realizado"], Decimal("1200.00"))
            self.assertEqual(por["mao_de_obra"]["diferenca"], Decimal("200.00"))
            self.assertEqual(por["terceiros"]["realizado"], Decimal("300.00"))
            self.assertIsNone(por["terceiros"]["pct"])  # sem orçado
            self.assertEqual(r["realizado"]["custo"], Decimal("2100.00"))
            self.assertEqual(r["horas"]["realizado"], Decimal(24))
            # mesmas taxas no realizado: 10% sobre 2.100 + 10% sobre a venda (293,33)
            self.assertEqual(r["realizado"]["total_taxas"], Decimal("503.33"))
            self.assertEqual(r["realizado"]["resultado"], Decimal("2933.33") - Decimal("2100") - Decimal("503.33"))
            self.assertIn("Custo lançado", " ".join(e.texto for e in o.eventos))
            with self.assertRaises(orc.ErroOrcamento):
                orc.lancar_custo(o, MultiDict({"grupo": "outros", "descricao": "Sem valor", "valor": ""}), "Ana")

    def test_copiar_taxas_de_outra_os(self):
        with usar_empresa(self.e1):
            a = self.os_com_orcamento()
            b = almox.nova_os("Outra", "Ana")
            self.assertEqual(orc.ultima_com_taxas(b).id, a.id)
            orc.copiar_taxas(b, a)
            db.session.commit()
            self.assertEqual([(t.nome, t.percentual, t.base) for t in b.taxas],
                             [(t.nome, t.percentual, t.base) for t in a.taxas])
            self.assertEqual(b.margem_desejada, Decimal(15))
            with self.assertRaises(orc.ErroOrcamento):
                orc.copiar_taxas(b, a)

    def test_tela_e_permissoes(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Escada", "Ana")
            db.session.commit()
            oid = o.id
            self.usuario("almoxarife", "almox@x.com")
        c = self.cliente_http()
        html = c.get(f"/os/{oid}").get_data(as_text=True)
        self.assertIn("Orçado × realizado", html)
        dados = dict(ORCAMENTO, acao="salvar", _csrf=c.token)
        r = c.post(f"/os/{oid}/orcamento", data=dados, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("Orçamento salvo", html)
        self.assertIn("2.933,33", html)
        r = c.post(f"/os/{oid}/orcamento", data={"acao": "usar_sugerido", "_csrf": c.token}, follow_redirects=True)
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(OrdemServico, oid).valor_venda, Decimal("2933.33"))
        r = c.post(f"/os/{oid}/orcamento", data={"acao": "lancar", "grupo": "outros", "descricao": "Frete",
                                                 "qtd": "1", "valor": "80", "_csrf": c.token}, follow_redirects=True)
        self.assertIn("Custo lançado", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            cid = OSCusto.query.one().id
        c.post(f"/os/{oid}/orcamento", data={"acao": "excluir_custo", "custo": cid, "_csrf": c.token})
        with usar_empresa(self.e1):
            self.assertEqual(OSCusto.query.count(), 0)
        # almoxarife vê a OS, mas não os custos
        a = self.cliente_http("almox@x.com")
        self.assertNotIn("Orçado × realizado", a.get(f"/os/{oid}").get_data(as_text=True))
        self.assertEqual(a.get(f"/os/{oid}/orcamento").status_code, 302)
        # outra empresa não acha a OS
        outro = self.cliente_http("dois@x.com")
        self.assertEqual(outro.get(f"/os/{oid}/orcamento").status_code, 404)
