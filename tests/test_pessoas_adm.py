"""Pessoas e administração: férias pela CLT, ASO, holerites e Meu espaço, documentos da empresa, ferramentas
(cautela), pacote do contador e o relatório diário de obra (RDO)."""
import base64
import io
import zipfile
from datetime import date, timedelta
from unittest import mock

from openpyxl import load_workbook
from PIL import Image
from pypdf import PdfReader

from erp.models import (AlocacaoEquipe, AvisoEnviado, Colaborador, DocumentoColaborador, DocumentoEmpresa, Empresa,
                        Ferias, Ferramenta, Lancamento, NotaServico, OSAnexo, OSCusto, RelatorioObra, Usuario, db)
from erp.services import almox, contador, documentos, pessoas, rdo
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def assinatura():
    b = io.BytesIO()
    Image.new("RGBA", (90, 30), (10, 42, 107, 255)).save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


def foto():
    b = io.BytesIO()
    Image.new("RGB", (60, 40), (120, 120, 120)).save(b, "JPEG")
    return b.getvalue()


def _segunda(d):
    return d - timedelta(days=d.weekday())


class TestFerias(BaseAlmox):
    def test_periodos_e_regras_da_clt(self):
        d = hoje()
        with usar_empresa(self.e1):
            c = Colaborador(nome="Carlos Souza", admitido_em=date(d.year - 2, d.month, 1) - timedelta(days=40))
            db.session.add(c)
            db.session.commit()
            ps = pessoas.periodos(c, d)
            self.assertEqual(len(ps), 3)  # 2 completos + o atual
            self.assertEqual(ps[-1]["situacao"], "aquisicao")
            self.assertEqual(ps[0]["situacao"], "vencida")  # o 1º período passou do concessivo sem férias
            self.assertEqual(ps[0]["saldo"], 30)
            p = ps[1]
            seg = _segunda(d) + timedelta(days=7)
            with self.assertRaises(pessoas.ErroPessoas):  # começa na sexta
                pessoas.registrar_ferias(c, p["inicio"], seg + timedelta(days=4), 10)
            with self.assertRaises(pessoas.ErroPessoas):  # menos de 5 dias
                pessoas.registrar_ferias(c, p["inicio"], seg, 4)
            with self.assertRaises(pessoas.ErroPessoas):  # 10 + 10 deixaria 10: nenhuma parte com 14 dias
                pessoas.registrar_ferias(c, p["inicio"], seg, 10)
                pessoas.registrar_ferias(c, p["inicio"], seg + timedelta(days=14), 10)
            db.session.rollback()
            with self.assertRaises(pessoas.ErroPessoas):  # o período atual ainda não completou
                pessoas.registrar_ferias(c, ps[-1]["inicio"], seg, 30)
            f, avisos = pessoas.registrar_ferias(c, p["inicio"], seg, 20, abono=10)
            self.assertTrue(any("30 dias" in a for a in avisos))  # aviso com menos de 30 dias de antecedência
            self.assertEqual(pessoas.periodos(c, d)[1]["situacao"], "quitado")
            # férias na agenda: dias úteis com local Férias (saem da capacidade)
            dias = AlocacaoEquipe.query.filter_by(colaborador_id=c.id, local="Férias").count()
            self.assertEqual(dias, sum(1 for i in range(20) if (seg + timedelta(days=i)).weekday() < 5))
            with self.assertRaises(pessoas.ErroPessoas):  # sem saldo
                pessoas.registrar_ferias(c, p["inicio"], seg + timedelta(days=28), 5)
            pessoas.cancelar_ferias(f)
            db.session.flush()
            self.assertEqual(AlocacaoEquipe.query.filter_by(colaborador_id=c.id).count(), 0)
            alerta = pessoas.painel(d)["alertas"]
            self.assertTrue(any("dobro" in a["texto"] for a in alerta))
            titulo, texto = pessoas.texto_aviso(d)
            self.assertIn("vencido", titulo)
            self.assertIn("Carlos", texto)

    def test_aso(self):
        d = hoje()
        with usar_empresa(self.e1):
            c = Colaborador(nome="Rui", admitido_em=d - timedelta(days=400))
            db.session.add(c)
            db.session.flush()
            self.assertEqual(pessoas.situacao_aso(c)["situacao"], "sem")
            pessoas.registrar_aso(c, {"tipo": "periodico", "validade_meses": "12"}, d - timedelta(days=350))
            self.assertEqual(pessoas.situacao_aso(c)["situacao"], "vencendo")
            pessoas.registrar_aso(c, {"tipo": "periodico", "validade_meses": "12", "apto": "0",
                                      "restricoes": "sem altura"}, d)
            self.assertEqual(pessoas.situacao_aso(c)["situacao"], "inapto")
            self.assertTrue(any(a["c"] == c and "inapto" in a["texto"] for a in pessoas.painel()["alertas"]))
            with self.assertRaises(pessoas.ErroPessoas):
                pessoas.registrar_aso(c, {"tipo": "periodico"}, d + timedelta(days=3))


