"""Modo campo (sem internet): dados para o celular, envio da fila, repetição sem lançar em dobro, recusas com
motivo, permissões e sessão expirada."""
import json
from decimal import Decimal

from erp.models import Colaborador, LancamentoCampo, MovimentoEstoque, OSCusto, db
from erp.services import almox
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox


class TestCampo(BaseAlmox):
    def montar(self):
        with usar_empresa(self.e1):
            disco = self.material(nome="Disco 7", descricao_tecnica="DISCO DE CORTE 7", unidade="UN", tipo="consumivel",
                                  formato="", comprimento_padrao=None, peso_unitario=None, exige_troca=True)
            almox.estoque.movimentar(disco, 10, "cadastro", custo=Decimal(8))
            cant = self.material(estoque=Decimal(0))
            almox.estoque.movimentar(cant, 30, "cadastro", custo=Decimal(12))
            db.session.add(Colaborador(nome="João Soldador", valor_hora=Decimal(40)))
            o = almox.nova_os("Escada", "Ana")
            db.session.commit()
            return o.id, disco.id, cant.id

    def enviar(self, h, itens, csrf=None):
        return h.post("/api/campo/enviar", data=json.dumps({"itens": itens}), content_type="application/json",
                      headers={"X-CSRF": csrf if csrf is not None else h.token})

    def test_dados_e_tela(self):
        oid, did, cid = self.montar()
        h = self.cliente_http("um@x.com")
        d = h.get("/api/campo/dados").get_json()
        self.assertEqual(d["usuario"]["nome"], "Dono Um")
        self.assertTrue(d["usuario"]["apontar"] and d["usuario"]["saida"])
        self.assertEqual([o["id"] for o in d["os"]], [oid])
        self.assertIn("João Soldador", d["colaboradores"])
        self.assertEqual({p["id"] for p in d["produtos"]}, {did, cid})
        self.assertTrue(next(p for p in d["produtos"] if p["id"] == did)["troca"])
        self.assertEqual(d["csrf"], h.token)
        # a tela não tem dados da empresa (fica guardada no aparelho) e abre sem login
        anonimo = self.app.test_client()
        html = anonimo.get("/campo").get_data(as_text=True)
        self.assertIn("Modo campo", html)
        self.assertNotIn("Escada", html)
        self.assertNotIn("style=", html)
        self.assertEqual(anonimo.get("/api/campo/dados").status_code, 401)
        self.assertIn('"/campo"', anonimo.get("/sw.js").get_data(as_text=True))

    def test_envio_repetido_nao_duplica_e_recusa_com_motivo(self):
        oid, did, cid = self.montar()
        h = self.cliente_http("um@x.com")
        itens = [
            {"chave": "a1b2c3d4-0001", "tipo": "apontamento", "feito_em": "2026-11-27T10:00:00Z",
             "dados": {"os": oid, "colaborador": "João Soldador", "horas": "2:30", "data": hoje().isoformat(),
                       "descricao": "solda da base"}},
            {"chave": "a1b2c3d4-0002", "tipo": "retirada", "feito_em": "2026-11-27T10:05:00Z",
             "dados": {"os": oid, "produto": cid, "quantidade": "6", "quem": "João Soldador"}},
            {"chave": "a1b2c3d4-0003", "tipo": "retirada",  # disco exige a troca: sem o gasto, recusa
             "dados": {"os": oid, "produto": did, "quantidade": "2", "quem": "João Soldador"}},
            {"chave": "a1b2c3d4-0004", "tipo": "retirada",  # mais do que tem no estoque
             "dados": {"os": oid, "produto": cid, "quantidade": "500", "quem": "João Soldador"}},
            {"chave": "x", "tipo": "apontamento", "dados": {}},
        ]
        r = self.enviar(h, itens).get_json()["resultados"]
        self.assertEqual([x["situacao"] for x in r], ["ok", "ok", "recusado", "recusado", "recusado"])
        self.assertIn("devolução do item gasto", r[2]["mensagem"])
        self.assertIn("Saldo insuficiente", r[3]["mensagem"])
        # a internet caiu e o celular manda tudo de novo: nada é lançado em dobro
        r2 = self.enviar(h, itens[:2]).get_json()["resultados"]
        self.assertEqual([x["situacao"] for x in r2], ["ok", "ok"])
        with usar_empresa(self.e1):
            custo = OSCusto.query.filter_by(os_id=oid).one()
            self.assertEqual((custo.quantidade, custo.valor_unitario), (Decimal("2.5"), Decimal(40)))
            self.assertIn("lançado sem internet em 27/11 07:00", custo.descricao)  # horário de Brasília
            saidas = MovimentoEstoque.query.filter_by(os_id=oid, tipo="retirada").all()
            self.assertEqual([m.quantidade for m in saidas], [Decimal(-6)])
            self.assertIn("lançado sem internet", saidas[0].observacao)
            self.assertEqual(LancamentoCampo.query.count(), 4)  # a sem código não é registrada
        # corrigido (com o gasto devolvido), entra
        ok = self.enviar(h, [{"chave": "a1b2c3d4-0005", "tipo": "retirada",
                              "dados": {"os": oid, "produto": did, "quantidade": "2", "gasto_devolvido": "2",
                                        "quem": "João Soldador"}},
                             {"chave": "a1b2c3d4-0006", "tipo": "devolucao",
                              "dados": {"os": oid, "produto": cid, "quantidade": "1,5", "quem": "João Soldador"}}])
        self.assertEqual([x["situacao"] for x in ok.get_json()["resultados"]], ["ok", "ok"])

    def test_permissoes_e_sessao(self):
        oid, did, cid = self.montar()
        self.usuario("financeiro", "fin@x.com")
        f = self.cliente_http("fin@x.com")
        d = f.get("/api/campo/dados").get_json()
        self.assertEqual((d["usuario"]["apontar"], d["os"], d["produtos"]), (False, [], []))
        r = self.enviar(f, [{"chave": "f1f2f3f4-0001", "tipo": "retirada",
                             "dados": {"os": oid, "produto": cid, "quantidade": "1", "quem": "João"}}])
        self.assertEqual(r.get_json()["resultados"][0]["situacao"], "recusado")
        # almoxarife aponta horas e registra saída
        self.usuario("almoxarife", "alm@x.com")
        s = self.cliente_http("alm@x.com")
        d = s.get("/api/campo/dados").get_json()
        self.assertEqual((d["usuario"]["apontar"], d["usuario"]["saida"], len(d["produtos"])), (True, True, 2))
        # sem o código do formulário (sessão expirada no celular): recusa o envio todo, a fila continua no aparelho
        self.assertEqual(self.enviar(s, [], csrf="errado").status_code, 400)
        anonimo = self.app.test_client()
        self.assertEqual(anonimo.post("/api/campo/enviar", json={"itens": []}).status_code, 400)
        with usar_empresa(self.e1):
            self.assertEqual(LancamentoCampo.query.count(), 1)

    def test_empresas_separadas(self):
        oid, did, cid = self.montar()
        h2 = self.cliente_http("dois@x.com")
        r = self.enviar(h2, [{"chave": "e2e2e2e2-0001", "tipo": "retirada",
                              "dados": {"os": oid, "produto": cid, "quantidade": "1", "quem": "João"}}])
        self.assertEqual(r.get_json()["resultados"][0]["situacao"], "recusado")  # OS da outra empresa
        self.assertEqual(h2.get("/api/campo/dados").get_json()["os"], [])
