"""Rastreabilidade (certificado da usina na saída, na OS e no data book) e máquinas/instrumentos (preventiva,
calibração, parado, conta a pagar, aviso)."""
import io
from datetime import timedelta
from decimal import Decimal

from fpdf import FPDF
from pypdf import PdfReader

from erp.models import CertificadoMaterial, Equipamento, Lancamento, MovimentoEstoque, db
from erp.services import almox, manutencao
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def pdf_certificado():
    p = FPDF()
    p.add_page()
    p.set_font("Helvetica", "", 12)
    p.cell(0, 10, "MILL CERTIFICATE - HEAT 4F2291")
    return bytes(p.output())


class TestRastreio(BaseAlmox):
    def test_certificado_saida_os_e_databook(self):
        with usar_empresa(self.e1):
            p = self.material(custo_medio=Decimal(10))
            outro = self.material(nome="Chapa", descricao_tecnica="CHAPA 1/4", formato="plano", custo_medio=Decimal(5))
            for x in (p, outro):
                almox.estoque.movimentar(x, Decimal(100), "cadastro", custo=Decimal(10))
            o = almox.nova_os("Escada", "Ana")
            db.session.commit()
            pid, outro_id, oid, onum = p.id, outro.id, o.id, o.numero
        h = self.cliente_http("um@x.com")
        r = h.post("/estoque/certificados/", data={"_csrf": h.token, "produto_id": pid, "corrida": "4F2291",
                                                   "norma": "ASTM A36", "usina": "Gerdau", "nota": "12345",
                                                   "arquivo": (io.BytesIO(pdf_certificado()), "cert.pdf")},
                   content_type="multipart/form-data")
        with usar_empresa(self.e1):
            c = CertificadoMaterial.query.one()
            cid = c.id
        self.assertTrue(r.headers["Location"].endswith(f"/estoque/certificados/{cid}"))
        form = h.get(f"/almoxarifado/saida?produto={pid}&os={oid}").get_data(as_text=True)
        self.assertIn("4F2291 · ASTM A36", form)
        h.post("/almoxarifado/saida", data={"_csrf": h.token, "produto": pid, "os": oid, "tipo": "retirada",
                                            "quantidade": "12", "quem": "João", "certificado_id": cid})
        h.post("/almoxarifado/saida", data={"_csrf": h.token, "produto": outro_id, "os": oid, "tipo": "retirada",
                                            "quantidade": "2", "quem": "João"})
        with usar_empresa(self.e1):
            self.assertEqual(MovimentoEstoque.query.filter_by(certificado_id=cid).one().quantidade, Decimal(-12))
        q = h.get(f"/os/{oid}/qualidade").get_data(as_text=True)
        self.assertIn("4F2291", q)
        self.assertIn("Sem certificado ligado: Chapa", q)
        self.assertNotIn("style=", q)
        ver = h.get(f"/estoque/certificados/{cid}").get_data(as_text=True)
        self.assertIn(f"OS {onum}", ver)
        self.assertIn("12 M pela saída", ver.replace("12,000", "12").replace("12,0", "12"))
        pdf = h.get(f"/os/{oid}/databook.pdf").data
        leitor = PdfReader(io.BytesIO(pdf))
        texto = "".join(pg.extract_text() for pg in leitor.pages)
        self.assertIn("4F2291", texto)
        self.assertIn("MILL CERTIFICATE", texto)  # o PDF da usina foi anexado no fim
        # ligar à mão (outra OS) e busca
        with usar_empresa(self.e1):
            o2 = almox.nova_os("Portão", "Ana")
            db.session.commit()
            n2 = o2.numero
        h.post(f"/estoque/certificados/{cid}", data={"_csrf": h.token, "os_numero": n2})
        self.assertIn(f"OS {n2}", h.get(f"/estoque/certificados/{cid}").get_data(as_text=True))
        self.assertIn("4F2291", h.get("/estoque/certificados/?q=a36").get_data(as_text=True))
        self.assertEqual(h.get(f"/estoque/certificados/{cid}/arquivo").data[:4], b"%PDF")
        self.usuario("vendedor", "vend@x.com")
        self.assertEqual(self.cliente_http("vend@x.com").get("/estoque/certificados/").status_code, 403)