class TestMeuEspaco(BaseAlmox):
    def _pdf(self, nomes):
        from fpdf import FPDF
        p = FPDF()
        p.set_font("Helvetica", "", 12)
        for n in nomes:
            p.add_page()
            p.cell(0, 10, f"Recibo de pagamento - Funcionario: {n} - Salario liquido")
        return bytes(p.output())

    def test_holerites_separados_e_so_o_dono_ve(self):
        with usar_empresa(self.e1):
            u = Usuario(nome="Ana Paula", email="ana@x.com", papel="vendedor", empresa_id=self.e1)
            u.definir_senha("senha12345")
            db.session.add(u)
            db.session.flush()
            ana = Colaborador(nome="Ana Paula Souza", usuario_id=u.id)
            ze = Colaborador(nome="José Lima")
            db.session.add_all([ana, ze])
            db.session.commit()
            with mock.patch("erp.services.avisos.para_usuarios", return_value=1) as push:
                r = pessoas.separar_holerites(self._pdf(["ANA PAULA SOUZA", "Jose Lima", "Fulano de Tal"]), "2026-11")
            self.assertEqual(r["enviados"], {"Ana Paula Souza": 1, "José Lima": 1})
            self.assertEqual(r["sem_dono"], [3])
            self.assertEqual(push.call_count, 1)  # só a Ana tem usuário
            db.session.commit()
            doc_ana = DocumentoColaborador.query.filter_by(colaborador_id=ana.id).one().id
            doc_ze = DocumentoColaborador.query.filter_by(colaborador_id=ze.id).one().id
        a = self.cliente_http("ana@x.com")
        tela = a.get("/eu").get_data(as_text=True)
        self.assertIn("Holerite 11/2026", tela)
        self.assertNotIn("style=", tela)
        r = a.get(f"/pessoas/documento/{doc_ana}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(PdfReader(io.BytesIO(r.data)).pages), 1)
        self.assertEqual(a.get(f"/pessoas/documento/{doc_ze}").status_code, 404)  # o do colega, não
        self.assertIn(a.get("/pessoas").status_code, (302, 403))  # nem a tela do RH
        with usar_empresa(self.e1):
            self.assertIsNotNone(db.session.get(DocumentoColaborador, doc_ana).visto_em)
        self.assertEqual(self.cliente_http("dois@x.com").get(f"/pessoas/documento/{doc_ana}").status_code, 404)
        # o RH vê tudo e as telas abrem
        h = self.cliente_http("um@x.com")
        self.assertEqual(h.get(f"/pessoas/documento/{doc_ze}").status_code, 200)
        for url in ("/pessoas", "/documentos-empresa", "/ferramentas", "/contador", "/eu"):
            r = h.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertNotIn("style=", r.get_data(as_text=True), url)


class TestDocumentosFerramentas(BaseAlmox):
    def test_documentos_da_empresa(self):
        d = hoje()
        with usar_empresa(self.e1):
            crf = documentos.salvar({"tipo": "crf_fgts", "numero": "123"}, emitido_em=d - timedelta(days=20))
            self.assertEqual(crf.vence_em, d + timedelta(days=10))  # validade padrão de 30 dias
            self.assertEqual(documentos.situacao(crf, d), "vencendo")
            novo = documentos.salvar({"tipo": "crf_fgts"}, emitido_em=d)  # renovou: o velho sai da lista
            self.assertFalse(crf.ativo)
            self.assertEqual([l["x"] for l in documentos.painel(d)["linhas"]], [novo])
            documentos.salvar({"tipo": "alvara", "nome": "Alvará 2026"}, vence_em=d - timedelta(days=1))
            titulo, texto = documentos.texto_aviso(d)
            self.assertIn("1 vencido", titulo)
            with self.assertRaises(documentos.ErroDocumento):
                documentos.salvar({"tipo": "avcb"}, emitido_em=d, vence_em=d - timedelta(days=5))
            db.session.commit()

    def test_cautela(self):
        d = hoje()
        with usar_empresa(self.e1):
            c = Colaborador(nome="Téo")
            db.session.add(c)
            db.session.flush()
            x = documentos.cadastrar_ferramenta({"nome": "Esmerilhadeira 7", "codigo": "F-01", "valor": "450,00"})
            with self.assertRaises(documentos.ErroDocumento):  # sem assinatura
                documentos.entregar(x, c, "")
            ca = documentos.entregar(x, c, assinatura(), previsao=d)
            self.assertEqual(x.situacao, "emprestada")
            with self.assertRaises(documentos.ErroDocumento):  # já está com alguém
                documentos.entregar(x, c, assinatura())
            self.assertEqual(documentos.atrasadas(d + timedelta(days=1)), [ca])
            pdf = documentos.termo_pdf(c, db.session.get(Empresa, self.e1))
            self.assertIn("Esmerilhadeira", PdfReader(io.BytesIO(pdf)).pages[0].extract_text())
            documentos.devolver(ca, "danificada", "disco trincado")
            self.assertEqual(x.situacao, "manutencao")
            with self.assertRaises(documentos.ErroDocumento):
                documentos.devolver(ca, "ok")
            db.session.commit()
            fid, cid = x.id, c.id
        # financeiro não mexe em ferramentas; almoxarife sim
        f = Usuario(nome="Fin", email="fin@x.com", papel="financeiro", empresa_id=self.e1)
        f.definir_senha("senha12345")
        db.session.add(f)
        db.session.commit()
        self.assertEqual(self.cliente_http("fin@x.com").get("/ferramentas").status_code, 403)
        h = self.cliente_http("um@x.com")
        h.post("/ferramentas", data={"_csrf": h.token, "acao": "situacao", "ferramenta": fid, "situacao": "disponivel"})
        h.post("/ferramentas", data={"_csrf": h.token, "acao": "entregar", "ferramenta": fid, "colaborador": cid,
                                     "assinatura": assinatura()})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(Ferramenta, fid).situacao, "emprestada")


