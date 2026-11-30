"""Pesquisa de satisfação pelo portal (nota, Google, nota baixa avisa, NPS) e agenda da equipe (escala, conflito de
carro, OS sem equipe, cópia da semana, aviso da véspera)."""
from datetime import datetime, timedelta
from unittest import mock

from erp.models import AlocacaoEquipe, AvaliacaoCliente, Cliente, Colaborador, Empresa, OrdemServico, PushInscricao, Usuario, db
from erp.services import agenda_equipe, almox, avaliacao, avisos, portal
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestAvaliacao(BaseAlmox):
    def preparar(self):
        with usar_empresa(self.e1):
            c = Cliente(nome="Padaria Bom Pão", telefone="(19) 98888-7777")
            db.session.add(c)
            db.session.flush()
            o = almox.nova_os("Escada", "Ana", cliente_id=c.id)
            token = portal.gerar_link(o)
            db.session.commit()
            return o.id, token

    def test_portal_nota_google_e_nps(self):
        oid, token = self.preparar()
        anon = self.app.test_client()
        self.assertNotIn("Como foi a obra?", anon.get(f"/acompanhar/{token}").get_data(as_text=True))  # antes da entrega
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            almox.encerrar(o, "Ana")
            db.session.get(Empresa, self.e1).google_avaliacao_url = "https://g.page/r/exemplo/review"
            db.session.commit()
        html = anon.get(f"/acompanhar/{token}").get_data(as_text=True)
        self.assertIn("Como foi a obra?", html)
        self.assertNotIn("style=", html)
        csrf = html.split('name="_csrf" value="')[1].split('"')[0]
        with mock.patch.object(avisos, "avisar") as avisar:
            anon.post(f"/acompanhar/{token}", data={"_csrf": csrf, "acao": "avaliar", "nota": "10",
                                                   "comentario": "Ficou ótimo", "publicar": "1"})
        self.assertEqual(avisar.call_args.args[:2], ("avaliacao_cliente", f"Nota 10 na OS {o.numero}"))
        depois = anon.get(f"/acompanhar/{token}").get_data(as_text=True)
        self.assertIn("Avaliar no Google", depois)
        r = anon.post(f"/acompanhar/{token}", data={"_csrf": csrf, "acao": "avaliar", "nota": "3"}, follow_redirects=True)
        self.assertIn("já foi avaliada", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            o2 = almox.nova_os("Portão", "Ana", cliente_id=o.cliente_id)
            almox.encerrar(o2, "Ana")
            with mock.patch.object(avisos, "avisar") as avisar:
                avaliacao.registrar(o2, 4, "Atrasou")
            self.assertIn("Atenção: nota 4", avisar.call_args.args[1])
            db.session.commit()
            p = avaliacao.painel()
            self.assertEqual((p["n"], p["nps"], p["media"], len(p["pendentes_tratar"])), (2, 0, 7.0, 1))
            aid = p["pendentes_tratar"][0].id
        h = self.cliente_http("um@x.com")
        tela = h.get("/os/avaliacoes").get_data(as_text=True)
        self.assertIn("Notas baixas para tratar", tela)
        self.assertNotIn("style=", tela)
        h.post("/os/avaliacoes", data={"_csrf": h.token, "acao": "tratar", "avaliacao": aid, "tratativa": "Liguei e pedi desculpas"})
        with usar_empresa(self.e1):
            self.assertTrue(db.session.get(AvaliacaoCliente, aid).tratada)
        r = h.post(f"/os/{o2.id}", data={"_csrf": h.token, "acao": "pedir_avaliacao"})
        self.assertEqual(r.status_code, 302)  # já avaliada: o botão nem aparece, mas o link sai igual
        self.assertIn("Avaliação do cliente", h.get(f"/os/{oid}").get_data(as_text=True))


class TestAgenda(BaseAlmox):
    def test_escala_conflito_copia_e_aviso(self):
        seg = agenda_equipe.segunda(hoje()) + timedelta(days=7)  # semana que vem
        with usar_empresa(self.e1):
            joao, pedro = Colaborador(nome="João"), Colaborador(nome="Pedro")
            db.session.add_all([joao, pedro])
            o = almox.nova_os("Mezanino", "Ana", previsao=seg + timedelta(days=3))
            o2 = almox.nova_os("Portão", "Ana", previsao=seg + timedelta(days=4))
            db.session.commit()
            ids = (joao.id, pedro.id, o.id, o2.id)
        h = self.cliente_http("um@x.com")
        r = h.post("/agenda/", data={"_csrf": h.token, "acao": "alocar", "colaborador": [ids[0], ids[1]], "os_id": ids[2],
                                     "de": seg.isoformat(), "ate": (seg + timedelta(days=6)).isoformat(), "turno": "dia",
                                     "veiculo": "Strada", "saida": "7h", "semana": seg.isoformat()}, follow_redirects=True)
        self.assertIn("10 dia(s) escalado(s)", r.get_data(as_text=True))  # 2 pessoas × segunda a sexta
        # o mesmo carro em outra obra na quarta à tarde: conflito
        h.post("/agenda/", data={"_csrf": h.token, "acao": "alocar", "colaborador": [ids[1]], "local": "Oficina",
                                 "de": (seg + timedelta(days=2)).isoformat(), "turno": "tarde", "veiculo": "strada",
                                 "semana": seg.isoformat()})
        tela = h.get(f"/agenda/?semana={seg.isoformat()}").get_data(as_text=True)
        self.assertIn("Carro em dois lugares: Strada", tela)
        self.assertIn(f"OS {o2.numero}</a> (", tela)  # entrega na semana sem ninguém
        self.assertNotIn("style=", tela)
        with usar_empresa(self.e1):
            quarta = AlocacaoEquipe.query.filter_by(colaborador_id=ids[1], data=seg + timedelta(days=2)).all()
            self.assertEqual([a.turno for a in quarta], ["tarde"])  # a tarde trocou o dia todo
            self.assertEqual(AlocacaoEquipe.query.filter_by(colaborador_id=ids[0]).first().saida, "07:00")
        # copiar para a semana seguinte
        prox = seg + timedelta(days=7)
        r = h.post("/agenda/", data={"_csrf": h.token, "acao": "copiar", "semana": prox.isoformat()}, follow_redirects=True)
        self.assertIn("10 escala(s) copiada(s)", r.get_data(as_text=True))
        # aviso da véspera para quem está ligado a um usuário
        with usar_empresa(self.e1):
            u = Usuario.query.filter_by(email="um@x.com").one()
            db.session.get(Colaborador, ids[0]).usuario_id = u.id
            db.session.add(PushInscricao(usuario_id=u.id, endpoint="https://fcm.googleapis.com/x", p256dh="a", auth="b"))
            db.session.commit()
            vespera = datetime.combine(seg - timedelta(days=1), datetime.min.time()) + timedelta(hours=18)
            with mock.patch.object(avisos, "para_usuarios", return_value=1) as enviar:
                self.assertEqual(agenda_equipe.rotina(vespera - timedelta(hours=3)), [])  # antes das 17h
                linhas = agenda_equipe.rotina(vespera)
                agenda_equipe.rotina(vespera + timedelta(hours=1))  # não repete
            self.assertEqual(enviar.call_count, 1)
            self.assertIn(f"OS {o.numero}", enviar.call_args.args[1])
            self.assertIn("carro Strada · sai 07:00", enviar.call_args.args[2])
            self.assertEqual(len(linhas), 1)
        minha = h.get("/agenda/minha").get_data(as_text=True)
        self.assertIn("João", minha)
        self.usuario("vendedor", "vend@x.com")
        self.assertNotEqual(self.cliente_http("vend@x.com").get("/agenda/").status_code, 200)
