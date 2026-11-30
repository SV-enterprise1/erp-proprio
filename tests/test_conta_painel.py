"""Conta a pagar pela foto (linha digitável conferida pelos dígitos, IA simulada, parcelas, repetida) e o painel do
dono."""
import io
import json
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from erp.models import DocumentoConta, Empresa, Fornecedor, Lancamento, db
from erp.services import almox, correspondencia, ler_conta
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def linha_boleto(vencimento, valor, banco="341", livre="1091234567890123456789012"):
    fator = (vencimento - ler_conta.BASE_NOVA).days + 1000
    b = f"{banco}9{fator:04d}{int(valor * 100):010d}{livre}"
    dv = ler_conta._mod11_boleto(b)
    c1 = f"{banco}9{livre[0:5]}"
    c2, c3 = livre[5:15], livre[15:25]
    return (c1 + str(ler_conta._mod10(c1)) + c2 + str(ler_conta._mod10(c2)) + c3 + str(ler_conta._mod10(c3))
            + str(dv) + f"{fator:04d}{int(valor * 100):010d}")


def linha_arrecadacao(valor):
    corpo = f"816{0}{int(valor * 100):011d}" + "0001" + "2026112" + "9" * 18  # 44 com o DV na 4ª posição
    corpo = corpo[:44]
    sem_dv = corpo[:3] + corpo[4:]
    corpo = corpo[:3] + str(ler_conta._mod10(sem_dv)) + corpo[4:]
    return "".join(corpo[i:i + 11] + str(ler_conta._mod10(corpo[i:i + 11])) for i in range(0, 44, 11))


def foto():
    b = io.BytesIO()
    Image.new("RGB", (60, 40), (250, 250, 250)).save(b, "PNG")
    return b.getvalue()


def resposta(d):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(d))], stop_reason="end_turn")


class TestLinhaDigitavel(BaseAlmox):
    def test_boleto_e_arrecadacao(self):
        venc = date(2026, 12, 10)
        linha = linha_boleto(venc, Decimal("1234.56"))
        self.assertEqual(len(linha), 47)
        r = ler_conta.ler_linha(linha, hoje_=date(2026, 11, 30))
        self.assertEqual((r["valor"], r["vencimento"], r["tipo"]), (Decimal("1234.56"), venc, "boleto"))
        errada = linha[:20] + str((int(linha[20]) + 1) % 10) + linha[21:]
        self.assertIsNone(ler_conta.ler_linha(errada))
        # o fator de vencimento antigo (antes de 2025) continua valendo para boleto antigo
        self.assertEqual(ler_conta.vencimento_do_fator(1000, hoje_=date(2000, 7, 1)), date(2000, 7, 3))
        self.assertEqual(ler_conta.vencimento_do_fator(1000, hoje_=date(2025, 3, 1)), date(2025, 2, 22))
        a = ler_conta.ler_linha(linha_arrecadacao(Decimal("389.90")))
        self.assertEqual((a["tipo"], a["valor"]), ("arrecadacao", Decimal("389.90")))