class TestContador(BaseAlmox):
    def test_pacote_e_envio_no_dia_1(self):
        with usar_empresa(self.e1):
            ano, mes = 2026, 10
            db.session.add(Lancamento(tipo="pagar", descricao="Energia", valor=300, vencimento=date(ano, mes, 10),
                                      pago_em=date(ano, mes, 10)))
            db.session.add(Lancamento(tipo="pagar", descricao="Fora do mês", valor=1, vencimento=date(ano, 9, 10),
                                      pago_em=date(ano, 9, 10)))
            o = almox.nova_os("Galpão", "Ana")
            db.session.add(OSCusto(os_id=o.id, grupo="mao_de_obra", data=date(ano, mes, 5), descricao="horas",
                                   colaborador="Rui", quantidade=8, valor_unitario=50))
            from datetime import datetime
            db.session.add(NotaServico(ambiente=2, serie="900", numero_dps=1, numero="77", valor=1000,
                                       status="autorizada", xml_nfse="<NFSe>77</NFSe>",
                                       criado_em=datetime(ano, mes, 15, 12)))
            db.session.commit()
            conteudo, nome, resumo = contador.gerar(self.e1, ano, mes)
            z = zipfile.ZipFile(io.BytesIO(conteudo))
            self.assertIn("notas_emitidas/nfse/77_autorizada.xml", z.namelist())
            wb = load_workbook(io.BytesIO(z.read(f"movimento_{ano}-{mes:02d}.xlsx")))
            self.assertEqual([r[2] for r in wb["Pagas"].iter_rows(min_row=2, values_only=True)], ["Energia"])
            self.assertEqual(list(wb["Horas"].iter_rows(min_row=2, values_only=True))[0][:2], ("Rui", o.numero))
            e = db.session.get(Empresa, self.e1)
            e.contador_email, e.contador_enviar = "contador@escritorio.com", True
            db.session.commit()
            self.app.config["SMTP_HOST"] = "smtp.teste"
            with mock.patch("erp.services.correio.enviar") as enviar:
                linhas = contador.rotina(date(2026, 11, 1))
                self.assertEqual(enviar.call_count, 1)
                self.assertEqual(enviar.call_args.args[0], "contador@escritorio.com")
                self.assertEqual(enviar.call_args.args[3][0][1], "application/zip")
                self.assertIn("enviado", linhas[0])
                db.session.commit()
                self.assertEqual(contador.rotina(date(2026, 11, 2)), [])  # uma vez por mês
                self.assertEqual(contador.rotina(date(2026, 11, 10)), [])
                self.assertEqual(enviar.call_count, 1)
            self.assertEqual(AvisoEnviado.query.filter_by(chave="contador:2026-10").count(), 1)
        h = self.cliente_http("um@x.com")
        r = h.get("/contador?baixar=1&mes=2026-10")
        self.assertEqual(r.mimetype, "application/zip")


