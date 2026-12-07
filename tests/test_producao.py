"""Desenhos com revisão (obsoleto carimbado, aviso com peças cortadas) e peças da OS por etapa."""
import io

from fpdf import FPDF
from pypdf import PdfReader

from erp.models import AvancoPeca, Colaborador, DesenhoOS, OSEvento, PecaOS, db
from erp.services import almox, producao
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


def pdf(texto="desenho"):
    p = FPDF()
    p.add_page()
    p.set_font("Helvetica", size=12)
    p.cell(0, 10, texto)
    return bytes(p.output())


class TestProducao(BaseAlmox):
    def test_pecas_e_etapas(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Mezanino", "Ana")
            db.session.flush()
            n, a, erros = producao.adicionar_pecas(
                o, "Marca;Descrição;Qtd;Peso;Desenho\nV1; Viga W200; 4; 160; de-101\nP1\tPilar\t2\t54,5\tDE-102\n;sem marca;1",
                ["corte", "solda", "pintura"])
            self.assertEqual((n, a), (2, 0))
            self.assertEqual(len(erros), 1)
            v1 = PecaOS.query.filter_by(marca="V1").one()
            self.assertEqual((v1.quantidade, v1.desenho, v1.lista()), (4, "DE-101", ["corte", "solda", "pintura"]))
            with self.assertRaises(producao.ErroProducao):  # solda antes do corte
                producao.avancar(v1, "solda", 1)
            with self.assertRaises(producao.ErroProducao):  # etapa que a peça não tem
                producao.avancar(v1, "montagem", 1)
            producao.avancar(v1, "corte", 3)
            with self.assertRaises(producao.ErroProducao):
                producao.avancar(v1, "corte", 2)  # passaria de 4
            producao.avancar(v1, "solda", 3)
            with self.assertRaises(producao.ErroProducao):
                producao.avancar(v1, "corte", -1)  # ficaria abaixo da solda
            s = producao.situacao(o)
            self.assertTrue(s["por_peso"])
            # V1: 640 kg, (3+3+0)/4/3 = 50%; P1: 109 kg, 0% -> 640*0.5/749 = 42%
            self.assertEqual(s["pct"], 42)
            self.assertEqual(s["etapas"]["corte"], 64)
            # reimportar atualiza sem perder o andamento; não aceita quantidade menor que o feito
            n, a, erros = producao.adicionar_pecas(o, "V1; Viga W200 6m; 2", ["corte"])
            self.assertTrue(erros)
            n, a, erros = producao.adicionar_pecas(o, "V1; Viga W200 6m; 5", ["corte"])
            self.assertEqual((n, a, erros), (0, 1, []))
            self.assertEqual(producao.feito(v1)["corte"], 3)
            with self.assertRaises(producao.ErroProducao):
                producao.remover_peca(v1)
            producao.remover_peca(PecaOS.query.filter_by(marca="P1").one())
            db.session.commit()
            self.assertEqual(PecaOS.query.count(), 1)

    def test_desenho_revisao_obsoleta(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Escada", "Ana")
            db.session.flush()
            producao.adicionar_pecas(o, "E1; Escada; 1; ; DE-1", list(producao.ETAPAS))
            d0, ant = producao.enviar_desenho(o, {"codigo": "de-1", "revisao": "0", "titulo": "Escada"},
                                              ("de1.pdf", pdf()), "Ana")
            self.assertIsNone(ant)
            with self.assertRaises(producao.ErroProducao):  # mesma revisão
                producao.enviar_desenho(o, {"codigo": "DE-1", "revisao": "0"}, ("x.pdf", pdf()))
            with self.assertRaises(producao.ErroProducao):  # revisão nova sem dizer o que mudou
                producao.enviar_desenho(o, {"codigo": "DE-1", "revisao": "1"}, ("x.pdf", pdf()))
            with self.assertRaises(producao.ErroProducao):
                producao.enviar_desenho(o, {"codigo": "DE-2", "revisao": "0"}, ("x.exe", b"MZ"))
            e1 = PecaOS.query.one()
            producao.avancar(e1, "corte", 1)
            db.session.flush()
            d1, ant = producao.enviar_desenho(o, {"codigo": "DE-1", "revisao": "1", "motivo": "furo 22 mm"},
                                              ("de1b.pdf", pdf()), "Ana")
            self.assertEqual(ant.id, d0.id)
            self.assertFalse(d0.vigente)
            self.assertTrue(OSEvento.query.filter(OSEvento.texto.contains("Já cortadas: E1")).first())
            conteudo, mime, nome = producao.arquivo_para_baixar(d0)
            self.assertTrue(nome.startswith("OBSOLETO_"))
            self.assertIn("OBSOLETO", PdfReader(io.BytesIO(conteudo)).pages[0].extract_text())
            self.assertEqual(producao.arquivo_para_baixar(d1)[0], d1.arquivo)
            s = producao.situacao(o)
            self.assertTrue(s["linhas"][0]["revisar"])
            db.session.commit()

    def test_telas_e_permissoes(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Portão", "Ana")
            c = Colaborador(nome="Zé Solda")
            db.session.add(c)
            db.session.commit()
            oid, cid = o.id, c.id
            self.usuario("financeiro", "fin@x.com")
        h = self.cliente_http("um@x.com")
        h.post(f"/os/{oid}/pecas", data={"_csrf": h.token, "acao": "adicionar", "lista": "G1; Folha; 2; 80; DE-9",
                                         "etapas": ["corte", "solda"]})
        h.post(f"/os/{oid}/desenhos", data={"_csrf": h.token, "codigo": "DE-9", "revisao": "A",
                                            "arquivo": (io.BytesIO(pdf()), "de9.pdf")},
               content_type="multipart/form-data")
        with usar_empresa(self.e1):
            pid = PecaOS.query.one().id
            did = DesenhoOS.query.one().id
        h.post(f"/os/{oid}/pecas", data={"_csrf": h.token, "acao": "avancar", "peca": pid, "etapa": "corte",
                                         "quantidade": "2", "colaborador": cid})
        with usar_empresa(self.e1):
            self.assertEqual(AvancoPeca.query.one().colaborador.nome, "Zé Solda")
        for url in (f"/os/{oid}/pecas", f"/os/{oid}/desenhos", "/oficina", f"/os/{oid}"):
            r = h.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertNotIn("style=", r.get_data(as_text=True))
        self.assertIn("50%", h.get("/oficina").get_data(as_text=True))
        self.assertEqual(h.get(f"/desenho/{did}").status_code, 200)
        # financeiro só olha
        f = self.cliente_http("fin@x.com", "senha12345")
        self.assertEqual(f.get(f"/os/{oid}/pecas").status_code, 200)
        self.assertEqual(f.post(f"/os/{oid}/pecas", data={"_csrf": f.token, "acao": "avancar", "peca": pid,
                                                           "etapa": "solda", "quantidade": "1"}).status_code, 403)
        # outra empresa não vê
        d = self.cliente_http("dois@x.com")
        self.assertEqual(d.get(f"/os/{oid}/pecas").status_code, 404)
        self.assertEqual(d.get(f"/desenho/{did}").status_code, 404)
        self.assertNotIn("Portão", d.get("/oficina").get_data(as_text=True))
