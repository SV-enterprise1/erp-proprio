"""Anexos da OS: envio pela tela, fotos reduzidas, tipos aceitos, limites, permissões e download."""
import io
from unittest import mock

from PIL import Image

from erp.models import OSAnexo, db
from erp.services import almox, anexos
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


def foto(largura=4000, altura=3000):
    saida = io.BytesIO()
    Image.new("RGB", (largura, altura), (200, 120, 40)).save(saida, "JPEG", quality=95)
    return saida.getvalue()


class TestAnexos(BaseAlmox):
    def os_(self):
        o = almox.nova_os("Escada", "Ana")
        db.session.commit()
        return o

    def test_foto_grande_e_reduzida(self):
        with usar_empresa(self.e1):
            o = self.os_()
            original = foto()
            a = anexos.anexar(o, "IMG_0001.JPG", original, "medidas", "Ana")
            db.session.commit()
            img = Image.open(io.BytesIO(a.conteudo))
            self.assertEqual(max(img.size), 2000)
            self.assertLess(a.tamanho, len(original))
            self.assertEqual((a.mime, a.nome, a.imagem), ("image/jpeg", "IMG_0001.JPG", True))
            pequena = anexos.anexar(o, "p.png", foto(300, 200), "", "Ana")
            self.assertEqual(pequena.mime, "image/png")  # pequena: fica como veio
            self.assertIn("Anexo: IMG_0001.JPG (medidas)", " ".join(e.texto for e in o.eventos))

    def test_tipos_e_limites(self):
        with usar_empresa(self.e1):
            o = self.os_()
            with self.assertRaises(anexos.ErroAnexo):
                anexos.anexar(o, "virus.exe", b"MZ", "", "Ana")
            with self.assertRaises(anexos.ErroAnexo):
                anexos.anexar(o, "vazio.pdf", b"", "", "Ana")
            a = anexos.anexar(o, "../../etc/projeto final.pdf", b"%PDF-1.4 teste", "", "Ana")
            self.assertEqual(a.nome, "projeto final.pdf")
            with mock.patch.object(anexos, "LIMITE_ARQUIVO", 5):
                with self.assertRaises(anexos.ErroAnexo):
                    anexos.anexar(o, "grande.pdf", b"%PDF-1.4 grande", "", "Ana")
            db.session.commit()
            with mock.patch.object(anexos, "LIMITE_OS", 20):
                with self.assertRaises(anexos.ErroAnexo):
                    anexos.anexar(o, "mais.pdf", b"%PDF-1.4 mais", "", "Ana")
            almox.encerrar(o, "Ana")
            anexos.anexar(o, "depois.pdf", b"%PDF-1.4 x", "", "Ana")  # OS encerrada ainda recebe (fotos finais)

    def test_tela_permissoes_e_download(self):
        with usar_empresa(self.e1):
            oid = self.os_().id
            self.usuario("almoxarife", "almox@x.com")
            self.usuario("financeiro", "fin@x.com")
        a = self.cliente_http("almox@x.com")
        r = a.post(f"/os/{oid}/anexos", data={"_csrf": a.token, "descricao": "chegada do material",
                                               "arquivos": [(io.BytesIO(foto(800, 600)), "foto.jpg"),
                                                            (io.BytesIO(b"%PDF-1.4 x"), "desenho.pdf")]},
                   content_type="multipart/form-data", follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("2 anexo(s) enviado(s)", html)
        self.assertIn("desenho.pdf", html)
        with usar_empresa(self.e1):
            foto_id = OSAnexo.query.filter_by(nome="foto.jpg").one().id
        r = a.get(f"/os/anexo/{foto_id}")
        self.assertEqual((r.status_code, r.mimetype), (200, "image/jpeg"))
        self.assertIn("inline", r.headers["Content-Disposition"])
        self.assertIn("attachment", a.get(f"/os/anexo/{foto_id}?baixar=1").headers["Content-Disposition"])
        # financeiro vê, mas não envia
        f = self.cliente_http("fin@x.com")
        self.assertEqual(f.get(f"/os/anexo/{foto_id}").status_code, 200)
        f.post(f"/os/{oid}/anexos", data={"_csrf": f.token, "arquivos": (io.BytesIO(b"%PDF x"), "x.pdf")},
               content_type="multipart/form-data")
        # quem enviou apaga no mesmo dia; outra empresa não acha
        a.post(f"/os/{oid}/anexos", data={"_csrf": a.token, "acao": "excluir", "anexo": foto_id})
        with usar_empresa(self.e1):
            self.assertEqual([x.nome for x in OSAnexo.query.all()], ["desenho.pdf"])
            pdf_id = OSAnexo.query.one().id
        self.assertEqual(self.cliente_http("dois@x.com").get(f"/os/anexo/{pdf_id}").status_code, 404)
