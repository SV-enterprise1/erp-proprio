"""Saúde do sistema (erro guardado e avisado, página de erro, checagem das telas, rotinas) e a importação das OS
antigas (histórico) para o orçamento por kg e o DRE."""
import io
import os
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from openpyxl import Workbook

from erp.models import Cliente, ErroSistema, OrdemServico, OSCusto, db
from erp.services import almox, avisos, compras, dre_mensal, orcamento_rapido, painel_dono, saude
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox

TOKEN = "t" * 32


class TestSaude(BaseAlmox):
    def test_erro_guardado_avisado_e_resolvido(self):
        h = self.cliente_http("um@x.com")
        with mock.patch.object(painel_dono, "montar", side_effect=ZeroDivisionError("divisão por zero")), \
                mock.patch.object(avisos, "avisar") as avisar:
            for _ in range(2):
                with self.assertRaises(ZeroDivisionError):
                    h.get("/dono")
        with usar_empresa(self.e1):
            e = ErroSistema.query.one()
            self.assertEqual((e.rota, e.tipo, e.vezes, e.empresa_id), ("/dono", "ZeroDivisionError", 2, self.e1))
            self.assertIn("painel.py", e.detalhe)
        self.assertEqual(avisar.call_args.args[0], "erro_sistema")
        html = h.get("/config/saude").get_data(as_text=True)
        self.assertIn("ZeroDivisionError", html)
        self.assertNotIn("style=", html)
        h.post("/config/saude", data={"_csrf": h.token, "acao": "resolver", "erro": e.id})
        with usar_empresa(self.e1):
            self.assertTrue(db.session.get(ErroSistema, e.id).resolvido)
        # no servidor (sem propagar), a pessoa vê a página amigável
        self.app.config["PROPAGATE_EXCEPTIONS"] = False
        with mock.patch.object(painel_dono, "montar", side_effect=RuntimeError("x")):
            r = h.get("/dono")
        self.assertEqual(r.status_code, 500)
        self.assertIn("Algo deu errado", r.get_data(as_text=True))
        self.usuario("financeiro", "fin@x.com")
        self.assertNotEqual(self.cliente_http("fin@x.com").get("/config/saude").status_code, 200)

    def test_checagem_e_rotinas(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Escada", "Ana")
            from erp.models import Fornecedor
            f = Fornecedor(nome="Aços")
            db.session.add(f)
            db.session.flush()
            compras.nova(f, os=o)
            db.session.commit()
        self.app.config["ROTINAS_TOKEN"] = TOKEN
        anon = self.app.test_client()
        cab = {"X-Rotinas-Token": TOKEN}
        self.assertEqual(anon.post("/rotinas/checagem").status_code, 404)
        with mock.patch.dict(os.environ, {"RENDER_GIT_COMMIT": "abc123def"}):
            self.assertEqual(anon.post("/rotinas/versao", headers=cab).get_json()["commit"], "abc123def")
            r = anon.post("/rotinas/checagem", headers=cab).get_json()
        self.assertTrue(r["ok"], r["falhas"])
        self.assertGreater(r["total"], 25)
        # uma tela quebrada aparece na checagem
        with mock.patch.object(painel_dono, "montar", side_effect=KeyError("x")), mock.patch.object(avisos, "avisar"):
            r = anon.post("/rotinas/checagem", headers=cab).get_json()
        self.assertFalse(r["ok"])
        self.assertEqual({x["url"] for x in r["falhas"]}, {"/dono"})  # uma vez por empresa
        anon.post("/rotinas/executar", headers=cab)
        html = self.cliente_http("um@x.com").get("/config/saude").get_data(as_text=True)
        self.assertIn("/dono", html)
        self.assertIn("Nenhum aviso de rotina agora.", html)


def planilha(linhas):
    wb = Workbook()
    ws = wb.active
    ws.append(["Nº da OS", "Serviço", "Cliente", "Abertura", "Encerramento", "Valor faturado", "Peso do aço (kg)",
               "Custo de material", "Horas trabalhadas", "Custo de mão de obra"])
    for l in linhas:
        ws.append(l)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


class TestHistorico(BaseAlmox):
    def test_importa_os_antigas(self):
        passado = (hoje().replace(day=1) - timedelta(days=1)).replace(day=10)
        linhas = [[1001, "Escada marinheiro com gaiola", "Construtora Alfa", "02/03/2025", "28/03/2025", "14.800,00", 520,
                   "5.900,00", 96, "3.100,00"],
                  ["", "Escada marinheiro simples", "Padaria Bom Pão", None, passado, 6000, 300, None, None, None],
                  [1003, "Portão de correr", "Construtora Alfa", "10/04/2025", "05/04/2025", 3000, None, None, None, None]]
        h = self.cliente_http("um@x.com")
        self.assertIn("OS antigas", h.get("/importar?tipo=os").get_data(as_text=True))
        r = h.post("/importar/os", data={"_csrf": h.token, "acao": "conferir",
                                         "arquivo": (io.BytesIO(planilha(linhas)), "historico.xlsx")},
                   content_type="multipart/form-data").get_data(as_text=True)
        self.assertIn("abertura está depois do encerramento", r)
        linhas[2][3] = "01/04/2025"
        r = h.post("/importar/os", data={"_csrf": h.token, "acao": "importar",
                                         "arquivo": (io.BytesIO(planilha(linhas)), "historico.xlsx")},
                   content_type="multipart/form-data").get_data(as_text=True)
        self.assertIn("3 novo(s) e 0 atualizado(s) gravados", r)
        with usar_empresa(self.e1):
            oss = OrdemServico.query.filter_by(importada=True).order_by(OrdemServico.numero).all()
            self.assertEqual(len(oss), 3)
            o = next(x for x in oss if x.numero == 1001)
            self.assertEqual((o.status, o.valor_venda, o.peso_historico, o.cliente.nome),
                             ("encerrada", Decimal("14800.00"), Decimal("520.0"), "Construtora Alfa"))
            self.assertEqual(Cliente.query.count(), 2)
            mo = OSCusto.query.filter_by(os_id=o.id, grupo="mao_de_obra").one()
            self.assertEqual(mo.quantidade, Decimal("96.000"))
            self.assertLess(abs(mo.valor_unitario * mo.quantidade - Decimal(3100)), Decimal("0.01"))  # R$/hora arredondado
            # orçamento por kg já usa o histórico
            hist = orcamento_rapido.historico()
            self.assertEqual(sorted(l["preco_kg"] for l in hist), [Decimal("20.00"), Decimal("28.46")])
            est = orcamento_rapido.estimar("Escada marinheiro 6 m", Decimal(400))
            self.assertEqual(est["base"], "parecidas")
            # DRE do mês passado tem a receita
            col = dre_mensal.calcular(3)["colunas"][-2]
            self.assertEqual(col["receita_os"], Decimal("6000.00"))
            # a próxima OS do sistema continua depois do maior número
            self.assertGreater(almox.nova_os("Nova", "Ana").numero, 1003)
            db.session.rollback()
            real = almox.nova_os("OS de verdade", "Ana")
            db.session.commit()
            num_real = real.numero
        r = h.post("/importar/os", data={"_csrf": h.token, "acao": "conferir", "arquivo": (io.BytesIO(planilha(
            [[num_real, "x", "", None, "01/01/2025", 100, None, None, None, None]])), "h.xlsx")},
            content_type="multipart/form-data").get_data(as_text=True)
        self.assertIn(f"Já existe a OS {num_real} feita no sistema", r)
        self.assertIn("histórico importado", h.get(f"/os/{o.id}").get_data(as_text=True))