class TestContaPelaFoto(BaseAlmox):
    def setUp(self):
        super().setUp()
        self.app.config["IA_LIGADA"] = True

    def test_le_confere_lanca_e_avisa_repetida(self):
        venc = hoje() + timedelta(days=12)
        linha = linha_boleto(venc, Decimal("980.00"))
        lido = {"tipo": "boleto", "fornecedor_nome": "Aços Sul Ltda", "fornecedor_cnpj": "11.222.333/0001-81",
                "descricao": "Aço - NF 5521", "numero_documento": "5521", "emissao": hoje().isoformat(),
                "linha_digitavel": " ".join([linha[:10], linha[10:21], linha[21:32], linha[32], linha[33:]]),
                "parcelas": [{"vencimento": "2026-01-01", "valor": 98.0}],  # a IA errou: a linha corrige
                "valor_total": 98.0, "categoria": "Compra de mercadoria", "observacao": ""}
        h = self.cliente_http("um@x.com")
        with mock.patch.object(correspondencia, "chamar", return_value=resposta(lido)) as chamar:
            r = h.post("/financeiro/ler-conta", data={"_csrf": h.token, "arquivos": (io.BytesIO(foto()), "boleto.png")},
                       content_type="multipart/form-data")
        self.assertEqual(chamar.call_args.args[1][0]["content"][0]["type"], "image")
        with usar_empresa(self.e1):
            doc = DocumentoConta.query.one()
            d = ler_conta.dados(doc)
            self.assertTrue(d["linha_conferida"])
            self.assertEqual(d["parcelas"], [{"vencimento": venc.isoformat(), "valor": 980.0}])
            did = doc.id
        self.assertTrue(r.headers["Location"].endswith(f"/financeiro/ler-conta/{did}"))
        tela = h.get(f"/financeiro/ler-conta/{did}").get_data(as_text=True)
        self.assertIn("código de barras conferido", tela)
        self.assertIn('value="980', tela)
        self.assertNotIn("style=", tela)
        form = {"_csrf": h.token, "acao": "lancar", "fornecedor_nome": "Aços Sul Ltda", "fornecedor_cnpj": "11222333000181",
                "categoria": "Compra de mercadoria", "descricao": "Aço - NF 5521", "linha_digitavel": linha,
                "vencimento_1": venc.isoformat(), "valor_1": "980,00"}
        h.post(f"/financeiro/ler-conta/{did}", data=form)
        with usar_empresa(self.e1):
            l = Lancamento.query.one()
            self.assertEqual((l.tipo, l.valor, l.vencimento, l.documento, l.documento_conta_id),
                             ("pagar", Decimal("980.00"), venc, linha, did))
            self.assertEqual(Fornecedor.query.one().documento, "11222333000181")
        self.assertIn("📎", h.get("/financeiro/?tipo=pagar").get_data(as_text=True))
        self.assertEqual(h.get(f"/financeiro/ler-conta/{did}/arquivo").mimetype, "image/png")
        # o mesmo boleto de novo: avisa que parece repetido
        with usar_empresa(self.e1):
            doc2 = ler_conta.receber_arquivo("boleto2.png", foto())
            db.session.commit()
            did2 = doc2.id
        r = h.post(f"/financeiro/ler-conta/{did2}", data=form, follow_redirects=True)
        self.assertIn("já foi lançada", r.get_data(as_text=True))
        h.post(f"/financeiro/ler-conta/{did2}", data={**form, "confirmar_duplicada": "1"})
        with usar_empresa(self.e1):
            self.assertEqual(Lancamento.query.count(), 2)

    def test_nota_com_parcelas_e_erro_de_leitura(self):
        h = self.cliente_http("um@x.com")
        with mock.patch.object(correspondencia, "chamar", side_effect=correspondencia.ErroIA("Sem conexão com a IA.")):
            h.post("/financeiro/ler-conta", data={"_csrf": h.token, "arquivos": (io.BytesIO(b"%PDF-1.4 x"), "nota.pdf")},
                   content_type="multipart/form-data")
        with usar_empresa(self.e1):
            doc = DocumentoConta.query.one()
            self.assertEqual((doc.status, doc.erro), ("erro", "Sem conexão com a IA."))
        self.assertIn("não leu", h.get("/financeiro/ler-conta").get_data(as_text=True))
        h.post(f"/financeiro/ler-conta/{doc.id}", data={
            "_csrf": h.token, "acao": "lancar", "fornecedor_nome": "Tintas Brasil", "categoria": "Outros",
            "descricao": "Tinta - NF 77", "vencimento_1": (hoje() + timedelta(days=30)).isoformat(), "valor_1": "500",
            "vencimento_2": (hoje() + timedelta(days=60)).isoformat(), "valor_2": "500"})
        with usar_empresa(self.e1):
            self.assertEqual(sorted(l.parcela for l in Lancamento.query.all()), ["1/2", "2/2"])
        r = h.post("/financeiro/ler-conta", data={"_csrf": h.token, "arquivos": (io.BytesIO(b"x"), "planilha.xlsx")},
                   content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("envie foto", r.get_data(as_text=True))


class TestPainelDono(BaseAlmox):
    def test_painel_metas_e_permissao(self):
        with usar_empresa(self.e1):
            almox.nova_os("Portão", "Ana", previsao=hoje() - timedelta(days=3))
            db.session.add(Lancamento(tipo="receber", descricao="OS antiga", valor=Decimal(1500),
                                      vencimento=hoje() - timedelta(days=10)))
            db.session.commit()
        h = self.cliente_http("um@x.com")
        self.assertIn("/dono", h.get("/painel").get_data(as_text=True))
        h.post("/dono", data={"_csrf": h.token, "meta": "50.000,00", "meta_margem": "35"})
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            self.assertEqual((e.meta_faturamento, e.meta_margem), (Decimal("50000.00"), Decimal("35.00")))
        html = h.get("/dono").get_data(as_text=True)
        for t in ("Meta do mês: R$ 50.000,00", "A receber vencido: R$ 1.500,00", "1 atrasada(s)", "Últimos 6 meses",
                  "Caixa hoje"):
            self.assertIn(t, html)
        self.assertNotIn("style=", html)
        self.usuario("almoxarife", "alm@x.com")
        self.assertEqual(self.cliente_http("alm@x.com").get("/dono").status_code, 302)
