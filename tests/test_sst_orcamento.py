"""Segurança do trabalho (EPI com assinatura, trocas, treinamentos com validade, ficha PDF, aviso) e orçamento
rápido por kg (histórico das OS encerradas e peso estimado pela IA simulada)."""
import base64
import io
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

from erp.models import Colaborador, EpiEntrega, OrdemServico, Treinamento, db
from erp.services import almox, correspondencia, orcamento_rapido, sst
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def assinatura():
    img = Image.new("RGBA", (900, 300), (0, 0, 0, 0))
    ImageDraw.Draw(img).line([(50, 150), (400, 100), (800, 200)], fill=(10, 42, 107, 255), width=6)
    b = io.BytesIO()
    img.save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


class TestSST(BaseAlmox):
    def test_epi_treinamento_ficha_e_painel(self):
        h = self.cliente_http("um@x.com")
        r = h.post("/seguranca/", data={"_csrf": h.token, "nome": "Carlos Soldador", "setor": "Solda"})
        with usar_empresa(self.e1):
            c = Colaborador.query.filter_by(nome="Carlos Soldador").one()
        self.assertTrue(r.headers["Location"].endswith(f"/seguranca/colaborador/{c.id}"))
        # sem assinatura não registra
        r = h.post(f"/seguranca/colaborador/{c.id}", data={"_csrf": h.token, "acao": "epi", "item": "Luva de vaqueta",
                                                          "assinatura": ""}, follow_redirects=True)
        self.assertIn("Assine no quadro", r.get_data(as_text=True))
        antiga = (hoje() - timedelta(days=40)).isoformat()
        h.post(f"/seguranca/colaborador/{c.id}", data={"_csrf": h.token, "acao": "epi", "item": "Luva de vaqueta",
                                                      "ca": "12345", "quantidade": "2", "troca_dias": "30",
                                                      "entregue_em": antiga, "motivo": "entrega",
                                                      "assinatura": assinatura()})
        h.post(f"/seguranca/colaborador/{c.id}", data={"_csrf": h.token, "acao": "treinamento",
                                                      "nome": "NR-35 Trabalho em altura", "validade_meses": "24",
                                                      "realizado_em": (hoje() - timedelta(days=720)).isoformat(),
                                                      "certificado": (io.BytesIO(b"%PDF-1.4 x"), "nr35.pdf")},
               content_type="multipart/form-data")
        with usar_empresa(self.e1):
            self.assertEqual(EpiEntrega.query.one().quantidade, 2)
            t = Treinamento.query.one()
            self.assertEqual(t.arquivo_nome, "nr35.pdf")
            p = sst.painel()
            textos = " ".join(a["texto"] for a in p["alertas"])
            self.assertIn("Luva de vaqueta: troca atrasada", textos)
            self.assertIn("NR-35 Trabalho em altura: vence", textos)
            self.assertEqual(sst.vence_em(SimpleNamespace(realizado_em=date(2024, 2, 29), validade_meses=12)),
                             date(2025, 2, 28))
        html = h.get(f"/seguranca/colaborador/{c.id}").get_data(as_text=True)
        self.assertIn("troca atrasada desde", html)
        self.assertNotIn("style=", html)
        self.assertIn("2 a resolver", h.get("/secao/producao").get_data(as_text=True))
        pdf = h.get(f"/seguranca/colaborador/{c.id}/ficha.pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF"))
        self.assertEqual(h.get(f"/seguranca/treinamento/{t.id}/certificado").data, b"%PDF-1.4 x")
        # aviso de segunda
        with usar_empresa(self.e1):
            titulo, texto = sst.texto_aviso()
            self.assertIn("Segurança:", titulo)
            self.assertIn("Carlos Soldador", texto)
        # quem é só financeiro não entra
        self.usuario("financeiro", "fin@x.com")
        self.assertEqual(self.cliente_http("fin@x.com").get("/seguranca/").status_code, 403)
        # almoxarife entrega EPI, mas não registra treinamento
        self.usuario("almoxarife", "alm@x.com")
        a = self.cliente_http("alm@x.com")
        self.assertEqual(a.get(f"/seguranca/colaborador/{c.id}").status_code, 200)
        self.assertEqual(a.post(f"/seguranca/colaborador/{c.id}", data={"_csrf": a.token, "acao": "treinamento",
                                                                        "nome": "x", "realizado_em": "2026-01-01"}).status_code, 403)


