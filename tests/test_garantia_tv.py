"""Pós-obra e garantia (validade, chamado pelo portal com foto, resposta, OS de atendimento, oferecer manutenção) e o
painel da oficina na TV (link com token, agenda de hoje, entregas, atrasadas, alertas)."""
import io
from datetime import datetime, timedelta
from unittest import mock

from PIL import Image

from erp.models import AlocacaoEquipe, ChamadoGarantia, Cliente, Colaborador, Empresa, OrdemServico, OSAnexo, db
from erp.services import almox, avisos, garantia, portal
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


def foto():
    b = io.BytesIO()
    Image.new("RGB", (50, 40), (100, 100, 100)).save(b, "JPEG")
    return b.getvalue()


class TestGarantia(BaseAlmox):
    def test_validade_chamado_e_manutencao(self):
        with usar_empresa(self.e1):
            c = Cliente(nome="Padaria Bom Pão", telefone="(19) 98888-7777")
            db.session.add(c)
            db.session.flush()
            o = almox.nova_os("Portão de correr", "Ana", cliente_id=c.id)
            token = portal.gerar_link(o)
            almox.encerrar(o, "Ana")
            # entregue há 11 meses e meio: garantia de 12 meses ainda vale e o aniversário está perto
            o.encerrada_em = datetime.combine(hoje() - timedelta(days=350), datetime.min.time()) + timedelta(hours=15)
            db.session.commit()
            s = garantia.situacao(o)
            self.assertTrue(s["valida"])
            self.assertEqual(s["meses"], 12)
            oid = o.id
        anon = self.app.test_client()
        html = anon.get(f"/acompanhar/{token}").get_data(as_text=True)
        self.assertIn("Garantia", html)
        self.assertIn("válida", html)
        self.assertNotIn("style=", html)
        csrf = html.split('name="_csrf" value="')[1].split('"')[0]
        with mock.patch.object(avisos, "avisar") as avisar:
            anon.post(f"/acompanhar/{token}", data={"_csrf": csrf, "acao": "chamado",
                                                   "descricao": "O portão está arrastando no trilho.", "nome": "Carla",
                                                   "fotos": [(io.BytesIO(foto()), "portao.jpg")]},
                      content_type="multipart/form-data")
        self.assertEqual(avisar.call_args.args[0], "chamado_garantia")
        with usar_empresa(self.e1):
            ch = ChamadoGarantia.query.one()
            self.assertTrue(ch.dentro_garantia)
            self.assertEqual(OSAnexo.query.filter_by(os_id=oid, visivel_cliente=True).count(), 1)
            cid = ch.id
        h = self.cliente_http("um@x.com")
        tela = h.get("/os/chamados").get_data(as_text=True)
        self.assertIn("arrastando no trilho", tela)
        self.assertIn("Oferecer pelo WhatsApp", tela)  # aniversário e fim da garantia chegando
        self.assertNotIn("style=", tela)
        h.post("/os/chamados", data={"_csrf": h.token, "acao": "responder", "chamado": cid, "status": "agendado",
                                     "resposta": "Vamos na quinta às 9h."})
        self.assertIn("Vamos na quinta às 9h.", anon.get(f"/acompanhar/{token}").get_data(as_text=True))
        r = h.post("/os/chamados", data={"_csrf": h.token, "acao": "abrir_os", "chamado": cid})
        with usar_empresa(self.e1):
            ch = db.session.get(ChamadoGarantia, cid)
            self.assertTrue(ch.os_servico.descricao.startswith("Garantia da OS"))
            self.assertEqual(ch.os_servico.cliente_id, ch.os.cliente_id)
            # lembrete de oferecer manutenção sai uma vez
            with mock.patch.object(avisos, "avisar", return_value=1) as avisar:
                l1 = garantia.rotina()
                garantia.rotina()
            self.assertTrue(l1)
            self.assertEqual(avisar.call_count, len(l1))
            # garantia por OS: 6 meses → já venceu; chamado entra fora da garantia
            o = db.session.get(OrdemServico, oid)
            o.garantia_meses = 6
            self.assertFalse(garantia.situacao(o)["valida"])
            with mock.patch.object(avisos, "avisar"):
                c2 = garantia.abrir(o, "Ferrugem no pé do portão.")
            self.assertFalse(c2.dentro_garantia)
        self.assertTrue(r.headers["Location"].endswith(f"/os/{ch.os_servico_id}"))


class TestTV(BaseAlmox):
    def test_link_e_painel(self):
        h = self.cliente_http("um@x.com")
        self.assertIn("Criar o link da TV", h.get("/oficina/tv").get_data(as_text=True))
        h.post("/oficina/tv", data={"_csrf": h.token})
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            token = e.tv_token
            joao = Colaborador(nome="João Silva")
            db.session.add(joao)
            o = almox.nova_os("Mezanino da loja", "Ana", previsao=hoje())
            atrasada = almox.nova_os("Escada", "Ana", previsao=hoje() - timedelta(days=3))
            db.session.flush()
            db.session.add(AlocacaoEquipe(data=hoje(), colaborador_id=joao.id, os_id=o.id, veiculo="Strada", saida="07:00"))
            db.session.commit()
        anon = self.app.test_client()
        r = anon.get(f"/tv/{token}")
        html = r.get_data(as_text=True)
        for t in ("Equipe hoje", f"OS {o.numero}", "João", "Strada", "sai 07:00", "Entregas hoje", f"OS {atrasada.numero}",
                  'http-equiv="refresh"'):
            self.assertIn(t, html)
        self.assertNotIn("style=", html)
        self.assertEqual(r.headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(anon.get("/tv/token-que-nao-existe-1234567890").status_code, 404)
        h.post("/oficina/tv", data={"_csrf": h.token, "acao": "trocar"})
        self.assertEqual(anon.get(f"/tv/{token}").status_code, 404)  # link antigo parou
        self.usuario("vendedor", "vend@x.com")
        self.assertNotEqual(self.cliente_http("vend@x.com").get("/oficina/tv").status_code, 200)
