"""Prazo da proposta pela capacidade da oficina e teste de restauração da cópia de segurança."""
import io
import json
import zipfile
from datetime import timedelta
from decimal import Decimal

from erp.models import (Cliente, Colaborador, Empresa, ErroSistema, OrdemServico, OSOrcamentoItem, Usuario, db)
from erp.services import almox, backup, capacidade, saude
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestPrazoProposta(BaseAlmox):
    def _os(self, desc, horas, previsao=None, cliente_id=None):
        o = almox.nova_os(desc, "Ana", cliente_id=cliente_id)
        o.previsao = previsao
        if horas:
            db.session.add(OSOrcamentoItem(os_id=o.id, grupo="mao_de_obra", descricao="Montagem", quantidade=horas,
                                           valor_unitario=60))
        db.session.flush()
        return o

    def test_prazo_pela_fila(self):
        segunda = hoje() - timedelta(days=hoje().weekday())
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            e.horas_pessoa_semana = Decimal(40)
            db.session.add_all([Colaborador(nome="A"), Colaborador(nome="B")])
            cli = Cliente(nome="Construtora")
            db.session.add(cli)
            db.session.flush()
            self._os("Fila", 60, segunda + timedelta(days=4))
            nova = self._os("Galpão", 100, cliente_id=cli.id)
            sem = self._os("Sem horas", 0, cliente_id=cli.id)
            db.session.commit()
            pz = capacidade.prazo_proposta(nova, e, segunda)
            # 60 h da fila na semana 1 (80 h), a obra nova: 20 h na semana 1 + 80 h na 2 → pronta na sexta seguinte
            self.assertEqual(pz["pronta"], segunda + timedelta(days=11))
            self.assertEqual(pz["dias_uteis"], 15)  # 9 dias úteis + 5 de material = 14 → 15 (de 5 em 5)
            self.assertEqual(pz["texto"], "15 dias úteis após o aceite")
            self.assertIsNone(capacidade.prazo_proposta(sem, e, segunda))
            oid = nova.id
        h = self.cliente_http("um@x.com")
        tela = h.get(f"/os/{oid}/orcamento").get_data(as_text=True)
        self.assertIn("Pela", tela)
        self.assertIn("dias úteis após o aceite", tela)
        self.assertNotIn("style=", tela)
        h.post(f"/os/{oid}/orcamento", data={"_csrf": h.token, "acao": "prazo_capacidade",
                                              "proposta_escopo": "Galpão em estrutura metálica"})
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            self.assertIn("dias úteis após o aceite", o.proposta_prazo)
            self.assertEqual(o.proposta_escopo, "Galpão em estrutura metálica")  # o resto do form foi salvo

    def test_sem_equipe_sem_prazo(self):
        with usar_empresa(self.e1):
            cli = Cliente(nome="X")
            db.session.add(cli)
            db.session.flush()
            o = self._os("Obra", 40, cliente_id=cli.id)
            db.session.commit()
            self.assertIsNone(capacidade.prazo_proposta(o))
            oid = o.id
        h = self.cliente_http("um@x.com")
        r = h.post(f"/os/{oid}/orcamento", data={"_csrf": h.token, "acao": "prazo_capacidade"}, follow_redirects=True)
        self.assertIn("Sem prazo pela capacidade", r.get_data(as_text=True))


