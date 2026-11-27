"""IA de cotação: lista do cliente lida (IA simulada), ligação ao cadastro, conversão de unidade, pendentes,
prioridade, mais baratos, pesquisa de preços na internet (simulada) e lojas perto pelo mapa (simulado)."""
import io
import json
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from erp.models import Cliente, Cotacao, CotacaoLinha, Empresa, Fornecedor, OSAnexo, db
from erp.services import almox, correspondencia, cotacao, cotacao_ia as ia, lojas
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox

LIDA = {"itens": [
    {"descricao": "CANTONEIRA ABAS IGUAIS 1 X 1/8 ASTM A36", "quantidade": 12, "unidade": "BR",
     "especificacao": "ASTM A36", "etapa": "estrutura", "urgente": True, "observacao": "guarda-corpo"},
    {"descricao": "DISCO DE CORTE 7 POL", "quantidade": 20, "unidade": "UN", "especificacao": "",
     "etapa": "consumivel", "urgente": False, "observacao": ""},
    {"descricao": "VIGA W 200 X 15", "quantidade": 3, "unidade": "BR", "especificacao": "",
     "etapa": "estrutura", "urgente": False, "observacao": ""},
    {"descricao": "TUBO QUADRADO 40X40 #18", "quantidade": None, "unidade": "M", "especificacao": "",
     "etapa": "estrutura", "urgente": False, "observacao": ""}],
    "observacoes": "Entrega na obra até dia 10."}


def ia_escolhe(itens, produtos):
    """IA simulada para os itens em dúvida: escolhe o disco de corte."""
    disco = next((p for p in produtos if p.nome.startswith("Disco")), None)
    return {it["indice"]: (disco, "alta", "mesmo disco") for it in itens if "DISCO" in it["descricao"] and disco}


def resposta(texto=None, blocos=None, stop="end_turn"):
    return SimpleNamespace(content=blocos or [SimpleNamespace(type="text", text=texto)], stop_reason=stop)


