"""Previsão de caixa (saldo, entradas, saídas, despesas fixas estimadas, aviso de aperto) e o portal do fornecedor
no pedido de compra (prazo, XML da nota, certificado da usina, atraso)."""
import io
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from erp import amostras
from erp.models import (CertificadoMaterial, Compra, ContaBancaria, Empresa, Fornecedor, Lancamento, NotaEntrada,
                        db)
from erp.services import almox, avisos, compras, portal_fornecedor, previsao_caixa, webpush
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestPrevisaoCaixa(BaseAlmox):
    def test_semanas_aperto_e_tela(self):
        d = hoje()
        with usar_empresa(self.e1):
            db.session.add(ContaBancaria(nome="Itaú", saldo=Decimal(5000), saldo_em=d - timedelta(days=2)))
            db.session.add_all([
                # pago depois do extrato: sai do saldo
                Lancamento(tipo="pagar", descricao="Frete", valor=Decimal(200), vencimento=d, pago_em=d,
                           valor_pago=Decimal(200)),
                Lancamento(tipo="pagar", descricao="Aço", valor=Decimal(9000), vencimento=d + timedelta(days=15)),
                Lancamento(tipo="receber", descricao="OS 7", valor=Decimal(3000), vencimento=d + timedelta(days=22)),
                Lancamento(tipo="receber", descricao="OS 3 atrasada", valor=Decimal(1000), vencimento=d - timedelta(days=9)),
            ])
            # salário dos 3 últimos meses: entra como despesa fixa estimada
            for n in (1, 2, 3):
                m = previsao_caixa._mes_ant(d, n)
                db.session.add(Lancamento(tipo="pagar", descricao="Folha", categoria="Salários e pró-labore",
                                          valor=Decimal(4000), vencimento=m.replace(day=5), pago_em=m.replace(day=5)))
            f = Fornecedor(nome="Aços Sul")
            db.session.add(f)
            db.session.flush()
            c = compras.nova(f)
            compras.incluir(c, self.material(), Decimal(10))
            c.itens[0].preco = Decimal(100)
            c.status, c.condicao, c.previsao = "enviada", "30", d + timedelta(days=3)
            db.session.commit()
            e = db.session.get(Empresa, self.e1)
            saldo, origem, _ = previsao_caixa.saldo_inicial(e)
            self.assertEqual(saldo, Decimal("4800.00"))
            self.assertIn("1 conta(s) bancária(s)", origem)
            r = previsao_caixa.calcular(e)
            tipos = {x["tipo"] for s in r["semanas"] for x in s["entradas"] + s["saidas"]}
            self.assertTrue({"pagar", "receber", "vencida", "compra", "fixa"} <= tipos)
            fixas = [x for s in r["semanas"] for x in s["saidas"] if x["tipo"] == "fixa"]
            self.assertTrue(all(x["valor"] == Decimal("4000.00") for x in fixas))
            self.assertIsNotNone(r["primeiro_ruim"])  # o aço de 9 mil deixa o caixa negativo
            self.assertLess(r["menor"]["final"], 0)
            self.assertTrue(any("Cobrar" in s["texto"] for s in r["sugestoes"]))
            sem_vencidas = previsao_caixa.calcular(e, vencidas=False)
            self.assertFalse(any(x["tipo"] == "vencida" for s in sem_vencidas["semanas"] for x in s["entradas"]))
            titulo, texto = previsao_caixa.texto_aviso()
            self.assertIn("Caixa negativo", titulo)
        h = self.cliente_http("um@x.com")
        html = h.get("/financeiro/previsao").get_data(as_text=True)
        self.assertIn("o caixa fica negativo", html)
        self.assertNotIn("style=", html)
        h.post("/financeiro/previsao", data={"_csrf": h.token, "minimo": "2.000,00"})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(Empresa, self.e1).caixa_minimo, Decimal("2000.00"))
        self.usuario("almoxarife", "alm@x.com")
        self.assertNotEqual(self.cliente_http("alm@x.com").get("/financeiro/previsao").status_code, 200)

    def test_saldo_informado(self):
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            self.assertIn("não informado", previsao_caixa.saldo_inicial(e)[1])
        h = self.cliente_http("um@x.com")
        h.post("/financeiro/previsao", data={"_csrf": h.token, "saldo": "12.500,00"})
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            self.assertEqual(previsao_caixa.saldo_inicial(e)[0], Decimal("12500.00"))
            self.assertEqual(previsao_caixa.texto_aviso(), ("", ""))