class TestTesteDaCopia(BaseAlmox):
    def _dados(self):
        with usar_empresa(self.e1):
            cli = Cliente(nome="Cliente Um")
            db.session.add(cli)
            db.session.flush()
            for i in range(3):
                almox.nova_os(f"OS {i}", "Ana", cliente_id=cli.id)
            db.session.commit()

    def _zip(self):
        arquivo, _, resumo = backup.gerar(self.e1)
        with arquivo:
            return io.BytesIO(arquivo.read()), resumo

    def _mexer(self, original, tabela, novas_linhas):
        """Mesma cópia, com as linhas de uma tabela trocadas (o manifesto continua o original)."""
        original.seek(0)
        saida = io.BytesIO()
        with zipfile.ZipFile(original) as z, zipfile.ZipFile(saida, "w") as n:
            for nome in z.namelist():
                conteudo = z.read(nome)
                if nome == f"dados/{tabela}.json":
                    conteudo = json.dumps(novas_linhas(json.loads(conteudo))).encode()
                n.writestr(nome, conteudo)
        saida.seek(0)
        return saida

    def test_copia_restaura_completa(self):
        self._dados()
        f, resumo = self._zip()
        r = backup.testar(f)
        self.assertTrue(r["ok"], r["problemas"])
        self.assertTrue(r["com_manifesto"])
        self.assertEqual(r["registros"], sum(resumo.values()))
        self.assertGreater(r["tabelas"], 30)
        # o banco restaurado tem os dados de verdade, e o usuário sem a senha
        f.seek(0)
        engine, contagens = backup.restaurar(f)
        self.assertEqual(contagens["ordem_servico"], 3)
        with engine.connect() as con:
            self.assertEqual(con.execute(db.select(Usuario.__table__.c.senha_hash)).scalar(), backup.SEM_SENHA)
        engine.dispose()

    def test_detecta_registros_faltando_e_ligacao_quebrada(self):
        self._dados()
        f, _ = self._zip()
        faltando = backup.testar(self._mexer(f, "ordem_servico", lambda l: l[:1]))
        self.assertFalse(faltando["ok"])
        self.assertTrue(any("ordem_servico: a cópia diz 3" in p for p in faltando["problemas"]))
        quebrada = backup.testar(self._mexer(f, "cliente", lambda l: []))
        self.assertFalse(quebrada["ok"])
        self.assertTrue(any("apontando para cliente" in p for p in quebrada["problemas"]), quebrada["problemas"])
        self.assertFalse(backup.testar(io.BytesIO(b"isto nao e um zip"))["ok"])

    def test_resultado_pelo_github_e_pela_tela(self):
        self._dados()
        self.app.config["ROTINAS_TOKEN"] = "t" * 32
        anon = self.app.test_client()
        ruim = {"ok": False, "tabelas": 60, "registros": 100, "problemas": ["cliente: 2 registro(s) apontando..."]}
        self.assertEqual(anon.post(f"/rotinas/teste-copia/{self.e1}", json=ruim).status_code, 404)  # sem a senha
        r = anon.post(f"/rotinas/teste-copia/{self.e1}", json=ruim, headers={"X-Rotinas-Token": "t" * 32})
        self.assertEqual(r.status_code, 200)
        with usar_empresa(self.e1):
            self.assertFalse(saude.estado(f"teste_copia:{self.e1}")["ok"])
            self.assertEqual(ErroSistema.query.filter_by(rota="teste de restauração da cópia").count(), 1)
        h = self.cliente_http("um@x.com")
        self.assertIn("restauração com problema", h.get("/config/saude").get_data(as_text=True))
        # pela tela: testa os dados de agora
        r = h.post("/config/backup", data={"_csrf": h.token, "acao": "testar"}, follow_redirects=True)
        self.assertIn("voltaram completos", r.get_data(as_text=True))
        self.assertIn("restauração testada", h.get("/config/saude").get_data(as_text=True))
        # a outra empresa não vê o teste desta
        with usar_empresa(self.e2):
            self.assertIsNone(saude.estado(f"teste_copia:{self.e2}"))

    def test_comando_do_github(self):
        self._dados()
        f, _ = self._zip()
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".zip") as t:
            t.write(f.getvalue())
            t.flush()
            r = self.app.test_cli_runner().invoke(args=["testar-copia", t.name])
            self.assertEqual(r.exit_code, 0, r.output)
            self.assertIn("OK", r.output)
            ruim = self._mexer(f, "ordem_servico", lambda l: [])
            t.seek(0)
            t.truncate()
            t.write(ruim.getvalue())
            t.flush()
            r = self.app.test_cli_runner().invoke(args=["testar-copia", t.name])
            self.assertEqual(r.exit_code, 1)
            self.assertIn("ERRO", r.output)
