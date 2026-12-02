"""Consumíveis de solda: cadastro com faixa de secagem, registro da estufa (dentro e fora da faixa), liberação do lote
na solda da OS e o data book com o consumível, a secagem e o certificado do lote."""
import io
from datetime import datetime, timedelta

from pypdf import PdfReader

from erp.models import (CertificadoMaterial, Colaborador, ConsumivelSolda, Produto, QualificacaoSoldador,
                        RegistroEstufa, SoldaOS, Usuario, db)
from erp.services import almox, soldagem
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def _utc(d, hora=10):
    return datetime.combine(d, datetime.min.time()) + timedelta(hours=hora + 3)


class TestConsumiveis(BaseAlmox):
    def _base(self):
        e7018 = Produto(nome="Eletrodo E7018 3,25 mm", unidade="KG", preco=40)
        arame = Produto(nome="Arame ER70S-6 1,0 mm", unidade="KG", preco=30)
        db.session.add_all([e7018, arame])
        db.session.flush()
        lote = CertificadoMaterial(produto_id=e7018.id, corrida="L2311", norma="AWS A5.1",
                                   arquivo_nome="cert.pdf", arquivo_mime="application/pdf", arquivo=_pdf())
        outro = CertificadoMaterial(produto_id=arame.id, corrida="A99")
        sold = Colaborador(nome="João", sinete="J1")
        db.session.add_all([lote, outro, sold])
        db.session.flush()
        for p in ("SMAW", "GMAW"):
            db.session.add(QualificacaoSoldador(colaborador_id=sold.id, processo=p,
                                                realizado_em=hoje() - timedelta(days=20)))
        c = soldagem.salvar_consumivel({"produto": e7018.id, "tipo": "eletrodo", "classe": "AWS E7018",
                                        "processo": "SMAW", "secagem": "1", "secagem_min": "300",
                                        "secagem_max": "400", "secagem_horas": "1", "validade_dias": "7"})
        ca = soldagem.salvar_consumivel({"produto": arame.id, "tipo": "arame", "processo": "GMAW"})
        o = almox.nova_os("Estrutura com data book", "Ana")
        db.session.commit()
        return c, ca, lote, outro, sold, o

    def test_secagem_libera_o_lote(self):
        with usar_empresa(self.e1):
            c, ca, lote, outro, sold, o = self._base()
            d = hoje()
            # sem secagem: não deixa soldar com o E7018
            with self.assertRaises(soldagem.ErroSoldagem) as e:
                soldagem.registrar_solda(o, sold.id, "SMAW", "J-01", d, consumivel_id=c.id, lote_id=lote.id)
            self.assertIn("secagem", str(e.exception))
            # secagem fora da faixa (250 °C) é registrada mas não libera
            fora = soldagem.registrar_estufa({"consumivel": c.id, "lote": lote.id, "tipo": "secagem",
                                              "temperatura": "250", "horas": "1"}, _utc(d - timedelta(days=1)))
            self.assertFalse(fora.dentro_faixa)
            with self.assertRaises(soldagem.ErroSoldagem):
                soldagem.registrar_solda(o, sold.id, "SMAW", "J-01", d, consumivel_id=c.id, lote_id=lote.id)
            # tempo curto também não libera
            self.assertFalse(soldagem.registrar_estufa({"consumivel": c.id, "lote": lote.id, "tipo": "secagem",
                                                        "temperatura": "350", "horas": "0,5"}).dentro_faixa)
            # secagem certa libera
            ok = soldagem.registrar_estufa({"consumivel": c.id, "lote": lote.id, "tipo": "secagem",
                                            "temperatura": "350", "horas": "1,5"}, _utc(d - timedelta(days=2)))
            s = soldagem.registrar_solda(o, sold.id, "SMAW", "J-01", d, consumivel_id=c.id, lote_id=lote.id)
            self.assertEqual(s.secagem_id, ok.id)
            # a secagem vale 7 dias: 5 dias depois ainda libera, 9 dias depois não
            self.assertEqual(soldagem.secagem_valida(c, lote, d + timedelta(days=3)), ok)
            self.assertIsNone(soldagem.secagem_valida(c, lote, d + timedelta(days=7)))
            # lote de outro material e processo errado são recusados
            with self.assertRaises(soldagem.ErroSoldagem):
                soldagem.registrar_solda(o, sold.id, "SMAW", "J-03", d, consumivel_id=c.id, lote_id=outro.id)
            with self.assertRaises(soldagem.ErroSoldagem):
                soldagem.registrar_solda(o, sold.id, "GMAW", "J-03", d, consumivel_id=c.id, lote_id=lote.id)
            # arame não exige secagem
            s2 = soldagem.registrar_solda(o, sold.id, "GMAW", "J-04", d, consumivel_id=ca.id, lote_id=outro.id)
            self.assertIsNone(s2.secagem_id)
            db.session.commit()

    def test_validacoes_do_cadastro(self):
        with usar_empresa(self.e1):
            p = Produto(nome="Fluxo F7A2", unidade="KG", preco=20)
            db.session.add(p)
            db.session.flush()
            with self.assertRaises(soldagem.ErroSoldagem):  # com secagem, sem a faixa
                soldagem.salvar_consumivel({"produto": p.id, "tipo": "fluxo", "secagem": "1"})
            with self.assertRaises(soldagem.ErroSoldagem):  # mínima acima da máxima
                soldagem.salvar_consumivel({"produto": p.id, "tipo": "fluxo", "secagem": "1", "secagem_min": "400",
                                            "secagem_max": "300", "secagem_horas": "1"})
            soldagem.salvar_consumivel({"produto": p.id, "tipo": "fluxo"})
            with self.assertRaises(soldagem.ErroSoldagem):  # o mesmo material duas vezes
                soldagem.salvar_consumivel({"produto": p.id, "tipo": "fluxo"})
            c = ConsumivelSolda.query.one()
            with self.assertRaises(soldagem.ErroSoldagem):  # registro no futuro
                soldagem.registrar_estufa({"consumivel": c.id, "tipo": "manutencao", "temperatura": "120"},
                                          _utc(hoje() + timedelta(days=2)))

    def test_telas_permissao_e_data_book(self):
        with usar_empresa(self.e1):
            c, ca, lote, outro, sold, o = self._base()
            oid, cid, lid, sid = o.id, c.id, lote.id, sold.id
            alm = Usuario(nome="Almox", email="almox@x.com", papel="almoxarife", empresa_id=self.e1)
            alm.definir_senha("senha12345")
            db.session.add(alm)
            db.session.commit()
        # o almoxarife registra a estufa, mas não mexe nos consumíveis
        a = self.cliente_http("almox@x.com")
        tela = a.get("/soldagem").get_data(as_text=True)
        self.assertIn("Registro da estufa", tela)
        self.assertNotIn("style=", tela)
        from erp.models import agora_utc
        agora = (agora_utc() - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M")  # 1 h atrás, no horário de Brasília
        a.post("/soldagem", data={"_csrf": a.token, "acao": "estufa", "consumivel": cid, "lote": lid,
                                  "tipo": "secagem", "temperatura": "350", "horas": "1", "quando": agora,
                                  "estufa": "Estufa 1"})
        self.assertEqual(a.post("/soldagem", data={"_csrf": a.token, "acao": "consumivel_ativo", "id": cid}).status_code,
                         403)
        with usar_empresa(self.e1):
            self.assertEqual(RegistroEstufa.query.count(), 1)
        h = self.cliente_http("um@x.com")
        self.assertIn("Eletrodo E7018", h.get(f"/os/{oid}/qualidade").get_data(as_text=True))
        h.post(f"/os/{oid}/qualidade", data={"_csrf": h.token, "acao": "solda", "junta": "Base da coluna C1",
                                              "soldador": sid, "processo": "SMAW", "consumivel": cid, "lote": lid,
                                              "data_solda": hoje().isoformat()})
        with usar_empresa(self.e1):
            s = SoldaOS.query.one()
            self.assertEqual(s.lote_id, lid)
            self.assertIsNotNone(s.secagem_id)
        self.assertIn("lote L2311", h.get(f"/os/{oid}/qualidade").get_data(as_text=True))
        leitor = PdfReader(io.BytesIO(h.get(f"/os/{oid}/databook.pdf").data))
        texto = "".join(p.extract_text() for p in leitor.pages)
        self.assertIn("Consumíveis de solda", texto)
        self.assertIn("L2311", texto)
        self.assertIn("350", texto)
        self.assertIn("ANEXO-DO-LOTE", texto)  # o certificado do lote vai anexo no fim


def _pdf():
    from fpdf import FPDF
    p = FPDF()
    p.add_page()
    p.set_font("Helvetica", "", 12)
    p.cell(0, 10, "ANEXO-DO-LOTE")
    return bytes(p.output())