class TestRdo(BaseAlmox):
    def test_rdo_com_fotos_assinatura_e_data_book(self):
        d = hoje()
        with usar_empresa(self.e1):
            o = almox.nova_os("Cobertura do galpão", "Ana")
            c = Colaborador(nome="Rui")
            db.session.add(c)
            db.session.flush()
            db.session.add(AlocacaoEquipe(data=d, colaborador_id=c.id, os_id=o.id))
            db.session.commit()
            oid = o.id
        h = self.cliente_http("um@x.com")
        self.assertIn("Rui", h.get(f"/os/{oid}/rdo").get_data(as_text=True))  # equipe vem da agenda
        h.post(f"/os/{oid}/rdo", data={"_csrf": h.token, "dia": d.isoformat(), "clima_manha": "sol",
                                        "clima_tarde": "chuva", "atividades": "Montagem das terças do eixo 1 ao 4",
                                        "ocorrencias": "Chuva parou a montagem às 15h",
                                        "fotos": [(io.BytesIO(foto()), "obra.jpg")]},
               content_type="multipart/form-data")
        with usar_empresa(self.e1):
            r = RelatorioObra.query.one()
            self.assertEqual(r.equipe, "Rui")
            self.assertEqual(OSAnexo.query.filter_by(rdo_id=r.id).count(), 1)
            rid = r.id
        tela = h.get(f"/os/{oid}/rdo").get_data(as_text=True)
        self.assertIn("Assinatura do cliente", tela)
        self.assertNotIn("style=", tela)
        h.post(f"/os/{oid}/rdo", data={"_csrf": h.token, "acao": "assinar", "rdo": rid, "nome": "Marcos (cliente)",
                                        "assinatura": assinatura(), "dia": d.isoformat()})
        with usar_empresa(self.e1):
            r = db.session.get(RelatorioObra, rid)
            self.assertIsNotNone(r.assinado_em)
            with self.assertRaises(rdo.ErroRdo):  # assinado não muda
                rdo.salvar(r.os, d, {"atividades": "mudando depois"})
            with self.assertRaises(rdo.ErroRdo):  # dia futuro
                rdo.salvar(r.os, d + timedelta(days=1), {"atividades": "amanhã"})
        self.assertEqual(h.get(f"/os/{oid}/rdo/{rid}/assinatura.png").mimetype, "image/png")
        texto = "".join(p.extract_text() for p in PdfReader(io.BytesIO(h.get(f"/os/{oid}/databook.pdf").data)).pages)
        self.assertIn("Relatórios diários de obra", texto)
        self.assertIn("Marcos", texto)
        # outra empresa não vê o RDO nem a assinatura
        dois = self.cliente_http("dois@x.com")
        self.assertEqual(dois.get(f"/os/{oid}/rdo").status_code, 404)
        self.assertEqual(dois.get(f"/os/{oid}/rdo/{rid}/assinatura.png").status_code, 404)
