"""Cronograma: OS por semana de entrega, atrasadas, horas e carga, capacidade e mudança de previsão."""
from datetime import timedelta
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp.models import OrdemServico, db
from erp.services import almox, cronograma, orcamento as orc
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestCronograma(BaseAlmox):
    def montar(self):
        d = hoje()
        segunda = d - timedelta(days=d.weekday())
        atrasada = almox.nova_os("Atrasada", "Ana", previsao=d - timedelta(days=2), responsavel="Carlos")
        esta = almox.nova_os("Esta semana", "Ana", previsao=segunda + timedelta(days=6), responsavel="Carlos")
        proxima = almox.nova_os("Próxima", "Ana", previsao=segunda + timedelta(days=9), responsavel="Bia")
        longe = almox.nova_os("Longe", "Ana", previsao=d + timedelta(days=120))
        sem = almox.nova_os("Sem data", "Ana")
        for o, h in ((esta, "40"), (proxima, "30")):
            orc.salvar_orcamento(o, MultiDict({"novos": "1", "novo_0_grupo": "mao_de_obra", "novo_0_descricao": "S",
                                               "novo_0_qtd": h, "novo_0_valor": "50"}))
        orc.lancar_custo(esta, MultiDict({"grupo": "mao_de_obra", "descricao": "S", "qtd": "10", "valor": "50"}))
        orc.lancar_custo(proxima, MultiDict({"grupo": "mao_de_obra", "descricao": "S", "qtd": "35", "valor": "50"}))
        encerrada = almox.nova_os("Encerrada", "Ana", previsao=d)
        almox.encerrar(encerrada, "Ana")
        db.session.commit()
        return atrasada, esta, proxima, longe, sem

    def test_semanas_horas_e_carga(self):
        with usar_empresa(self.e1):
            atrasada, esta, proxima, longe, sem = self.montar()
            r = cronograma.montar(semanas=4, capacidade=Decimal(25))
            self.assertEqual([x["os"].id for x in r["atrasadas"]], [atrasada.id])
            self.assertEqual(r["atrasadas"][0]["atraso"], 2)
            s0, s1 = r["semanas"][0], r["semanas"][1]
            self.assertEqual([x["os"].id for x in s0["itens"]], [esta.id])
            x = s0["itens"][0]
            self.assertEqual((x["orcadas"], x["feitas"], x["faltam"], x["progresso"]),
                             (Decimal(40), Decimal(10), Decimal(30), 25))
            self.assertEqual((s0["carga"], s0["uso"], s0["passou"]), (Decimal(30), 120, True))
            y = s1["itens"][0]
            self.assertTrue(y["estourou"])  # 35 de 30 h
            self.assertEqual(s1["carga"], Decimal(0))
            self.assertEqual([x["os"].id for x in r["depois"]], [longe.id])
            self.assertEqual([x["os"].id for x in r["sem_previsao"]], [sem.id])
            self.assertEqual(r["total"], 5)  # encerrada fora
            so_carlos = cronograma.montar(responsavel="Carlos")
            self.assertEqual(so_carlos["total"], 2)

    def test_mudar_previsao_e_tela(self):
        with usar_empresa(self.e1):
            atrasada, *_ = self.montar()
            oid = atrasada.id
            self.usuario("almoxarife", "almox@x.com")
        c = self.cliente_http()
        html = c.get("/os/cronograma?capacidade=25").get_data(as_text=True)
        for texto in ("Atrasadas", "Esta semana", "Sem previsão de entrega", "2 dia(s) de atraso"):
            self.assertIn(texto, html)
        self.assertNotIn('style="', html)
        nova = (hoje() + timedelta(days=5)).isoformat()
        c.post("/os/cronograma", data={"os": oid, "previsao": nova, "_csrf": c.token})
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            self.assertEqual(o.previsao.isoformat(), nova)
            self.assertIn("Previsão de entrega:", " ".join(e.texto for e in o.eventos))
        a = self.cliente_http("almox@x.com")  # vê, mas não muda
        html = a.get("/os/cronograma").get_data(as_text=True)
        self.assertIn("Esta semana", html)  # a atrasada mudou de data acima: não está mais atrasada
        self.assertNotIn("Atrasadas", html)
        self.assertNotIn('name="previsao"', html)  # sem o campo de mudar a data
        a.post("/os/cronograma", data={"os": oid, "previsao": "", "_csrf": a.token})
        with usar_empresa(self.e1):
            self.assertIsNotNone(db.session.get(OrdemServico, oid).previsao)
