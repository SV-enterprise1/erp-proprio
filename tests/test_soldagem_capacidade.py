"""Soldagem (EPS, RQS com continuidade, solda na OS só por soldador qualificado, data book) e capacidade da oficina
(capacidade da equipe menos ausências, fila por entrega, OS que vão atrasar, prazo de obra nova)."""
import io
from datetime import timedelta
from decimal import Decimal

from pypdf import PdfReader

from erp.models import (AlocacaoEquipe, Colaborador, Empresa, OSCusto, OSOrcamentoItem, QualificacaoSoldador,
                        SoldaOS, db)
from erp.services import almox, capacidade, soldagem
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestSoldagem(BaseAlmox):
    def test_continuidade_e_validade(self):
        with usar_empresa(self.e1):
            c = Colaborador(nome="João Soldador")
            db.session.add(c)
            db.session.flush()
            d = hoje()
            q = soldagem.registrar_qualificacao(c, {"processo": "SMAW", "numero": "RQS-01"}, d - timedelta(days=200))
            # 6 meses sem soldar: venceu
            self.assertIsNone(soldagem.valida_em(c.id, "SMAW", d))
            self.assertIsNotNone(soldagem.valida_em(c.id, "SMAW", d - timedelta(days=100)))
            # uma solda registrada dentro da validade renova a continuidade
            o = almox.nova_os("Estrutura metálica", "Ana")
            soldagem.registrar_solda(o, c.id, "SMAW", "J-01", d - timedelta(days=100))
            self.assertEqual(soldagem.valida_em(c.id, "SMAW", d), q)
            self.assertEqual(soldagem.situacao(q, d)["situacao"], "ok")
            # data limite do certificado manda mesmo com continuidade
            q.valido_ate = d - timedelta(days=1)
            self.assertIsNone(soldagem.valida_em(c.id, "SMAW", d))
            self.assertEqual(soldagem.alertas(d)[0]["c"], c)
            self.assertTrue(soldagem.alertas(d)[0]["grave"])
            # processo sem qualificação: não deixa registrar
            with self.assertRaises(soldagem.ErroSoldagem):
                soldagem.registrar_solda(o, c.id, "GTAW", "J-02", d)
            with self.assertRaises(soldagem.ErroSoldagem):
                soldagem.registrar_solda(o, c.id, "SMAW", "J-03", d)  # vencida hoje

    def test_telas_e_data_book(self):
        with usar_empresa(self.e1):
            c = Colaborador(nome="Maria Solda", sinete="MS-7")
            db.session.add(c)
            o = almox.nova_os("Escada marinheiro", "Ana")
            db.session.commit()
            cid, oid = c.id, o.id
        h = self.cliente_http("um@x.com")
        h.post("/soldagem", data={"_csrf": h.token, "acao": "eps", "codigo": "EPS-001", "processo": "GMAW",
                                  "norma": "AWS D1.1", "material": "ASTM A36", "consumivel": "ER70S-6"})
        with usar_empresa(self.e1):
            from erp.models import ProcedimentoSolda
            eps = ProcedimentoSolda.query.one()
            eid = eps.id
        pdf = io.BytesIO()
        from fpdf import FPDF
        p = FPDF()
        p.add_page()
        pdf.write(bytes(p.output()))
        h.post("/soldagem", data={"_csrf": h.token, "acao": "qualificacao", "colaborador": cid, "procedimento": eid,
                                  "numero": "RQS-77", "realizado_em": (hoje() - timedelta(days=10)).isoformat(),
                                  "continuidade_meses": "6", "documento": (io.BytesIO(pdf.getvalue()), "rqs.pdf")},
               content_type="multipart/form-data")
        tela = h.get("/soldagem").get_data(as_text=True)
        self.assertIn("RQS-77", tela)
        self.assertIn("GMAW", tela)
        self.assertNotIn("style=", tela)
        qual = h.get(f"/os/{oid}/qualidade").get_data(as_text=True)
        self.assertIn("Maria Solda (MS-7)", qual)
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "solda", "junta": "Base da escada",
                                              "soldador": cid, "procedimento": eid, "data_solda": hoje().isoformat()})
        with usar_empresa(self.e1):
            s = SoldaOS.query.one()
            self.assertEqual(s.processo, "GMAW")  # veio da EPS
            self.assertEqual(s.qualificacao.numero, "RQS-77")
        self.assertIn("Base da escada", h.get(f"/os/{oid}/qualidade").get_data(as_text=True))
        r = h.get(f"/os/{oid}/databook.pdf")
        leitor = PdfReader(io.BytesIO(r.data))
        texto = "".join(pg.extract_text() for pg in leitor.pages)
        self.assertIn("Soldagem", texto)
        self.assertIn("RQS-77", texto)
        self.assertIn("EPS-001", texto)
        self.assertGreaterEqual(len(leitor.pages), 3)  # o certificado do soldador vai anexo
        # soldador de outra empresa não entra
        with usar_empresa(self.e2):
            outro = Colaborador(nome="Fulano")
            db.session.add(outro)
            db.session.commit()
            outro_id = outro.id
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "solda", "junta": "J-9", "soldador": outro_id,
                                              "processo": "GMAW"})
        with usar_empresa(self.e1):
            self.assertEqual(SoldaOS.query.count(), 1)

    def test_aviso_de_segunda(self):
        with usar_empresa(self.e1):
            c = Colaborador(nome="Zé")
            db.session.add(c)
            db.session.flush()
            db.session.add(QualificacaoSoldador(colaborador_id=c.id, processo="FCAW",
                                                realizado_em=hoje() - timedelta(days=170), continuidade_meses=6))
            db.session.commit()
            titulo, texto = soldagem.texto_aviso()
            self.assertIn("Soldadores", titulo)
            self.assertIn("Zé", texto)


