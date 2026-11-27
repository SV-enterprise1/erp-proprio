"""Leitura do projeto do cliente com IA (simulada): levantamento, ligação ao cadastro, metros/kg/m² e peso,
correções, orçamento, plano de corte, cotação e tela."""
import io
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from erp.models import Cotacao, OSAnexo, OSProjeto, OSProjetoItem, db
from erp.services import almox, anexos, correspondencia, projeto_ia as svc
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


def item(pos, desc, qtd, un="PC", comp=None, larg=None, kg=None, etapa="estrutura", esp=""):
    return {"posicao": pos, "descricao": desc, "especificacao": esp, "quantidade": qtd, "unidade": un,
            "comprimento_mm": comp, "largura_mm": larg, "peso_kg": kg, "etapa": etapa, "observacao": ""}


LEVANTAMENTO = {
    "resumo": "Mezanino 4 x 6 m a +3,00 m, piso de chapa xadrez.",
    "itens": [item("P1", "TUBO QUADRADO 100 X 100 #11", 6, comp=3000, kg=162, esp="ASTM A36"),
              item("V1", "PERFIL W 200 X 15", 2, comp=6000, kg=180),
              item("V2", "PERFIL W 150 X 13", 3, comp=4000, kg=156),
              item("CH2", "CHAPA XADREZ 1/8", 7, comp=3000, larg=1200, kg=667.8),
              item("PF", "PARAFUSO SEXTAVADO 5/8 X 2 A325", 48, un="UN", etapa="fixacao")],
    "duvidas": ["Quantidade de terças V3 presumida pela planta."]}


def resposta(dados):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(dados))], stop_reason="end_turn")


