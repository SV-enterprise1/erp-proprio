"""Menu por seções (páginas com as opções em cartões, por permissão) e o assistente Pergunte ao ERP (IA simulada
chamando as ferramentas de consulta)."""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from erp.models import Lancamento, Usuario, db
from erp.services import almox, assistente, correspondencia
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def texto(t):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=t)], stop_reason="end_turn")


def usa(nome, entrada, iid="t1"):
    return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name=nome, input=entrada, id=iid)],
                           stop_reason="tool_use")


class TestSecoes(BaseAlmox):
    def test_menu_e_paginas_de_secao(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Escada", "Ana", previsao=hoje() - timedelta(days=2))
            db.session.commit()
        h = self.cliente_http("um@x.com")
        html = h.get("/painel").get_data(as_text=True)
        menu = html.split("<nav>")[1].split("</nav>")[0]
        for s in ("/secao/producao", "/secao/compras", "/secao/estoque", "/secao/financeiro", "Pergunte ao ERP"):
            self.assertIn(s, menu)
        self.assertNotIn("Cotações", menu)  # as opções ficam dentro da seção
        pag = h.get("/secao/compras").get_data(as_text=True)
        for t in ("Cotações", "Pedidos de compra", "Notas de fornecedores", "Sugestão de reposição", "Fornecedores",
                  "Histórico de preços"):
            self.assertIn(t, pag)
        prod = h.get("/secao/producao").get_data(as_text=True)
        self.assertIn("1 atrasadas", prod)  # contador no cartão
        self.assertNotIn("style=", prod)
        # a tela de dentro mostra o caminho de volta e destaca a seção
        cot = h.get("/compras/cotacoes/").get_data(as_text=True)
        self.assertIn('class="voltar-secao" href="/secao/compras">← Compras', cot)
        self.assertIn('href="/secao/compras" class="on"', cot)
        self.assertEqual(h.get("/secao/nada").status_code, 404)

    def test_permissoes_por_secao(self):
        self.usuario("almoxarife", "alm@x.com")
        a = self.cliente_http("alm@x.com")
        menu = a.get("/painel").get_data(as_text=True).split("<nav>")[1].split("</nav>")[0]
        self.assertNotIn("/secao/financeiro", menu)
        self.assertEqual(a.get("/secao/financeiro").status_code, 404)
        compras = a.get("/secao/compras").get_data(as_text=True)
        self.assertIn("Pedidos de compra", compras)
        self.assertNotIn("<b>Cotações</b>", compras)  # almoxarife só vê os pedidos


class TestAssistente(BaseAlmox):
    def setUp(self):
        super().setUp()
        self.app.config["IA_LIGADA"] = True

    def test_responde_com_ferramentas_e_permissao(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Escada da portaria", "Ana", previsao=hoje() - timedelta(days=3))
            db.session.add(Lancamento(tipo="receber", descricao="Fatura OS 1", valor=Decimal("4800"),
                                      vencimento=hoje() + timedelta(days=3)))
            db.session.commit()
            oid, numero = o.id, o.numero
        respostas = [usa("buscar_os", {"situacao": "atrasada"}),
                     texto(f"A [OS {numero}](/os/{oid}) está atrasada **3 dias**.\n- veja <script>x</script>")]
        h = self.cliente_http("um@x.com")
        with mock.patch.object(correspondencia, "chamar", side_effect=respostas) as chamar:
            r = h.post("/assistente/perguntar", json={"pergunta": "Quais OS estão atrasadas?"},
                       headers={"X-CSRF": h.token}).get_json()
        self.assertTrue(r["ok"])
        self.assertEqual(r["ferramentas"], ["buscar_os"])
        self.assertIn(f'<a href="/os/{oid}">OS {numero}</a>', r["html"])
        self.assertIn("<b>3 dias</b>", r["html"])
        self.assertIn("&lt;script&gt;", r["html"])  # nada de HTML vindo da IA
        resultado = chamar.call_args_list[1].args[1][-1]["content"][0]
        self.assertEqual(resultado["type"], "tool_result")
        self.assertIn("Escada da portaria", resultado["content"])
        nomes = {t["name"] for t in chamar.call_args_list[0].kwargs["tools"]}
        self.assertIn("financeiro", nomes)
        # almoxarife não recebe a ferramenta do financeiro e não consegue rodá-la
        self.usuario("almoxarife", "alm@x.com")
        a = self.cliente_http("alm@x.com")
        with mock.patch.object(correspondencia, "chamar",
                               side_effect=[usa("financeiro", {"tipo": "receber"}), texto("Sem acesso.")]) as chamar:
            a.post("/assistente/perguntar", json={"pergunta": "Quanto tenho a receber?"}, headers={"X-CSRF": a.token})
        nomes = {t["name"] for t in chamar.call_args_list[0].kwargs["tools"]}
        self.assertNotIn("financeiro", nomes)
        self.assertIn("estoque", nomes)
        bloqueio = chamar.call_args_list[1].args[1][-1]["content"][0]
        self.assertTrue(bloqueio["is_error"])
        self.assertIn("sem permissão", bloqueio["content"])

    def test_ferramentas_devolvem_dados(self):
        with usar_empresa(self.e1):
            p = self.material(estoque=Decimal(3), estoque_minimo=Decimal(10), custo_medio=Decimal(12))
            o = almox.nova_os("Portão", "Ana")
            db.session.commit()
            u = Usuario.query.filter_by(email="um@x.com").one()
            e = assistente.estoque(u, "cantoneira", so_abaixo_minimo=True)
            self.assertEqual((e[0]["saldo"], e[0]["minimo"], e[0]["link"]), (3.0, 10.0, f"/produtos/{p.id}"))
            d = assistente.detalhe_os(u, o.numero)
            self.assertEqual(d["link_custos"], f"/os/{o.id}/orcamento")
            self.assertIn("erro", assistente.detalhe_os(u, 9999))
            self.assertIn("os_abertas", assistente.resumo_geral(u))
            self.assertIn("taxa_aprovacao_pct", assistente.propostas(u))
            self.assertIn("resumo_geral", assistente.financeiro(u, "pagar", "vencidas"))

    def test_tela(self):
        h = self.cliente_http("um@x.com")
        html = h.get("/assistente").get_data(as_text=True)
        self.assertIn("Quais OS estão atrasadas?", html)
        self.assertIn("/static/assistente.js", html)
        self.assertNotIn("style=", html)
        with mock.patch.object(correspondencia, "chamar", side_effect=correspondencia.ErroIA("Sem conexão com a IA.")):
            r = h.post("/assistente/perguntar", json={"pergunta": "oi"}, headers={"X-CSRF": h.token})
        self.assertEqual((r.status_code, r.get_json()["mensagem"]), (400, "Sem conexão com a IA."))