class TestCapacidade(BaseAlmox):
    def _os(self, desc, horas, previsao, feitas=0):
        o = almox.nova_os(desc, "Ana")
        o.previsao = previsao
        db.session.add(OSOrcamentoItem(os_id=o.id, grupo="mao_de_obra", descricao="Soldador", quantidade=horas,
                                       valor_unitario=50))
        if feitas:
            db.session.add(OSCusto(os_id=o.id, grupo="mao_de_obra", data=hoje(), descricao="horas",
                                   quantidade=feitas, valor_unitario=50))
        db.session.flush()
        return o

    def test_fila_atraso_e_obra_nova(self):
        segunda = hoje() - timedelta(days=hoje().weekday())
        d = segunda  # simula a partir de uma segunda-feira
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            e.horas_pessoa_semana = Decimal(40)
            a, b = Colaborador(nome="A"), Colaborador(nome="B")
            fora = Colaborador(nome="Escritório", na_producao=False)
            db.session.add_all([a, b, fora])
            db.session.flush()
            # B de férias a semana que vem inteira: 40 h a menos
            for i in range(5):
                db.session.add(AlocacaoEquipe(data=segunda + timedelta(days=7 + i), colaborador_id=b.id, local="Férias"))
            o1 = self._os("Mezanino", 100, d + timedelta(days=30), feitas=20)  # faltam 80
            o2 = self._os("Portão", 60, d + timedelta(days=8))  # entrega antes: vai primeiro
            self._os("Sem horas", 0, d + timedelta(days=3))
            db.session.query(OSOrcamentoItem).filter(OSOrcamentoItem.quantidade == 0).delete()
            db.session.commit()
            r = capacidade.montar(e, d, nova_horas=Decimal(100))
            self.assertEqual(r["capacidade_semana"], 80)
            self.assertEqual([x["os"].id for x in r["fila"]], [o2.id, o1.id])
            self.assertEqual(r["semanas"][1]["capacidade"], 40)  # férias
            # semana 1: 60 h do portão + 20 do mezanino; semana 2 (40 h): mais 40; semana 3: últimas 20
            self.assertEqual(r["fila"][0]["termino"], d + timedelta(days=3))
            self.assertEqual(r["fila"][1]["termino"], d + timedelta(days=15))
            self.assertFalse(r["vao_atrasar"])
            self.assertEqual(len(r["sem_horas"]), 1)
            # obra nova de 100 h: no fim da fila (sobram 60 h na semana 3, 40 na 4)
            self.assertEqual(r["nova"]["fim_fila"], d + timedelta(days=21 + 2))
            # apertando a entrega do mezanino, ela passa a atrasar
            o1.previsao = d + timedelta(days=9)
            r = capacidade.montar(e, d)
            self.assertEqual([x["os"].id for x in r["vao_atrasar"]], [o1.id])
            self.assertEqual(r["vao_atrasar"][0]["atraso"], 6)
            titulo, texto = capacidade.texto_aviso(d)
            self.assertIn("1 OS devem atrasar", titulo)

    def test_tela_e_configuracao(self):
        with usar_empresa(self.e1):
            c = Colaborador(nome="Carlos")
            db.session.add(c)
            self._os("Cobertura", 30, hoje() + timedelta(days=20))
            db.session.commit()
            cid = c.id
        h = self.cliente_http("um@x.com")
        h.post("/os/capacidade", data={"_csrf": h.token, "acao": "config", "horas_pessoa": "35",
                                       "na_producao": [str(cid)]})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(Empresa, self.e1).horas_pessoa_semana, 35)
        tela = h.get("/os/capacidade?horas=20").get_data(as_text=True)
        self.assertIn("35 h/semana", tela)
        self.assertIn("Cobertura", tela)
        self.assertIn("fim da fila", tela)
        self.assertNotIn("style=", tela)
        self.assertIn("Ainda não há OS encerradas", h.get("/os/capacidade?kg=500").get_data(as_text=True))
        # o cronograma usa a capacidade da equipe quando não informada
        self.assertIn("de 35 h", h.get("/os/cronograma").get_data(as_text=True))
        # sem ninguém na produção
        h.post("/os/capacidade", data={"_csrf": h.token, "acao": "config", "horas_pessoa": ""})
        self.assertIn("Falta a equipe", h.get("/os/capacidade").get_data(as_text=True))
        self.assertEqual(h.post("/os/capacidade", data={"_csrf": h.token, "acao": "config",
                                                       "horas_pessoa": "200"}).status_code, 302)
        with usar_empresa(self.e1):
            self.assertIsNone(db.session.get(Empresa, self.e1).horas_pessoa_semana)

    def test_horas_por_kg(self):
        with usar_empresa(self.e1):
            for i, (kg, h) in enumerate([(100, 50), (200, 100), (300, 150)]):
                o = self._os(f"Obra {i}", h, None, feitas=h)
                o.peso_historico = kg
                almox.encerrar(o, "Ana")
            db.session.commit()
            taxa, n = capacidade.horas_por_kg()
            self.assertEqual(n, 3)
            self.assertEqual(taxa, Decimal("0.5"))