class TestCotacaoIA(BaseAlmox):
    def setUp(self):
        super().setUp()
        self.app.config.update(IA_LIGADA=True, IA_SINCRONO=True)

    def cadastro(self):
        cant = self.material()  # CANTONEIRA L 1" X 1/8" ASTM A36 6M, em metros, barra de 6 m
        disco = self.material(nome="Disco de corte 7", descricao_tecnica="DISCO DE CORTE 7 X 1/16 X 7/8",
                              unidade="UN", tipo="consumivel", formato="", comprimento_padrao=None,
                              peso_unitario=None)
        tubo = self.material(nome="Tubo 40x40", descricao_tecnica="TUBO QUADRADO 40X40 #18")
        db.session.commit()
        return cant, disco, tubo

    def ler(self, o, dados=LIDA, **kw):
        with mock.patch.object(correspondencia, "chamar", return_value=resposta(json.dumps(dados))) as chamada, \
                mock.patch.object(correspondencia, "sugerir_com_ia", side_effect=ia_escolhe):
            c = ia.importar(o, "lista obra.pdf", b"%PDF-1.4 lista", "", "Ana", **kw)
            db.session.commit()
        return c, chamada

    def test_le_a_lista_liga_converte_e_deixa_pendente(self):
        with usar_empresa(self.e1):
            cant, disco, tubo = self.cadastro()
            o = almox.nova_os("Mezanino", "Ana")
            c, chamada = self.ler(o)
            # o PDF foi para a IA como documento
            blocos = chamada.call_args.args[1][0]["content"]
            self.assertEqual(blocos[0]["type"], "document")
            self.assertEqual(blocos[0]["source"]["media_type"], "application/pdf")
            self.assertEqual(c.ia_situacao, "")
            self.assertEqual(c.lista_nome, "lista obra.pdf")
            self.assertIn("Entrega na obra", c.lista_obs)
            itens = {i.produto_id: i for i in c.itens}
            self.assertEqual(itens[cant.id].quantidade, Decimal(72))  # 12 barras × 6 m
            self.assertEqual((itens[cant.id].etapa, itens[cant.id].urgente), ("estrutura", True))
            self.assertEqual(itens[disco.id].quantidade, Decimal(20))
            self.assertEqual({l.descricao: l.como for l in c.linhas}["DISCO DE CORTE 7 POL"], "ia")
            status = {l.descricao: l.status for l in c.linhas}
            self.assertEqual(status["VIGA W 200 X 15"], "pendente")  # não existe no cadastro
            tubo_linha = next(l for l in c.linhas if l.descricao.startswith("TUBO"))
            self.assertEqual((tubo_linha.status, tubo_linha.produto_id), ("pendente", tubo.id))  # sem quantidade
            self.assertIn("sem quantidade", tubo_linha.observacao)
            # o arquivo ficou nos anexos da OS
            self.assertEqual(OSAnexo.query.filter_by(os_id=o.id).one().nome, "lista obra.pdf")
            # a pessoa resolve a pendência
            ia.ligar_linha(c, tubo_linha, tubo, Decimal(30), "Ana")
            db.session.commit()
            self.assertEqual(tubo_linha.status, "incluido")
            self.assertEqual({i.produto_id: i.quantidade for i in c.itens}[tubo.id], Decimal(30))
            ia.desfazer_linha(c, tubo_linha)
            db.session.commit()
            self.assertNotIn(tubo.id, {i.produto_id for i in c.itens})

    def test_desconta_estoque_e_erros(self):
        with usar_empresa(self.e1):
            cant, disco, _ = self.cadastro()
            almox.estoque.movimentar(disco, 50, "cadastro", custo=Decimal(8))
            o = almox.nova_os("Portão", "Ana")
            c, _ = self.ler(o, descontar_estoque=True)
            self.assertNotIn(disco.id, {i.produto_id for i in c.itens})  # o estoque cobre os 20 discos
            linha = next(l for l in c.linhas if l.descricao.startswith("DISCO"))
            self.assertEqual(linha.status, "ignorado")
            # tipo de arquivo não aceito
            with self.assertRaises(ia.ErroLista):
                ia.importar(o, "lista.docx", b"PK", "", "Ana", c=c)
            # erro da IA fica na cotação para a pessoa ver
            with mock.patch.object(correspondencia, "chamar", side_effect=correspondencia.ErroIA("sem conexão")):
                ia.importar(o, "", b"", "12 cantoneira", "Ana", c=c)
                db.session.commit()
            self.assertEqual(c.ia_situacao, "erro: sem conexão")
            self.assertFalse(ia.ocupada(c))

    def test_ocupada_e_trabalho_perdido(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("X", "Ana")
            c = cotacao.nova(o, "Ana")
            ia._iniciar(c, "lendo a lista")
            self.assertTrue(ia.ocupada(c))
            with self.assertRaises(correspondencia.ErroIA):
                ia._iniciar(c, "pesquisando preços")
            c.ia_inicio -= timedelta(minutes=30)  # o servidor reiniciou no meio
            self.assertFalse(ia.ocupada(c))
            self.assertTrue(ia.situacao(c).startswith("erro"))

    def test_prioridade(self):
        with usar_empresa(self.e1):
            cant, disco, _ = self.cadastro()
            almox.estoque.movimentar(disco, 100, "cadastro", custo=Decimal(8))
            o = almox.nova_os("Galpão", "Ana", previsao=hoje() + timedelta(days=5))
            c = cotacao.nova(o, "Ana")
            a = cotacao.incluir(c, cant, Decimal(72))
            a.etapa, a.urgente = "estrutura", True
            b = cotacao.incluir(c, disco, Decimal(10))
            b.etapa = "consumivel"
            db.session.flush()
            nota_a, nivel_a, motivos_a = ia.prioridade(a, o)
            self.assertEqual((nota_a, nivel_a), (7, "alta"))  # 3 estrutura + 2 sem estoque + 1 prazo + 1 urgente
            self.assertIn("sem estoque livre", motivos_a)
            self.assertEqual(ia.prioridade(b, o)[:2], (2, "baixa"))  # consumível com estoque, só o prazo
            o.previsao = hoje() - timedelta(days=3)
            self.assertIn("OS atrasada 3 dia(s)", ia.prioridade(b, o)[2])

    def test_pesquisa_na_internet_e_mais_baratos(self):
        with usar_empresa(self.e1):
            cant, disco, _ = self.cadastro()
            e = db.session.get(Empresa, self.e1)
            e.endereco, e.uf = "Rua A, 100, Centro, Campinas", "SP"
            o = almox.nova_os("Escada", "Ana")
            c = cotacao.nova(o, "Ana")
            a = cotacao.incluir(c, cant, Decimal(60))
            b = cotacao.incluir(c, disco, Decimal(10))
            f = Fornecedor(nome="Aço Forte")
            db.session.add(f)
            db.session.flush()
            cotacao.adicionar_fornecedor(c, f)
            from erp.models import CotacaoPreco
            a.precos.append(CotacaoPreco(fornecedor_id=f.id, preco=Decimal("16"), ipi_pct=Decimal(0)))
            b.precos.append(CotacaoPreco(fornecedor_id=f.id, preco=Decimal("9"), ipi_pct=Decimal(0)))
            db.session.commit()
            pausa = resposta(blocos=[SimpleNamespace(type="server_tool_use", name="web_search")], stop="pause_turn")
            fim = resposta(blocos=[SimpleNamespace(type="tool_use", name="registrar_precos", input={"ofertas": [
                {"item_id": a.id, "loja": "Ferro Já", "url": "https://ferroja.com.br/cant", "preco_unidade_estoque": 14.5,
                 "como_anunciado": "R$ 87,00 a barra de 6 m", "observacao": "Campinas"},
                {"item_id": b.id, "loja": "Loja X", "url": "javascript:alert(1)", "preco_unidade_estoque": 11,
                 "como_anunciado": "R$ 11", "observacao": ""},
                {"item_id": 999999, "loja": "Fantasma", "url": "", "preco_unidade_estoque": 1,
                 "como_anunciado": "", "observacao": ""}]})], stop="tool_use")
            with mock.patch.object(correspondencia, "chamar", side_effect=[pausa, fim]) as chamada:
                ia.pesquisar_precos(c, None, "Ana")
                db.session.commit()
            self.assertEqual(chamada.call_count, 2)  # a pausa foi retomada
            ferramentas = chamada.call_args.kwargs["tools"]
            self.assertEqual(ferramentas[0]["type"], "web_search_20260209")
            self.assertEqual(ferramentas[0]["user_location"]["region"], "SP")
            self.assertEqual(chamada.call_args.args[1][1]["role"], "assistant")
            self.assertEqual(c.ia_situacao, "")
            self.assertIsNotNone(c.precos_web_em)
            self.assertEqual([r.loja for r in a.referencias], ["Ferro Já"])
            self.assertEqual(b.referencias[0].url, "")  # link estranho descartado
            m = ia.mais_baratos(c)
            linha_a = next(x for x in m["linhas"] if x["i"] is a)
            self.assertEqual((linha_a["melhor"]["onde"], linha_a["melhor"]["tipo"]), ("Ferro Já", "internet"))
            self.assertEqual(linha_a["economia"], Decimal(90))  # (16 − 14,50) × 60
            linha_b = next(x for x in m["linhas"] if x["i"] is b)
            self.assertEqual(linha_b["melhor"]["onde"], "Aço Forte")
            self.assertEqual(m["internet"], 1)
            # leva o preço da internet para a matriz
            forn = ia.usar_referencia(c, a.referencias[0], "Ana")
            db.session.commit()
            self.assertEqual(forn.nome, "Ferro Já")
            self.assertIn(forn.id, {x.fornecedor_id for x in c.fornecedores})
            self.assertEqual(cotacao.matriz(c)["linhas"][0]["menor"], forn.id)

    def test_telas(self):
        with usar_empresa(self.e1):
            cant, _, _ = self.cadastro()
            oid = almox.nova_os("Cobertura", "Ana").id
            db.session.commit()
        h = self.cliente_http("um@x.com")
        self.assertIn("Lista do cliente para a IA ler", h.get("/compras/cotacoes/").get_data(as_text=True))
        with mock.patch.object(correspondencia, "chamar", return_value=resposta(json.dumps(LIDA))), \
                mock.patch.object(correspondencia, "sugerir_com_ia", side_effect=ia_escolhe):
            r = h.post("/compras/cotacoes/nova", data={"_csrf": h.token, "os_id": oid,
                                                       "arquivo": (io.BytesIO(b"%PDF-1.4 x"), "lista.pdf")},
                       content_type="multipart/form-data", follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        for texto in ("Lista do cliente lida pela IA", "VIGA W 200 X 15", "pendente", "Prioridade de compra",
                      "Entrega na obra", "Pesquisar preços na internet"):
            self.assertIn(texto, html)
        with usar_empresa(self.e1):
            c = Cotacao.query.one()
            viga = CotacaoLinha.query.filter_by(descricao="VIGA W 200 X 15").one()
            cid, vid = c.id, viga.id
        r = h.post(f"/compras/cotacoes/{cid}", data={"_csrf": h.token, "acao": f"ligar-{vid}",
                                                     f"produto_{vid}": cant.id, f"qtd_linha_{vid}": "18"},
                   follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(CotacaoLinha, vid).status, "incluido")
            self.assertEqual(next(i for i in Cotacao.query.one().itens if i.produto_id == cant.id).quantidade,
                             Decimal(90))  # 72 da lista + 18 à mão
        h.post(f"/compras/cotacoes/{cid}", data={"_csrf": h.token, "acao": f"ignorar-{vid}"})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(CotacaoLinha, vid).status, "ignorado")


class FakeResp:
    def __init__(self, dados):
        self.dados = dados

    def raise_for_status(self):
        pass

    def json(self):
        return self.dados


OVERPASS = {"elements": [
    {"type": "node", "lat": -22.91, "lon": -47.06, "tags": {"name": "Ferragens Central", "shop": "hardware",
                                                           "addr:street": "Rua B", "addr:housenumber": "20",
                                                           "addr:city": "Campinas", "phone": "(19) 3333-0000"}},
    {"type": "way", "center": {"lat": -22.95, "lon": -47.10}, "tags": {"name": "Aço Campinas", "shop": "trade"}},
    {"type": "node", "lat": -22.90, "lon": -47.05, "tags": {"shop": "hardware"}},  # sem nome: fica de fora
]}


class TestLojas(BaseAlmox):
    def setUp(self):
        super().setUp()
        lojas._cache_endereco.clear()
        espera = mock.patch.object(lojas, "_espera_osm")
        espera.start()
        self.addCleanup(espera.stop)

    def test_procurar_osm(self):
        with self.app.test_request_context(), \
                mock.patch.object(lojas.requests, "get", return_value=FakeResp(
                    [{"lat": "-22.9056", "lon": "-47.0608", "display_name": "Campinas, SP"}])) as get, \
                mock.patch.object(lojas.requests, "post", return_value=FakeResp(OVERPASS)) as post:
            res = lojas.procurar("Rua A, 100, Campinas, SP", "ferragens", 10)
        self.assertNotIn("@", get.call_args.kwargs["headers"]["User-Agent"])  # sem e-mail de ninguém
        self.assertIn("around:10000", post.call_args.kwargs["data"]["data"])
        self.assertEqual([l["nome"] for l in res["lojas"]], ["Ferragens Central", "Aço Campinas"])
        self.assertLess(res["lojas"][0]["km"], res["lojas"][1]["km"])
        self.assertEqual(res["lojas"][0]["endereco"], "Rua B, 20, Campinas")
        self.assertIn("google.com/maps/search", res["lojas"][0]["mapa"])
        self.assertEqual(len(res["desenho"]["pontos"]), 2)
        self.assertEqual(res["fonte"], "OpenStreetMap")

    def test_endereco_nao_achado_e_obra(self):
        with self.app.test_request_context(), mock.patch.object(lojas.requests, "get", return_value=FakeResp([])):
            with self.assertRaises(lojas.ErroLojas):
                lojas.localizar("Lugar Nenhum, XX")
        with usar_empresa(self.e1):
            cli = Cliente(nome="Construtora", endereco="Av. Brasil", numero="500", municipio="Campinas", uf="SP")
            db.session.add(cli)
            db.session.flush()
            o = almox.nova_os("Obra", "Ana", cliente_id=cli.id)
            self.assertEqual(lojas.endereco_obra(o), "Av. Brasil 500, Campinas, SP")
            o.local_obra = "Rod. D. Pedro km 10, Campinas, SP"
            self.assertEqual(lojas.endereco_obra(o), o.local_obra)

    def test_google_quando_tem_chave(self):
        self.app.config["GOOGLE_MAPS_API_KEY"] = "chave-teste"
        lugar = {"places": [{"displayName": {"text": "Metalúrgica Sul"}, "formattedAddress": "Rua C, 1, Campinas",
                             "location": {"latitude": -22.92, "longitude": -47.07}, "rating": 4.6,
                             "nationalPhoneNumber": "(19) 4000-0000"}]}
        with self.app.test_request_context(), \
                mock.patch.object(lojas.requests, "get", return_value=FakeResp([{"lat": "-22.9", "lon": "-47.06"}])), \
                mock.patch.object(lojas.requests, "post", return_value=FakeResp(lugar)) as post:
            res = lojas.procurar("Campinas, SP", "aco", 10)
        self.assertEqual(post.call_args.args[0], lojas.GOOGLE)
        self.assertEqual(post.call_args.kwargs["headers"]["X-Goog-Api-Key"], "chave-teste")
        self.assertEqual((res["fonte"], res["lojas"][0]["nome"], res["lojas"][0]["nota"]),
                         ("Google", "Metalúrgica Sul", 4.6))

    def test_tela_e_cadastrar_fornecedor(self):
        with usar_empresa(self.e1):
            e = db.session.get(Empresa, self.e1)
            e.endereco, e.uf = "Rua A, 100, Campinas", "SP"
            o = almox.nova_os("Obra", "Ana")
            c = cotacao.nova(o, "Ana")
            db.session.commit()
            cid = c.id
        h = self.cliente_http("um@x.com")
        with mock.patch.object(lojas.requests, "get", return_value=FakeResp([{"lat": "-22.9", "lon": "-47.06",
                                                                             "display_name": "Campinas"}])), \
                mock.patch.object(lojas.requests, "post", return_value=FakeResp(OVERPASS)):
            html = h.get(f"/compras/cotacoes/{cid}/lojas?origem=empresa&tipo=ferragens&raio=10").get_data(as_text=True)
        self.assertIn("Ferragens Central", html)
        self.assertIn("<svg class=\"mapa-lojas\"", html)
        self.assertNotIn("style=", html.split("<main")[-1] if "<main" in html else html)  # CSP: nada de style inline
        sem = h.get(f"/compras/cotacoes/{cid}/lojas?origem=obra").get_data(as_text=True)
        self.assertIn("Informe o endereço da obra", sem)
        h.post(f"/compras/cotacoes/{cid}/lojas/fornecedor",
               data={"_csrf": h.token, "nome": "Ferragens Central", "telefone": "(19) 3333-0000",
                     "endereco": "Rua B, 20, Campinas", "cidade": "Campinas", "km": "1.2", "origem": "empresa"})
        with usar_empresa(self.e1):
            f = Fornecedor.query.filter_by(nome="Ferragens Central").one()
            self.assertEqual((f.telefone, f.cidade), ("(19) 3333-0000", "Campinas"))
            self.assertIn(f.id, {x.fornecedor_id for x in db.session.get(Cotacao, cid).fornecedores})
        h.post(f"/compras/cotacoes/{cid}/local-obra", data={"_csrf": h.token, "local_obra": "Rua da Obra, 5, Campinas"})
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(Cotacao, cid).os.local_obra, "Rua da Obra, 5, Campinas")
