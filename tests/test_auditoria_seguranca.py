"""Auditoria de segurança completa: 2 etapas, bloqueio da conta, sessão derrubada ao trocar senha, desconto máximo,
limite da IA e escalada de privilégio nos usuários."""
import re
import time
from decimal import Decimal

from erp.models import Empresa, Produto, UsoIA, Usuario, db
from erp.services import correspondencia, duas_etapas, vendas
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox


def _entrar(c, email, senha="senha12345"):
    tok = re.search(r'name="_csrf" value="([^"]+)"', c.get("/entrar").get_data(as_text=True)).group(1)
    return c.post("/entrar", data={"email": email, "senha": senha, "_csrf": tok})


class TestAuditoriaSeguranca(BaseAlmox):
    def test_totp_rfc6238(self):
        # vetor de teste da RFC 6238 (segredo "12345678901234567890", 59 s -> 94287082, 8 dígitos -> 6 finais)
        import base64
        seg = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
        self.assertEqual(duas_etapas._codigo(seg, 59 // 30), "287082")
        self.assertIsNotNone(duas_etapas._passo_valido(seg, "287082", agora=59))
        self.assertIsNone(duas_etapas._passo_valido(seg, "287082", ultimo=1, agora=59))  # não vale duas vezes

    def test_login_com_duas_etapas(self):
        with usar_empresa(self.e1):
            u = Usuario.query.filter_by(email="um@x.com").one()
            seg = duas_etapas.novo_segredo()
            duas_etapas.ativar(u, seg, duas_etapas._codigo(seg, int(time.time() // 30)))
            u.totp_ultimo = 0
            db.session.commit()
        c = self.app.test_client()
        r = _entrar(c, "um@x.com")
        self.assertIn("/entrar/verificar", r.headers["Location"])
        self.assertEqual(c.get("/painel").status_code, 302)  # ainda não entrou
        tela = c.get("/entrar/verificar").get_data(as_text=True)
        tok = re.search(r'name="_csrf" value="([^"]+)"', tela).group(1)
        self.assertEqual(c.post("/entrar/verificar", data={"_csrf": tok, "codigo": "000000"}).status_code, 401)
        r = c.post("/entrar/verificar", data={"_csrf": tok, "codigo": duas_etapas._codigo(seg, int(time.time() // 30))})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get("/painel").status_code, 200)

    def test_bloqueio_da_conta_de_varios_ips(self):
        for i in range(10):
            c = self.app.test_client()
            c.environ_base["REMOTE_ADDR"] = f"10.0.0.{i}"
            _entrar(c, "um@x.com", "errada-errada")
        c = self.app.test_client()
        c.environ_base["REMOTE_ADDR"] = "10.9.9.9"
        self.assertEqual(_entrar(c, "um@x.com").status_code, 429)  # nem a senha certa entra por 15 min

    def test_trocar_senha_derruba_outros_aparelhos(self):
        a, b = self.cliente_http("um@x.com"), self.cliente_http("um@x.com")
        a.post("/config/minha-senha", data={"_csrf": a.token, "acao": "senha", "atual": "senha12345",
                                            "nova": "nova-senha-123"})
        self.assertEqual(a.get("/painel").status_code, 200)  # quem trocou continua
        self.assertEqual(b.get("/painel").status_code, 302)  # o outro aparelho saiu
        c = self.cliente_http("um@x.com", "nova-senha-123")
        d = self.cliente_http("um@x.com", "nova-senha-123")
        c.post("/config/minha-senha", data={"_csrf": c.token, "acao": "sair_outros", "atual": "nova-senha-123"})
        self.assertEqual(c.get("/painel").status_code, 200)
        self.assertEqual(d.get("/painel").status_code, 302)

    def test_desconto_maximo(self):
        with usar_empresa(self.e1):
            self.usuario("vendedor", "vend@x.com")
            vend = Usuario.query.filter_by(email="vend@x.com").one()
            dono = Usuario.query.filter_by(email="um@x.com").one()
            p = Produto(nome="Chapa", preco=Decimal("100"), estoque=Decimal(10))
            db.session.add(p)
            db.session.flush()
            v = vendas.nova("pedido", dono, None)
            vendas.incluir(v, p, Decimal(1))
            v.desconto = Decimal("10")
            vendas.recalcular(v)
            vendas.validar_desconto(v, vend)  # 10%: pode
            v.desconto = Decimal("30")
            vendas.recalcular(v)
            with self.assertRaises(vendas.ErroVenda):
                vendas.validar_desconto(v, vend)
            vendas.validar_desconto(v, dono)  # dono pode
            v.desconto = Decimal(0)
            v.itens[0].preco = Decimal("50")  # baixar o preço do item também conta
            vendas.recalcular(v)
            with self.assertRaises(vendas.ErroVenda):
                vendas.validar_desconto(v, vend)
            db.session.rollback()

    def test_limite_ia(self):
        self.app.config["IA_LIMITE_USUARIO"] = 2
        with self.app.test_request_context():
            from flask import g
            with usar_empresa(self.e1):
                g.usuario = Usuario.query.filter_by(email="um@x.com").one()
                correspondencia.cota()
                correspondencia.cota()
                with self.assertRaises(correspondencia.ErroIA):
                    correspondencia.cota()
                self.assertEqual(UsoIA.query.one().chamadas, 2)

    def test_quem_nao_e_dono_nao_vira_dono(self):
        with usar_empresa(self.e1):
            self.usuario("gerente", "ger@x.com")
            g_ = Usuario.query.filter_by(email="ger@x.com").one()
            g_.acessos = "config,os"
            db.session.commit()
            gid = g_.id
            dono_id = Usuario.query.filter_by(email="um@x.com").one().id
        h = self.cliente_http("ger@x.com", "senha12345")
        h.post("/config/usuarios", data={"_csrf": h.token, "id": gid, "papel": "dono", "ativo": "1"})
        h.post("/config/usuarios", data={"_csrf": h.token, "id": dono_id, "papel": "dono", "ativo": "1",
                                         "senha": "tomei-a-conta"})
        h.post("/config/usuarios", data={"_csrf": h.token, "id": gid, "papel": "gerente", "ativo": "1",
                                         "personalizar": "1", "area": ["config", "financeiro", "rh"]})
        h.post("/config/usuarios", data={"_csrf": h.token, "nome": "Novo", "email": "novo@x.com", "papel": "dono",
                                         "senha": "senha12345"})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(Usuario, gid).papel, "gerente")
            self.assertEqual(db.session.get(Usuario, gid).acessos, "config,os")
            self.assertTrue(db.session.get(Usuario, dono_id).confere("senha12345"))
            self.assertIsNone(Usuario.query.filter_by(email="novo@x.com").first())

    def test_ativar_pela_tela(self):
        h = self.cliente_http("um@x.com")
        h.post("/config/minha-senha", data={"_csrf": h.token, "acao": "duas_iniciar", "atual": "senha12345"})
        tela = h.get("/config/minha-senha").get_data(as_text=True)
        self.assertIn("data:image/png;base64,", tela)
        self.assertNotIn("style=", tela)
        seg = re.search(r"<code>([A-Z2-7]+)</code>", tela).group(1)
        h.post("/config/minha-senha", data={"_csrf": h.token, "acao": "duas_ativar",
                                            "codigo": duas_etapas._codigo(seg, int(time.time() // 30))})
        with usar_empresa(self.e1):
            u = Usuario.query.filter_by(email="um@x.com").one()
            self.assertTrue(u.totp_ativo)
            self.assertNotIn(seg, u.totp_segredo)  # guardado cifrado