def resposta_ia(dados):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(dados))], stop_reason="end_turn")


class TestOrcamentoRapido(BaseAlmox):
    def os_encerrada(self, descricao, metros, venda):
        p = self.material(nome=f"Cantoneira {descricao}", peso_unitario=Decimal("2"), custo_medio=Decimal("10"))
        almox.estoque.movimentar(p, Decimal(1000), "cadastro", custo=Decimal("10"))
        o = almox.nova_os(descricao, "Ana")
        almox.retirar(o, p, Decimal(metros), "João", "Ana")
        o.valor_venda = Decimal(venda)
        almox.encerrar(o, "Ana")
        db.session.flush()
        return o

    def test_preco_por_kg_e_ia(self):
        with usar_empresa(self.e1):
            self.os_encerrada("Escada marinheiro com gaiola", 50, 3000)   # 100 kg → R$ 30/kg
            self.os_encerrada("Escada marinheiro simples", 100, 5000)     # 200 kg → R$ 25/kg
            self.os_encerrada("Portão de correr", 50, 2000)               # 100 kg → R$ 20/kg
            db.session.commit()
            hist = orcamento_rapido.historico()
            self.assertEqual(sorted(l["preco_kg"] for l in hist), [Decimal("20.00"), Decimal("25.00"), Decimal("30.00")])
            r = orcamento_rapido.estimar("Escada marinheiro 6 m", Decimal(150))
            self.assertEqual((r["base"], r["n"]), ("parecidas", 2))
            self.assertEqual(r["preco_kg"], Decimal("27.50"))
            self.assertEqual(r["preco"], Decimal("4125.00"))
        h = self.cliente_http("um@x.com")
        html = h.post("/os/orcamento-rapido", data={"_csrf": h.token, "descricao": "Escada marinheiro 6 m",
                                                     "peso": "150", "acao": "calcular"}).get_data(as_text=True)
        self.assertIn("R$ 4.125,00", html)
        self.assertIn("OS parecidas", html)
        self.assertNotIn("style=", html)
        self.app.config["IA_LIGADA"] = True
        ia = resposta_ia({"peso_kg": 180.4, "premissas": ["degraus a cada 30 cm"],
                          "itens": [{"descricao": "Montante cantoneira 2\"", "quantidade": 12, "unidade": "m", "peso_kg": 58}]})
        with mock.patch.object(correspondencia, "chamar", return_value=ia) as chamar:
            html = h.post("/os/orcamento-rapido", data={"_csrf": h.token, "descricao": "Escada marinheiro 6 m com gaiola",
                                                         "acao": "ia"}).get_data(as_text=True)
        self.assertIn("Peso estimado pela IA: 180,4", html)
        self.assertIn("degraus a cada 30 cm", html)
        self.assertEqual(chamar.call_args.kwargs["output_config"]["format"]["type"], "json_schema")
        r = h.post("/os/orcamento-rapido", data={"_csrf": h.token, "descricao": "x", "peso": "abc"})
        self.assertIn("Peso inválido", r.get_data(as_text=True))

    def test_sem_historico(self):
        h = self.cliente_http("um@x.com")
        html = h.post("/os/orcamento-rapido", data={"_csrf": h.token, "descricao": "Portão", "peso": "100"}).get_data(as_text=True)
        self.assertIn("Ainda não há OS encerradas", html)