class TestManutencao(BaseAlmox):
    def test_calibracao_preventiva_e_avisos(self):
        h = self.cliente_http("um@x.com")
        h.post("/maquinas/", data={"_csrf": h.token, "tipo": "instrumento", "nome": "Paquímetro 150 mm",
                                   "codigo": "PQ-01", "periodicidade_dias": "365"})
        h.post("/maquinas/", data={"_csrf": h.token, "tipo": "maquina", "nome": "Máquina de solda MIG",
                                   "periodicidade_dias": "90"})
        with usar_empresa(self.e1):
            paq = Equipamento.query.filter_by(codigo="PQ-01").one()
            mig = Equipamento.query.filter_by(tipo="maquina").one()
            self.assertEqual(manutencao.situacao(paq)["situacao"], "vencido")  # periodicidade sem registro
            pid, mid = paq.id, mig.id
        # calibração aprovada com custo lançado no financeiro
        h.post(f"/maquinas/{pid}", data={"_csrf": h.token, "acao": "registro", "tipo": "calibracao",
                                         "data": hoje().isoformat(), "resultado": "aprovado", "custo": "180,00",
                                         "responsavel": "Lab Metrologia", "certificado_numero": "C-778", "lancar": "1"})
        # preventiva da MIG há 100 dias (venceu)
        h.post(f"/maquinas/{mid}", data={"_csrf": h.token, "acao": "registro", "tipo": "preventiva",
                                         "data": (hoje() - timedelta(days=100)).isoformat(), "descricao": "Troca do bico"})
        with usar_empresa(self.e1):
            s = manutencao.situacao(db.session.get(Equipamento, pid))
            self.assertEqual((s["situacao"], s["proxima"]), ("ok", hoje() + timedelta(days=365)))
            l = Lancamento.query.filter_by(categoria="Manutenção").one()
            self.assertEqual((l.tipo, l.valor), ("pagar", Decimal("180.00")))
            self.assertEqual([x["e"].id for x in manutencao.instrumentos_validos()], [pid])
            self.assertEqual(manutencao.situacao(db.session.get(Equipamento, mid))["situacao"], "vencido")
            titulo, texto = manutencao.texto_aviso()
            self.assertIn("1 vencido", titulo)
            self.assertIn("Máquina de solda MIG venceu", texto)
        html = h.get("/maquinas/").get_data(as_text=True)
        self.assertIn("Máquina de solda MIG", html)
        self.assertNotIn("style=", html)
        self.assertIn("1 a resolver", h.get("/secao/producao").get_data(as_text=True))
        ver = h.get(f"/maquinas/{pid}").get_data(as_text=True)
        self.assertIn("C-778", ver)
        self.assertNotIn("style=", ver)
        # reprovado na calibração: fica parado e sai do data book
        h.post(f"/maquinas/{pid}", data={"_csrf": h.token, "acao": "registro", "tipo": "calibracao",
                                         "data": hoje().isoformat(), "resultado": "reprovado"})
        with usar_empresa(self.e1):
            self.assertTrue(db.session.get(Equipamento, pid).parado)
            self.assertEqual(manutencao.instrumentos_validos(), [])
        # calibração em máquina não pode; quem é só financeiro não entra
        r = h.post(f"/maquinas/{mid}", data={"_csrf": h.token, "acao": "registro", "tipo": "calibracao",
                                             "resultado": "aprovado"}, follow_redirects=True)
        self.assertIn("Calibração é para instrumento", r.get_data(as_text=True))
        self.usuario("financeiro", "fin@x.com")  # só consulta
        f = self.cliente_http("fin@x.com")
        self.assertEqual(f.get("/maquinas/").status_code, 200)
        self.assertEqual(f.post("/maquinas/", data={"_csrf": f.token, "tipo": "maquina", "nome": "x"}).status_code, 403)
        self.usuario("vendedor", "vend@x.com")
        self.assertEqual(self.cliente_http("vend@x.com").get("/maquinas/").status_code, 403)
