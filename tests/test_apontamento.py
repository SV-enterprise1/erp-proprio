"""Apontamento de horas pelo celular: leitura das horas, valor da hora do cadastro, permissões e a tela."""
from datetime import timedelta
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp.models import Colaborador, OSCusto, Usuario, db
from erp.services import almox, apontamento as ap, orcamento as orc
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestApontamento(BaseAlmox):
    def preparar(self):
        o = almox.nova_os("Escada", "Ana")
        db.session.add(Colaborador(nome="João Soldador", valor_hora=Decimal("45.00")))
        db.session.commit()
        return o

    def dono(self):
        return Usuario.query.filter_by(email="um@x.com").one()

    def test_horas_como_se_digita(self):
        for texto, horas in (("2,5", "2.5"), ("2.5", "2.5"), ("2:30", "2.5"), ("2h30", "2.5"), ("2h", "2"),
                             ("0:45", "0.75"), ("45min", "0.75"), ("8", "8")):
            self.assertEqual(ap.ler_horas(texto), Decimal(horas), texto)
        for ruim in ("", "abc", "0", "25", "2:75", "-1"):
            with self.assertRaises(ap.ErroApontamento, msg=ruim):
                ap.ler_horas(ruim)

    def test_aponta_com_o_valor_do_cadastro_e_entra_no_realizado(self):
        with usar_empresa(self.e1):
            o = self.preparar()
            c = ap.apontar(MultiDict({"os": str(o.id), "colaborador": "joão soldador", "horas": "2:30",
                                      "descricao": "base"}), self.dono())
            db.session.commit()
            self.assertEqual((c.colaborador, c.quantidade, c.valor_unitario, c.grupo),
                             ("João Soldador", Decimal("2.5"), Decimal(45), "mao_de_obra"))
            r = orc.calcular(o)
            self.assertEqual(r["horas"]["realizado"], Decimal("2.5"))
            self.assertEqual(next(x for x in r["grupos"] if x["grupo"] == "mao_de_obra")["realizado"],
                             Decimal("112.50"))
            self.assertIn("Apontamento: João Soldador · 2,5 h · base", " ".join(e.texto for e in o.eventos))

    def test_sem_valor_da_hora_e_quem_pode_informar(self):
        with usar_empresa(self.e1):
            o = self.preparar()
            self.usuario("almoxarife", "almox@x.com")
            almox_ = Usuario.query.filter_by(email="almox@x.com").one()
            with self.assertRaises(ap.ErroApontamento) as e:  # colaborador novo, sem valor
                ap.apontar(MultiDict({"os": str(o.id), "colaborador": "Pedro", "horas": "1"}), almox_)
            self.assertIn("supervisor", str(e.exception))
            # o almoxarife não informa valor (é ignorado); o dono informa
            c = ap.apontar(MultiDict({"os": str(o.id), "colaborador": "João Soldador", "horas": "1",
                                      "valor": "999"}), almox_)
            self.assertEqual(c.valor_unitario, Decimal(45))
            c = ap.apontar(MultiDict({"os": str(o.id), "colaborador": "Pedro", "horas": "1", "valor": "30"}),
                           self.dono())
            self.assertEqual(c.valor_unitario, Decimal(30))

    def test_datas_e_os_fechada(self):
        with usar_empresa(self.e1):
            o = self.preparar()
            self.usuario("almoxarife", "almox@x.com")
            almox_ = Usuario.query.filter_by(email="almox@x.com").one()
            base = {"os": str(o.id), "colaborador": "João Soldador", "horas": "1"}
            with self.assertRaises(ap.ErroApontamento):
                ap.apontar(MultiDict({**base, "data": (hoje() + timedelta(days=1)).isoformat()}), self.dono())
            with self.assertRaises(ap.ErroApontamento):
                ap.apontar(MultiDict({**base, "data": (hoje() - timedelta(days=10)).isoformat()}), almox_)
            ap.apontar(MultiDict({**base, "data": (hoje() - timedelta(days=10)).isoformat()}), self.dono())
            almox.encerrar(o, "Ana")
            with self.assertRaises(ap.ErroApontamento):
                ap.apontar(MultiDict(base), self.dono())

    def test_apagar_so_o_proprio_do_dia(self):
        with usar_empresa(self.e1):
            o = self.preparar()
            self.usuario("almoxarife", "almox@x.com")
            almox_ = Usuario.query.filter_by(email="almox@x.com").one()
            do_dono = ap.apontar(MultiDict({"os": str(o.id), "colaborador": "João Soldador", "horas": "1"}),
                                 self.dono())
            meu = ap.apontar(MultiDict({"os": str(o.id), "colaborador": "João Soldador", "horas": "2"}), almox_)
            db.session.commit()
            self.assertEqual([c.id for c in ap.do_dia(almox_)], [meu.id])
            with self.assertRaises(ap.ErroApontamento):
                ap.excluir(do_dono, almox_)
            ap.excluir(meu, almox_)
            db.session.commit()
            self.assertEqual(OSCusto.query.count(), 1)

    def test_valores_da_hora(self):
        with usar_empresa(self.e1):
            self.preparar()
            joao = Colaborador.query.one()
            ap.salvar_valores(MultiDict({f"valor_{joao.id}": "52,50"}))
            self.assertEqual(joao.valor_hora, Decimal("52.50"))
            with self.assertRaises(ap.ErroApontamento):
                ap.salvar_valores(MultiDict({f"valor_{joao.id}": "abc"}))
            novo = ap.novo_colaborador("Maria Pintora", "Pintura", "40")
            self.assertEqual((novo.setor, novo.valor_hora), ("Pintura", Decimal(40)))

    def test_tela(self):
        with usar_empresa(self.e1):
            oid = self.preparar().id
            self.usuario("almoxarife", "almox@x.com")
            self.usuario("vendedor", "vend@x.com")
        a = self.cliente_http("almox@x.com")
        html = a.get("/apontar").get_data(as_text=True)
        self.assertIn("Apontar", html)
        self.assertNotIn("Valor da hora", html)  # almoxarife não vê valores
        self.assertNotIn("45,00", html)
        r = a.post("/apontar", data={"acao": "apontar", "os": oid, "colaborador": "João Soldador", "horas": "3",
                                     "_csrf": a.token}, follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("Apontado: João Soldador", html)
        self.assertIn("3 h", html)
        self.assertEqual(a.post("/apontar", data={"acao": "valores", "_csrf": a.token}).status_code, 403)
        d = self.cliente_http()
        self.assertIn("Valor da hora por colaborador", d.get("/apontar").get_data(as_text=True))
        v = self.cliente_http("vend@x.com")
        self.assertEqual(v.get("/apontar").status_code, 302)
