"""Colaborador: desligar (com avisos de ferramenta e login), reativar e excluir só sem histórico."""
from erp.models import CautelaFerramenta, Colaborador, Ferramenta, OSCusto, Usuario, db
from erp.services import almox
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestColaboradorSituacao(BaseAlmox):
    def test_desligar_reativar_excluir(self):
        with usar_empresa(self.e1):
            self.usuario("almoxarife", "ze@x.com")
            u = Usuario.query.filter_by(email="ze@x.com").one()
            ze = Colaborador(nome="Zé Solda", usuario_id=u.id)
            novo = Colaborador(nome="Repetido Engano")
            db.session.add_all([ze, novo])
            o = almox.nova_os("Escada", "Ana")
            db.session.flush()
            f = Ferramenta(codigo="LX-1", nome="Lixadeira")
            db.session.add(f)
            db.session.flush()
            db.session.add(CautelaFerramenta(ferramenta_id=f.id, colaborador_id=ze.id))
            db.session.add(OSCusto(os_id=o.id, grupo="mao_de_obra", data=hoje(), descricao="x", colaborador="Zé Solda",
                                   quantidade=2, valor_unitario=10))
            db.session.commit()
            zid, nid = ze.id, novo.id
        h = self.cliente_http("um@x.com")
        tela = h.get(f"/pessoas/{zid}").get_data(as_text=True)
        self.assertIn("Não dá para excluir", tela)
        self.assertIn("apontamento(s) de horas", tela)
        self.assertNotIn("style=", tela)
        r = h.post(f"/pessoas/{zid}", data={"_csrf": h.token, "acao": "desligar"}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("ferramenta(s) emprestada(s)", html)
        self.assertIn("ze@x.com continua ativo", html)
        with usar_empresa(self.e1):
            self.assertFalse(db.session.get(Colaborador, zid).ativo)
        inicio = h.get("/pessoas").get_data(as_text=True)
        self.assertIn("Desligados (1)", inicio)
        # salvar os dados não reativa
        h.post(f"/pessoas/{zid}", data={"_csrf": h.token, "acao": "dados", "setor": "Solda"})
        with usar_empresa(self.e1):
            self.assertFalse(db.session.get(Colaborador, zid).ativo)
        h.post(f"/pessoas/{zid}", data={"_csrf": h.token, "acao": "excluir"})  # recusa
        h.post(f"/pessoas/{zid}", data={"_csrf": h.token, "acao": "reativar"})
        h.post(f"/pessoas/{nid}", data={"_csrf": h.token, "acao": "excluir"})
        with usar_empresa(self.e1):
            self.assertTrue(db.session.get(Colaborador, zid).ativo)
            self.assertIsNone(db.session.get(Colaborador, nid))
        x = self.cliente_http("dois@x.com")
        self.assertEqual(x.post(f"/pessoas/{zid}", data={"_csrf": x.token, "acao": "excluir"}).status_code, 404)