class TestProjetoIA(BaseAlmox):
    def setUp(self):
        super().setUp()
        self.app.config.update(IA_LIGADA=True, IA_SINCRONO=True)

    def cadastro(self):
        tubo = self.material(nome="Tubo 100x100", descricao_tecnica="TUBO QUADRADO 100X100 #11", peso_unitario=Decimal("9"),
                             custo_medio=Decimal("50"))
        viga = self.material(nome="Viga W200", descricao_tecnica="PERFIL W 200 X 15", unidade="KG",
                             comprimento_padrao=Decimal(12), peso_unitario=Decimal(15), custo_medio=Decimal("8"))
        xadrez = self.material(nome="Chapa xadrez 1/8", descricao_tecnica="CHAPA XADREZ 1/8 1200X3000",
                               unidade="M2", formato="plano", comprimento_padrao=Decimal(3), largura_padrao=Decimal("1.2"),
                               peso_unitario=Decimal("26.5"))
        parafuso = self.material(nome="Parafuso 5/8x2", descricao_tecnica="PARAFUSO SEXTAVADO 5/8 X 2 A325", unidade="UN",
                                 tipo="consumivel", formato="", comprimento_padrao=None, peso_unitario=None)
        db.session.commit()
        return tubo, viga, xadrez, parafuso

    def ler(self, o, dados=LEVANTAMENTO):
        with mock.patch.object(correspondencia, "chamar", return_value=resposta(dados)) as chamada, \
                mock.patch.object(correspondencia, "sugerir_com_ia", return_value={}):
            p = svc.enviar(o, "estrutura.pdf", b"%PDF-1.4 desenho", "Ana")
            db.session.commit()
        return p, chamada

    def test_levantamento_quantidades_e_peso(self):
        with usar_empresa(self.e1):
            tubo, viga, xadrez, parafuso = self.cadastro()
            o = almox.nova_os("Mezanino", "Ana")
            p, chamada = self.ler(o)
            self.assertTrue(chamada.call_args.kwargs["transmitir"])  # resposta longa: recebida aos poucos
            self.assertEqual(chamada.call_args.args[1][0]["content"][0]["type"], "document")
            self.assertEqual((p.ia_situacao, p.resumo[:8]), ("", "Mezanino"))
            self.assertIn("terças V3", p.duvidas)
            status = {x.posicao: x.status for x in p.itens}
            self.assertEqual(status, {"P1": "ligado", "V1": "ligado", "V2": "pendente", "CH2": "ligado", "PF": "ligado"})
            r = svc.resumo(p)
            por = {t["p"].id: t for t in r["produtos"]}
            self.assertEqual(por[tubo.id]["qtd"], Decimal(18))  # 6 × 3 m
            self.assertEqual(por[viga.id]["qtd"], Decimal(180))  # 2 × 6 m × 15 kg/m (estoque em kg)
            self.assertEqual(por[xadrez.id]["qtd"], Decimal("25.2"))  # 7 × 3,0 × 1,2 m²
            self.assertEqual(por[parafuso.id]["qtd"], Decimal(48))
            self.assertEqual(por[tubo.id]["texto_corte"], "3000mm x 6")
            # peso: pelo cadastro (162 + 180 + 667,8) + o informado da linha pendente (156)
            self.assertEqual(r["peso"], Decimal("1165.800"))
            self.assertEqual(r["sem_peso"], 1)  # parafusos
            self.assertEqual(r["custo"], Decimal("2340.00"))  # 18 × 50 + 180 × 8
            self.assertEqual(OSAnexo.query.filter_by(os_id=o.id).one().nome, "estrutura.pdf")

    def test_correcoes_orcamento_e_cotacao(self):
        with usar_empresa(self.e1):
            tubo, viga, xadrez, parafuso = self.cadastro()
            almox.estoque.movimentar(tubo, 6, "cadastro", custo=Decimal(50))
            o = almox.nova_os("Mezanino", "Ana")
            p, _ = self.ler(o)
            p1 = next(x for x in p.itens if x.posicao == "P1")
            from werkzeug.datastructures import MultiDict
            svc.editar(p, p1, MultiDict({f"quantidade_{p1.id}": "8", f"comprimento_mm_{p1.id}": "3.000"}))
            self.assertEqual((p1.quantidade, p1.comprimento_mm), (Decimal(8), Decimal(3000)))  # "3.000" = 3000 mm
            with self.assertRaises(svc.ErroProjeto):
                svc.editar(p, p1, MultiDict({f"quantidade_{p1.id}": "-1"}))
            v2 = next(x for x in p.itens if x.posicao == "V2")
            svc.ligar(p, v2, viga)  # a pessoa aceita a W 200 no lugar (exemplo)
            db.session.commit()
            novas, atualizadas = svc.para_orcamento(p, "Ana")
            db.session.commit()
            self.assertEqual((novas, atualizadas), (4, 0))
            linhas = {i.produto_id: i for i in o.orcamento}
            self.assertEqual(linhas[tubo.id].quantidade, Decimal(24))  # 8 × 3 m
            self.assertEqual(linhas[viga.id].quantidade, Decimal(360))  # 180 + 3 × 4 m × 15
            self.assertEqual(linhas[tubo.id].valor_unitario, Decimal(50))
            p1.quantidade = Decimal(10)
            self.assertEqual(svc.para_orcamento(p, "Ana"), (0, 4))  # de novo: atualiza, não duplica
            self.assertEqual(linhas[tubo.id].quantidade, Decimal(30))
            c = svc.para_cotacao(p, "Ana", descontar_estoque=True)
            db.session.commit()
            itens = {i.produto_id: i.quantidade for i in c.itens}
            self.assertEqual(itens[tubo.id], Decimal(24))  # 30 m − 6 m em estoque
            self.assertEqual(len(c.linhas), 5)
            self.assertIn("projeto", c.lista_nome)

    def test_arquivos_e_erros(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Galpão", "Ana")
            with self.assertRaises(svc.ErroProjeto):
                svc.enviar(o, "galpao.dwg", b"AC1027", "Ana")
            with mock.patch.object(correspondencia, "chamar", return_value=resposta({**LEVANTAMENTO, "itens": []})):
                p = svc.enviar(o, "capa.pdf", b"%PDF-1.4", "Ana")
                db.session.commit()
            self.assertTrue(p.ia_situacao.startswith("erro: A IA não achou materiais"))
            # o anexo apagado não quebra a leitura
            self.usuario("supervisor", "sup@x.com")
            from erp.models import Usuario
            sup = Usuario.query.filter_by(email="sup@x.com").one()
            anexos.excluir(o, p.anexo, sup)
            db.session.commit()
            self.assertIsNone(db.session.get(OSProjeto, p.id).anexo_id)

    def test_tela_com_o_exemplo(self):
        with usar_empresa(self.e1):
            self.cadastro()
            oid = almox.nova_os("Mezanino", "Ana").id
            db.session.commit()
        h = self.cliente_http("um@x.com")
        self.assertIn("Projeto (IA)", h.get(f"/os/{oid}").get_data(as_text=True))
        html = h.get(f"/os/{oid}/projeto").get_data(as_text=True)
        self.assertIn("Testar com o projeto de exemplo", html)
        with mock.patch.object(correspondencia, "chamar", return_value=resposta(LEVANTAMENTO)) as chamada, \
                mock.patch.object(correspondencia, "sugerir_com_ia", return_value={}):
            r = h.post(f"/os/{oid}/projeto", data={"_csrf": h.token, "acao": "exemplo"}, follow_redirects=True)
        html = r.get_data(as_text=True)
        bloco = chamada.call_args.args[1][0]["content"][0]
        self.assertTrue(bloco["source"]["data"])  # o PDF de exemplo foi enviado
        for texto in ("Lista de materiais do projeto", "PERFIL W 150 X 13", "Pontos para conferir", "Plano de corte",
                      "Levar para o orçamento", "Gerar cotação de compra", "kg"):
            self.assertIn(texto, html)
        self.assertNotIn("style=", html)
        with usar_empresa(self.e1):
            pid = OSProjeto.query.one().id
        r = h.post(f"/os/{oid}/projeto", data={"_csrf": h.token, "projeto_id": pid, "acao": "cotacao",
                                               "descontar": "1"}, follow_redirects=True)
        self.assertIn("Cotação #", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            self.assertEqual(Cotacao.query.count(), 1)
            v2 = OSProjetoItem.query.filter_by(posicao="V2").one()
            vid = v2.id
        h.post(f"/os/{oid}/projeto", data={"_csrf": h.token, "projeto_id": pid, "acao": f"ignorar-{vid}"})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(OSProjetoItem, vid).status, "ignorado")
        r = h.post(f"/os/{oid}/projeto", data={"_csrf": h.token, "projeto_id": pid, "acao": "orcamento"},
                   follow_redirects=True)
        self.assertIn("Orçamento da OS", r.get_data(as_text=True))
        # financeiro não lê projeto
        self.usuario("financeiro", "fin@x.com")
        f = self.cliente_http("fin@x.com")
        self.assertNotEqual(f.get(f"/os/{oid}/projeto").status_code, 200)

    def test_exemplo_existe(self):
        with open(svc.EXEMPLO, "rb") as f:
            self.assertTrue(f.read(5) == b"%PDF-")
