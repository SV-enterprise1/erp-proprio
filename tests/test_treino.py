"""Empresa de treino: criada pela tela, com dados de exemplo e um usuário por função; faixa de aviso, sem nota
fiscal, fora da cópia de segurança; senhas novas e exclusão completa sem tocar na empresa de verdade."""
import re

from erp.models import Cliente, Empresa, OrdemServico, Usuario, db
from erp.services import nfse, treino
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


class TestTreino(BaseAlmox):
    def _entrar(self, email, senha):
        c = self.app.test_client()
        t = re.search(r'name="_csrf" value="([^"]+)"', c.get("/entrar").get_data(as_text=True)).group(1)
        r = c.post("/entrar", data={"email": email, "senha": senha, "_csrf": t})
        return c, r

    def test_criar_usar_e_apagar(self):
        with usar_empresa(self.e1):
            db.session.add(Cliente(nome="Cliente de verdade"))
            db.session.commit()
        h = self.cliente_http("um@x.com")
        tela = h.post("/config/treino", data={"_csrf": h.token, "acao": "criar"}).get_data(as_text=True)
        senha = re.search(r'class="senha-treino">([a-z0-9-]+)<', tela).group(1)
        emails = re.findall(r"([a-z]+\.[0-9a-f]{6}@treino\.erp)", tela)
        self.assertEqual(len(set(emails)), 5)
        self.assertNotIn("style=", tela)
        t = treino.da_empresa(self.e1)
        self.assertEqual(t.treino_de, self.e1)
        # a senha não fica guardada: a tela seguinte não mostra
        self.assertNotIn(senha, h.get("/config/treino").get_data(as_text=True))
        # criar de novo: recusado
        r = h.post("/config/treino", data={"_csrf": h.token, "acao": "criar"}, follow_redirects=True)
        self.assertIn("Já existe uma empresa de treino", r.get_data(as_text=True))
        # entra no treino: faixa, dados de exemplo, nada da empresa de verdade
        dono_t = next(e for e in emails if e.startswith("dono."))
        c, r = self._entrar(dono_t, senha)
        self.assertEqual(r.status_code, 302)
        painel = c.get("/painel").get_data(as_text=True)
        self.assertIn("EMPRESA DE TREINO", painel)
        self.assertNotIn("Cliente de verdade", c.get("/clientes").get_data(as_text=True))
        self.assertIn("Construtora Horizonte", c.get("/clientes").get_data(as_text=True))
        self.assertEqual(c.get("/config/treino").status_code, 302)  # dentro do treino não se cria treino
        with usar_empresa(t.id):
            self.assertGreaterEqual(OrdemServico.query.count(), 3)
            with self.assertRaises(nfse.ErroNFSe):
                nfse.emitir(None)
        # um usuário de cada função entra
        sup = next(e for e in emails if e.startswith("supervisor."))
        self.assertEqual(self._entrar(sup, senha)[1].status_code, 302)
        # fora da cópia de segurança automática
        self.app.config["ROTINAS_TOKEN"] = "t" * 32
        ids = self.app.test_client().post("/rotinas/backup/empresas", headers={"X-Rotinas-Token": "t" * 32}).json
        self.assertNotIn(t.id, ids["empresas"])
        self.assertIn(self.e1, ids["empresas"])
        # senhas novas: a antiga para de valer
        tela = h.post("/config/treino", data={"_csrf": h.token, "acao": "senhas"}).get_data(as_text=True)
        nova = re.search(r'class="senha-treino">([a-z0-9-]+)<', tela).group(1)
        self.assertNotEqual(self._entrar(dono_t, senha)[1].status_code, 302)
        self.assertEqual(self._entrar(dono_t, nova)[1].status_code, 302)
        # apagar: some tudo do treino, a empresa de verdade fica
        tid = t.id
        h.post("/config/treino", data={"_csrf": h.token, "acao": "apagar"})
        db.session.expire_all()
        self.assertIsNone(db.session.get(Empresa, tid))
        for tabela in db.metadata.sorted_tables:
            if "empresa_id" in tabela.c:
                n = db.session.execute(db.select(db.func.count()).select_from(tabela).where(tabela.c.empresa_id == tid),
                                       execution_options={"todas_empresas": True}).scalar()
                self.assertEqual(n, 0, tabela.name)
        with usar_empresa(self.e1):
            self.assertEqual(Cliente.query.filter_by(nome="Cliente de verdade").count(), 1)
            self.assertIsNotNone(Usuario.query.filter_by(email="um@x.com").first())

    def test_so_o_dono_cria(self):
        u = Usuario(nome="Fin", email="fin@x.com", papel="financeiro", empresa_id=self.e1)
        u.definir_senha("senha12345")
        db.session.add(u)
        db.session.commit()
        f = self.cliente_http("fin@x.com")
        f.post("/config/treino", data={"_csrf": f.token, "acao": "criar"})
        self.assertIsNone(treino.da_empresa(self.e1))
        # apagar o treino de outra empresa não é possível: cada um só vê o seu
        h = self.cliente_http("dois@x.com")
        h.post("/config/treino", data={"_csrf": h.token, "acao": "criar"})
        t2 = treino.da_empresa(self.e2)
        um = self.cliente_http("um@x.com")
        r = um.post("/config/treino", data={"_csrf": um.token, "acao": "apagar"}, follow_redirects=True)
        self.assertIn("Não há empresa de treino", r.get_data(as_text=True))
        self.assertIsNotNone(db.session.get(Empresa, t2.id))