class TestPortalFornecedor(BaseAlmox):
    def preparar(self):
        with usar_empresa(self.e1):
            self.configurar(cnpj="11444777000161")
            f = Fornecedor(nome="Aços Exemplo", documento="11222333000181", telefone="(19) 3333-4444")
            db.session.add(f)
            db.session.flush()
            p = self.material()
            o = almox.nova_os("Galpão", "Ana")
            c = compras.nova(f, os=o)
            compras.incluir(c, p, Decimal(60))
            c.itens[0].preco = Decimal("8.5")
            c.status, c.previsao = "enviada", hoje() + timedelta(days=5)
            db.session.commit()
            return c.id, o.id, c.itens[0].id

    def test_prazo_nota_certificado_e_atraso(self):
        cid, oid, item_id = self.preparar()
        h = self.cliente_http("um@x.com")
        r = h.post(f"/compras/{cid}", data={"_csrf": h.token, "acao": "link"})
        self.assertTrue(r.headers["Location"].startswith("https://wa.me/551933334444?text="))
        with usar_empresa(self.e1):
            token = db.session.get(Compra, cid).token
        anon = self.app.test_client()
        pag = anon.get(f"/pedido/{token}").get_data(as_text=True)
        self.assertIn("Pedido de compra #", pag)
        self.assertIn("CANTONEIRA", pag)
        self.assertNotIn("style=", pag)
        self.assertEqual(anon.get("/pedido/token-que-nao-existe-123456").status_code, 404)
        tok = lambda: anon.get(f"/pedido/{token}").get_data(as_text=True).split('name="_csrf" value="')[1].split('"')[0]  # noqa: E731
        # confirma o prazo 3 dias depois do pedido: avisa compras e vai pro diário da OS
        nova = hoje() + timedelta(days=8)
        with mock.patch.object(avisos, "avisar") as avisar:
            anon.post(f"/pedido/{token}", data={"_csrf": tok(), "acao": "prazo", "data": nova.isoformat(),
                                                "obs": "Laminação atrasou"})
        self.assertIn("(depois do pedido)", avisar.call_args.args[1])
        # nota de outro CNPJ é recusada; a certa entra em Notas de fornecedores
        errada = amostras.xml_nfe(77, [("1", "BARRA", "72162100", "KG", "60", "8.50", "0")],
                                  emitente=("99888777000166", "OUTRA"))
        r = anon.post(f"/pedido/{token}", data={"_csrf": tok(), "acao": "nota",
                                                "xml": (io.BytesIO(errada.encode()), "nota.xml")},
                      content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("outro CNPJ", r.get_data(as_text=True))
        certa = amostras.xml_nfe(1501, [("1", "BARRA L 1X1/8 A36", "72162100", "KG", "60", "8.50", "0")])
        anon.post(f"/pedido/{token}", data={"_csrf": tok(), "acao": "nota",
                                            "xml": (io.BytesIO(certa.encode()), "nota.xml")},
                  content_type="multipart/form-data")
        anon.post(f"/pedido/{token}", data={"_csrf": tok(), "acao": "certificado", "item": item_id, "corrida": "H-9921",
                                            "norma": "ASTM A36", "arquivo": (io.BytesIO(b"%PDF-1.4 cert"), "cert.pdf")},
                  content_type="multipart/form-data")
        with usar_empresa(self.e1):
            c = db.session.get(Compra, cid)
            self.assertEqual(c.prazo_confirmado, nova)
            self.assertEqual(c.fornecedor_obs, "Laminação atrasou")
            self.assertEqual(NotaEntrada.query.one().compra_id, cid)
            self.assertEqual(c.nota, "1501")
            cert = CertificadoMaterial.query.one()
            self.assertEqual((cert.corrida, cert.compra_id, cert.nota), ("H-9921", cid, "1501"))
            diario = " ".join(ev.texto for ev in c.os.eventos)
            self.assertIn("confirmou a entrega", diario)
            self.assertIn("certificado da corrida H-9921", diario)
            self.assertEqual(portal_fornecedor.atrasados(), [])
            self.assertEqual(portal_fornecedor.atrasados(nova + timedelta(days=1)), [c])
        tela = h.get(f"/compras/{cid}").get_data(as_text=True)
        self.assertIn("confirmada pelo fornecedor", tela)
        self.assertIn("H-9921", tela)
        self.assertNotIn("style=", tela)
        # passou do prazo: aparece como atrasado na OS e na lista
        with usar_empresa(self.e1):
            c = db.session.get(Compra, cid)
            c.prazo_confirmado = hoje() - timedelta(days=2)
            db.session.commit()
        self.assertIn("atrasado desde", h.get(f"/os/{oid}").get_data(as_text=True))
        self.assertIn(f"/compras/{cid}", h.get("/compras/?status=atrasada").get_data(as_text=True))
