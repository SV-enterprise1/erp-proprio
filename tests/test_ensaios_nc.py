"""Ensaios das soldas (END) e não conformidade (RNC): abertura automática pela inspeção e pelo ensaio reprovado,
reensaio, regras para fechar, cobrança da vencida, permissões e o data book."""
import io
from datetime import timedelta

from pypdf import PdfReader

from erp.models import (AvisoEnviado, Colaborador, EnsaioSolda, InspecaoItem, NaoConformidade, SoldaOS, Usuario,
                        db)
from erp.services import almox, ensaios, nc, qualidade, soldagem
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestEnsaiosNC(BaseAlmox):
    def _os_com_solda(self):
        with usar_empresa(self.e1):
            c = Colaborador(nome="Maria Solda", sinete="MS-7")
            db.session.add(c)
            db.session.flush()
            soldagem.registrar_qualificacao(c, {"processo": "SMAW", "numero": "RQS-01"}, hoje() - timedelta(days=10))
            o = almox.nova_os("Escada marinheiro", "Ana")
            soldagem.registrar_solda(o, c.id, "SMAW", "J-01 base", hoje() - timedelta(days=2))
            db.session.commit()
            return o.id, SoldaOS.query.one().id

    def test_ensaio_reprovado_abre_rnc_e_reensaio(self):
        oid, sid = self._os_com_solda()
        with usar_empresa(self.e1):
            from erp.models import OrdemServico
            o = db.session.get(OrdemServico, oid)
            base = {"solda": sid, "metodo": "US", "inspetor": "Carlos N2"}
            with self.assertRaises(ensaios.ErroEnsaio):  # reprovado sem defeito
                ensaios.registrar(o, dict(base, resultado="reprovado"), hoje())
            with self.assertRaises(ensaios.ErroEnsaio):  # no futuro
                ensaios.registrar(o, dict(base, resultado="aprovado"), hoje() + timedelta(days=1))
            with self.assertRaises(ensaios.ErroEnsaio):  # antes da solda
                ensaios.registrar(o, dict(base, resultado="aprovado"), hoje() - timedelta(days=5))
            r = ensaios.registrar(o, dict(base, resultado="reprovado", defeito="falta de fusão 12 mm"), hoje(), autor="Ana")
            x = NaoConformidade.query.one()
            self.assertEqual((x.origem, x.ensaio_id, x.gravidade, x.os_id), ("ensaio", r.id, "alta", oid))
            self.assertEqual(ensaios.da_os(o)["reparos"], 1)
            ok = ensaios.registrar(o, dict(base, resultado="aprovado"), hoje())
            self.assertEqual(ok.reensaio_de, r.id)
            self.assertEqual(ensaios.da_os(o)["reparos"], 0)
            self.assertEqual(NaoConformidade.query.count(), 1)
            db.session.commit()

    def test_inspecao_nc_abre_rnc_uma_vez(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Portão", "Ana")
            qualidade.iniciar(o)
            it = InspecaoItem.query.filter_by(os_id=o.id).first()
            qualidade.registrar(o, it, "nc", obs="Esquadro fora 4 mm", inspetor="Ana")
            qualidade.registrar(o, it, "nc", obs="Ainda fora", inspetor="Ana")
            x = NaoConformidade.query.one()
            self.assertEqual((x.origem, x.inspecao_item_id), ("inspecao", it.id))
            db.session.commit()

    def test_fluxo_fechar_cancelar_e_cobranca(self):
        with usar_empresa(self.e1):
            u = Usuario.query.filter_by(email="um@x.com").one()
            x = nc.abrir("Furo fora de posição", "processo", autor="Ana")
            with self.assertRaises(nc.ErroNC):
                nc.salvar(x, {"status": "em_acao"})
            nc.salvar(x, {"causa": "gabarito gasto", "acao": "trocar gabarito", "responsavel": str(u.id),
                          "custo": "350,50", "status": "em_acao"})
            self.assertEqual((x.status, str(x.custo)), ("em_acao", "350.50"))
            with self.assertRaises(nc.ErroNC):
                nc.fechar(x, True, "ok ok ok ok ok")  # falta a correção
            x.correcao = "peça refeita"
            with self.assertRaises(nc.ErroNC):
                nc.fechar(x, True, "curto")
            x.prazo = hoje() - timedelta(days=1)
            nc.fechar(x, False, "voltou a acontecer na OS seguinte")
            self.assertEqual(x.status, "em_acao")
            self.assertGreater(x.prazo, hoje())
            nc.fechar(x, True, "três obras seguintes sem o problema")
            self.assertEqual(x.status, "fechada")
            with self.assertRaises(nc.ErroNC):
                nc.salvar(x, {"descricao": "x"})
            y = nc.abrir("Aberta por engano", "cliente")
            with self.assertRaises(nc.ErroNC):
                nc.cancelar(y, "")
            nc.cancelar(y, "aberta por engano")
            self.assertEqual(y.status, "cancelada")
            z = nc.abrir("Pintura descascando", "cliente")
            z.prazo = hoje() - timedelta(days=2)
            db.session.commit()
            self.assertEqual(len(nc.rotina()), 1)
            self.assertEqual(nc.rotina(), [])  # uma vez por dia
            self.assertTrue(AvisoEnviado.query.filter_by(chave=f"nc:{z.id}:{hoje().isoformat()}").first())
            p = nc.painel(status="abertas")
            self.assertEqual([r.id for r in p["lista"]], [z.id])
            self.assertEqual(p["por_origem"], {"processo": 1, "cliente": 1})

    def test_telas_permissoes_e_data_book(self):
        oid, sid = self._os_com_solda()
        h = self.cliente_http("um@x.com")
        pdf = io.BytesIO()
        from fpdf import FPDF
        p = FPDF()
        p.add_page()
        pdf.write(bytes(p.output()))
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "ensaio", "solda": sid, "metodo": "LP",
                                              "resultado": "reprovado", "defeito": "trinca no cordão",
                                              "inspetor": "Carlos", "laudo": "LP-0042", "data_ensaio": hoje().isoformat(),
                                              "laudo_arquivo": (io.BytesIO(pdf.getvalue()), "laudo.pdf")},
               content_type="multipart/form-data")
        with usar_empresa(self.e1):
            e = EnsaioSolda.query.one()
            x = NaoConformidade.query.one()
            eid, nid = e.id, x.id
        tela = h.get(f"/os/{oid}/qualidade").get_data(as_text=True)
        self.assertIn("LP-0042", tela)
        self.assertIn("reparo", tela.lower())
        self.assertEqual(h.get(f"/qualidade/ensaio/{eid}/laudo").status_code, 200)
        for url in ("/qualidade/nc", f"/qualidade/nc/{nid}", "/qualidade/nc?status=todas"):
            r = h.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertNotIn("style=", r.get_data(as_text=True))
            self.assertIn("J-01 base", r.get_data(as_text=True))
        h.post(f"/qualidade/nc/{nid}", data={"_csrf": h.token, "acao": "salvar", "correcao": "goivagem e ressolda",
                                             "causa": "eletrodo úmido", "acao_": "", "prazo": hoje().isoformat()})
        h.post("/qualidade/nc", data={"_csrf": h.token, "titulo": "Material sem certificado", "origem": "fornecedor",
                                      "gravidade": "media", "os": oid})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(NaoConformidade, nid).correcao, "goivagem e ressolda")
            self.assertEqual(NaoConformidade.query.count(), 2)
        texto = "".join(pg.extract_text() for pg in PdfReader(io.BytesIO(h.get(f"/os/{oid}/databook.pdf").data)).pages)
        self.assertIn("Ensaios não destrutivos", texto)
        self.assertIn("LP-0042", texto)
        self.assertIn("goivagem", texto)
        self.assertGreaterEqual(texto.count("LP-0042"), 1)
        # outra empresa não vê
        h2 = self.cliente_http("dois@x.com")
        self.assertEqual(h2.get(f"/qualidade/nc/{nid}").status_code, 404)
        self.assertEqual(h2.get(f"/qualidade/ensaio/{eid}/laudo").status_code, 404)
        self.assertNotIn("J-01 base", h2.get("/qualidade/nc").get_data(as_text=True))
