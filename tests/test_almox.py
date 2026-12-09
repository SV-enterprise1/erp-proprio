"""Almoxarifado e produção: OS, saída com responsável e troca, aço fracionado com retalhos, compras ligadas à OS,
cotação comparativa, importação de XML de fornecedor (com a SEFAZ simulada), conciliação OFX, saneamento do
contas a receber, alertas e auditoria do estoque."""
from datetime import timedelta
from decimal import Decimal

from werkzeug.datastructures import MultiDict

from erp import amostras
from erp.models import (Cliente, Compra, Fornecedor, Lancamento, LancamentoHistorico, MovimentoEstoque, NotaEntrada,
                        Produto, ProdutoApelido, Retalho, Usuario, db)
from erp.services import (almox, banco, compras, correspondencia, cotacao, entrada, nfe_provedores as prov,
                          saneamento)
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_nfe import BaseNfe, ProvedorTeste


class BaseAlmox(BaseNfe):
    def material(self, **kw):
        dados = {"nome": "Cantoneira", "descricao_tecnica": 'CANTONEIRA L 1" X 1/8" ASTM A36 6M', "unidade": "M",
                 "tipo": "materia_prima", "formato": "longo", "comprimento_padrao": Decimal(6),
                 "peso_unitario": Decimal("1.2"), "preco": Decimal(0), "estoque": Decimal(0)}
        dados.update(kw)
        p = Produto(**dados)
        db.session.add(p)
        db.session.flush()
        return p

    def usuario(self, papel, email):
        u = Usuario(nome=papel.title(), email=email, papel=papel, empresa_id=self.e1)
        u.definir_senha("senha12345")
        db.session.add(u)
        db.session.commit()


class TestAlmoxarifado(BaseAlmox):
    def test_saida_com_responsavel_troca_e_resumo_da_os(self):
        with usar_empresa(self.e1):
            o = almox.nova_os("Estrutura do mezanino", "Ana")
            disco = self.material(nome="Disco de corte 7", descricao_tecnica="DISCO DE CORTE 7 X 1/16 X 7/8",
                                  unidade="UN", tipo="consumivel", formato="", exige_troca=True,
                                  comprimento_padrao=None, peso_unitario=None)
            almox.estoque.movimentar(disco, 10, "cadastro", custo=Decimal("8.50"))
            disco.custo_medio = Decimal("8.50")
            with self.assertRaises(almox.ErroAlmox):  # troca: sem o gasto não sai
                almox.retirar(o, disco, 2, "João Soldador", "Ana", gasto_devolvido=1)
            with self.assertRaises(almox.ErroAlmox):  # sem saldo não sai (nada de saldo negativo)
                almox.retirar(o, disco, 50, "João Soldador", "Ana", gasto_devolvido=50)
            almox.retirar(o, disco, 2, "João Soldador", "Ana", gasto_devolvido=2)
            almox.devolver(o, disco, 1, "João Soldador", "Ana")
            db.session.commit()
            self.assertEqual(disco.estoque, 9)
            m = MovimentoEstoque.query.filter_by(tipo="retirada").one()
            self.assertEqual((m.colaborador.nome, m.autor, m.os_id, m.gasto_devolvido), ("João Soldador", "Ana", o.id, 2))
            r = almox.resumo_os(o)
            self.assertEqual((r["itens"][0]["consumo"], r["custo_consumo"]), (1, Decimal("8.50")))
            almox.encerrar(o, "Ana")
            with self.assertRaises(almox.ErroAlmox):  # OS encerrada não recebe material
                almox.retirar(o, disco, 1, "João", "Ana", gasto_devolvido=1)
            self.assertIn("OS encerrada", o.eventos[-1].texto)

    def test_aco_fracionado_conversao_e_retalhos(self):
        with usar_empresa(self.e1):
            p = self.material()
            self.assertEqual(almox.fator_sugerido(p, "BR")[0], 6)
            self.assertEqual(almox.fator_sugerido(p, "KG")[0], Decimal("0.833333"))
            self.assertIsNone(almox.fator_sugerido(self.material(nome="X", peso_unitario=None), "KG")[0])
            almox.estoque.movimentar(p, 12, "cadastro")  # 2 barras
            o = almox.nova_os("Portão", "Ana")
            almox.retirar(o, p, Decimal("3.5"), "Carlos", "Ana", sobra={"comprimento": Decimal("2.4"), "localizacao": "rack 1"})
            ret = Retalho.query.one()
            self.assertEqual((ret.quantidade, ret.os_origem_id), (Decimal("2.4"), o.id))
            self.assertEqual(p.estoque, Decimal("8.5"))
            frac = almox.situacao_fracionada(p)
            self.assertEqual((frac["em_retalho"], frac["pecas"]), (Decimal("2.4"), Decimal("1.0")))
            # usa o retalho: corta 2 m, sobra 0,3 m de retalho e 0,1 m vira perda de corte
            almox.retirar(o, p, 2, "Carlos", "Ana", retalho=ret, sobra={"comprimento": Decimal("0.3")})
            self.assertEqual(ret.status, "usado")
            self.assertEqual(p.estoque, Decimal("6.4"))
            chapa = self.material(nome="Chapa", formato="plano", unidade="M2", comprimento_padrao=Decimal(3),
                                  largura_padrao=Decimal("1.2"), peso_unitario=almox.peso_chapa(Decimal("4.75")))
            self.assertEqual(chapa.peso_unitario, Decimal("37.2875"))
            self.assertEqual(almox.fator_sugerido(chapa, "CH")[0], Decimal("3.6"))

    def test_permissoes_e_telas(self):
        with usar_empresa(self.e1):
            self.usuario("estoquista", "compras@x.com")
            self.usuario("almoxarife", "almox@x.com")
            p = self.material(estoque=Decimal(6))
            o = almox.nova_os("Reforma", "Ana")
            db.session.commit()
            pid, oid = p.id, o.id
        comprador = self.cliente_http("compras@x.com")
        r = comprador.get("/almoxarifado/saida")
        self.assertEqual(r.status_code, 302)  # só almoxarife/supervisor/gerente/dono lançam saída
        self.assertEqual(comprador.get("/estoque/").status_code, 200)  # mas consulta o saldo
        almoxarife = self.cliente_http("almox@x.com")
        html = almoxarife.get(f"/almoxarifado/saida?produto={pid}&os={oid}").get_data(as_text=True)
        self.assertIn("Sobrou retalho", html)
        r = almoxarife.post("/almoxarifado/saida", data={"produto": pid, "os": oid, "tipo": "retirada",
                                                         "quantidade": "1,5", "quem": "Pedro", "_csrf": almoxarife.token})
        self.assertEqual(r.status_code, 302)
        with usar_empresa(self.e1):
            self.assertEqual(db.session.get(Produto, pid).estoque, Decimal("4.5"))
        dono = self.cliente_http()
        for url in ("/os", f"/os/{oid}", f"/os/{oid}/imprimir", "/almoxarifado/retalhos", "/estoque/auditoria",
                    f"/produtos/{pid}", "/compras/cotacoes/", "/compras/notas/", "/financeiro/banco/",
                    "/financeiro/saneamento", "/financeiro/alertas", "/compras/sugestao", "/compras/", "/painel"):
            self.assertEqual(dono.get(url).status_code, 200, url)
        self.assertIn("Pedro", dono.get(f"/os/{oid}").get_data(as_text=True))

    def test_pdv_desligado_some_do_menu(self):
        with usar_empresa(self.e1):
            self.u1.empresa.usa_pdv = False
            db.session.commit()
        c = self.cliente_http()
        self.assertNotIn("Abrir PDV", c.get("/painel").get_data(as_text=True))
        self.assertEqual(c.get("/pdv").status_code, 302)

    def test_auditoria_acha_saldo_sem_kardex(self):
        with usar_empresa(self.e1):
            p = self.material(estoque=Decimal(0))
            almox.estoque.movimentar(p, 10, "cadastro")
            p.estoque = Decimal(5000)  # saldo fictício (sistema antigo)
            p.custo_medio = Decimal(2000)
            db.session.commit()
            r = almox.auditoria()
            self.assertEqual([x["p"] for x in r["divergentes"]], [p])
            self.assertEqual(r["maiores"][0]["p"], p)
            almox.acertar_pelo_kardex(p, "Ana")
            self.assertEqual(p.estoque, 10)
            self.assertEqual(almox.auditoria()["divergentes"], [])


class TestComprasPorOS(BaseAlmox):
    def test_compra_exige_os_e_entra_no_resumo(self):
        with usar_empresa(self.e1):
            f = Fornecedor(nome="Aços Exemplo", documento="11222333000181")
            db.session.add(f)
            p = self.material()
            o = almox.nova_os("Galpão", "Ana")
            db.session.commit()
            fid, oid = f.id, o.id
        c = self.cliente_http()
        c.post("/compras/nova", data={"fornecedor_id": fid, "_csrf": c.token})
        with usar_empresa(self.e1):
            self.assertEqual(Compra.query.count(), 0)  # sem OS não cria
        c.post("/compras/nova", data={"fornecedor_id": fid, "os_id": oid, "_csrf": c.token})
        with usar_empresa(self.e1):
            compra = Compra.query.one()
            self.assertEqual(compra.os_id, oid)
            compras.incluir(compra, p, 12).preco = Decimal("9.50")
            ok, _ = compras.receber(compra, {})
            self.assertTrue(ok)
            r = almox.resumo_os(compra.os)
            self.assertEqual((r["itens"][0]["comprado"], r["itens"][0]["saldo"]), (12, 12))

    def test_cotacao_compara_e_gera_pedidos(self):
        with usar_empresa(self.e1):
            f1, f2 = Fornecedor(nome="Usina"), Fornecedor(nome="Revenda local")
            db.session.add_all([f1, f2])
            cant = self.material()
            chapa = self.material(nome="Chapa 3/16", descricao_tecnica='CHAPA FINA QUENTE 3/16" ASTM A36 1,20 X 3,00M',
                                  formato="plano", unidade="KG")
            o = almox.nova_os("Galpão", "Ana")
            cot = cotacao.nova(o, "Ana")
            n, faltando = cotacao.ler_lista(cot, "12 barra L 1x1/8 A36\nchapa ch a36 3/16 1200x3000 ; 300\n5 parafuso sextavado")
            self.assertEqual((n, faltando), (2, ["5 parafuso sextavado"]))
            cotacao.adicionar_fornecedor(cot, f1)
            cotacao.adicionar_fornecedor(cot, f2)
            db.session.flush()
            ic, ich = cot.itens
            erro = cotacao.salvar(cot, MultiDict({
                f"preco_{ic.id}_{f1.id}": "10,00", f"preco_{ic.id}_{f2.id}": "9,00",
                f"preco_{ich.id}_{f1.id}": "6,50", f"ipi_{ich.id}_{f1.id}": "5", f"preco_{ich.id}_{f2.id}": "7,00",
                f"frete_{f1.id}": "50"}))
            self.assertIsNone(erro)
            m = cotacao.matriz(cot)
            self.assertEqual([l["menor"] for l in m["linhas"]], [f2.id, f1.id])
            self.assertEqual(m["escolhido_total"], Decimal("108.00") + Decimal("2047.50") + 50)
            pedidos = cotacao.gerar_pedidos(cot, "Ana")
            self.assertEqual({p.fornecedor_id for p in pedidos}, {f1.id, f2.id})
            self.assertTrue(all(p.os_id == o.id for p in pedidos))
            self.assertEqual(cot.status, "fechada")
            pedido_f1 = next(p for p in pedidos if p.fornecedor_id == f1.id)
            self.assertEqual((pedido_f1.itens[0].preco, pedido_f1.frete), (Decimal("6.5"), 50))
            db.session.commit()
            ids = [p.id for p in pedidos]
        http = self.cliente_http("um@x.com")
        for pid in ids:  # a tela do pedido gerado pela cotação abre
            self.assertEqual(http.get(f"/compras/{pid}").status_code, 200)


class TestNotaDeFornecedor(BaseAlmox):
    ITENS = [("4471", "BARRA L 1X1/8 A36 6MT", "72162100", "KG", "60.0000", "8.50", "25.50"),
             ("9001", "DISCO CORTE 7 X 1/16 X 7/8 INOX", "68042211", "UN", "25.0000", "6.20", "0")]

    def preparar(self):
        self.configurar(cnpj="11444777000161")
        f = Fornecedor(nome="Aços Exemplo", documento="11222333000181")
        db.session.add(f)
        cant = self.material()
        disco = self.material(nome="Disco de corte 7 pol", descricao_tecnica="DISCO DE CORTE 7 X 1/16 X 7/8",
                              unidade="UN", tipo="consumivel", formato="", comprimento_padrao=None, peso_unitario=None)
        o = almox.nova_os("Galpão", "Ana")
        db.session.commit()
        return f, cant, disco, o

    def test_importa_confere_converte_e_aprende(self):
        with usar_empresa(self.e1):
            f, cant, disco, o = self.preparar()
            xml = amostras.xml_nfe(1501, self.ITENS, duplicatas=[(hoje() + timedelta(days=28), "300"),
                                                                 (hoje() + timedelta(days=56), "390.50")])
            novas, repetidas, erros = entrada.importar_arquivo("nota.xml", xml.encode(), "Ana")
            self.assertEqual((novas, repetidas, erros), (1, 0, []))
            self.assertEqual(entrada.importar_arquivo("nota.xml", xml.encode())[:2], (0, 1))
            db.session.commit()  # como a tela faz depois de importar
            nota = NotaEntrada.query.one()
            self.assertEqual((nota.fornecedor_id, nota.valor), (f.id, Decimal("690.50")))
            dados, linhas, avisos = entrada.conferencia(nota)
            self.assertEqual(avisos, [])
            self.assertEqual([l["produto"] for l in linhas], [cant, disco])  # pela descrição técnica
            self.assertEqual(linhas[0]["fator"], Decimal("0.833333"))  # kg -> metro (1,2 kg/m)
            with self.assertRaises(entrada.ErroEntrada):  # sem OS não entra
                entrada.lancar(nota, MultiDict({"produto_1": cant.id, "fator_1": "0,833333",
                                                "produto_2": disco.id, "fator_2": "1"}))
            db.session.rollback()
            c = entrada.lancar(nota, MultiDict({"produto_1": cant.id, "fator_1": "0,833333", "produto_2": disco.id,
                                                "fator_2": "1", "os_id": o.id, "lembrar": "1"}), "Ana")
            db.session.commit()
            self.assertEqual((cant.estoque, disco.estoque), (Decimal("50"), Decimal("25")))
            self.assertEqual(cant.custo_medio, Decimal("10.71"))  # (510 + 25,50 IPI) / 50 m
            self.assertEqual((c.os_id, c.status, c.chave_nfe, nota.status), (o.id, "recebida", nota.chave, "lancada"))
            pagar = Lancamento.query.filter_by(tipo="pagar").order_by(Lancamento.vencimento).all()
            self.assertEqual([l.valor for l in pagar], [Decimal("300"), Decimal("390.50")])
            self.assertEqual((pagar[0].documento, pagar[0].data_emissao), ("1501", hoje()))
            self.assertEqual(ProdutoApelido.query.count(), 2)
            # a próxima nota com outra descrição, mas o mesmo código do fornecedor, entra sozinha e com o mesmo fator
            xml2 = amostras.xml_nfe(1502, [("4471", "CANTONEIRA ABAS IGUAIS 25,4X3,17", "72162100", "KG", "120", "8.40", "0")])
            entrada.importar_arquivo("n2.xml", xml2.encode())
            nota2 = NotaEntrada.query.filter_by(numero=1502).one()
            _, linhas, _ = entrada.conferencia(nota2)
            self.assertEqual((linhas[0]["produto"], linhas[0]["fator"], linhas[0]["origem"]),
                             (cant, Decimal("0.833333"), "código do fornecedor já ligado"))

    def test_outro_destinatario_avisa_e_tela_abre(self):
        with usar_empresa(self.e1):
            self.preparar()
            entrada.importar_arquivo("x.xml", amostras.xml_nfe(7, self.ITENS, destinatario="99888777000166").encode())
            nid = NotaEntrada.query.one().id
            _, _, avisos = entrada.conferencia(NotaEntrada.query.one())
            self.assertTrue(any("não é o desta empresa" in a for a in avisos))
            db.session.commit()
        c = self.cliente_http()
        html = c.get(f"/compras/notas/{nid}").get_data(as_text=True)
        self.assertIn("BARRA L 1X1/8 A36 6MT", html)
        self.assertIn("Dar entrada", html)

    def test_busca_na_sefaz_respeita_a_espera(self):
        with usar_empresa(self.e1):
            self.preparar()
            xml = amostras.xml_nfe(88, self.ITENS)
            resumo = (f'<resNFe xmlns="{prov.NS}"><chNFe>{amostras.chave("55666777000199", 90)}</chNFe>'
                      '<CNPJ>55666777000199</CNPJ><xNome>REVENDA</xNome><dhEmi>2026-11-10T10:00:00-03:00</dhEmi>'
                      '<vNF>150.00</vNF><cSitNFe>1</cSitNFe></resNFe>')
            chamadas = []

            def distribuicao(self_, uf, ambiente, cnpj, ult_nsu=0, chave=None):
                chamadas.append(chave or ult_nsu)
                if chave:
                    return {"cstat": "138", "motivo": "", "ult_nsu": "3", "max_nsu": "3",
                            "docs": [{"nsu": "3", "schema": "procNFe_v4.00.xsd",
                                      "xml": amostras.xml_nfe(90, self.ITENS, emitente=("55666777000199", "REVENDA"))}]}
                return {"cstat": "138", "motivo": "Documentos localizados", "ult_nsu": "2", "max_nsu": "2",
                        "docs": [{"nsu": "1", "schema": "procNFe_v4.00.xsd", "xml": xml},
                                 {"nsu": "2", "schema": "resNFe_v1.01.xsd", "xml": resumo}]}

            def manifestar(self_, uf, ambiente, cnpj, chave, operacao=2):
                chamadas.append(("ciencia", chave))
                return prov.Resposta(ok=True, status="registrado", cstat="135")
            ProvedorTeste.distribuicao, ProvedorTeste.manifestar = distribuicao, manifestar
            try:
                ok, msg = entrada.buscar_na_sefaz("Ana")
                self.assertTrue(ok, msg)
                self.assertEqual(NotaEntrada.query.filter_by(status="pendente").count(), 1)
                res = NotaEntrada.query.filter_by(status="resumo").one()
                self.assertFalse(entrada.buscar_na_sefaz()[0])  # SEFAZ: esperar 1 hora
                ok, msg = entrada.baixar_xml(res, "Ana")
                self.assertTrue(ok, msg)
                self.assertEqual((res.status, res.manifestada), ("pendente", True))
                self.assertIn(("ciencia", res.chave), chamadas)
            finally:
                del ProvedorTeste.distribuicao, ProvedorTeste.manifestar


class TestCorrespondencia(BaseAlmox):
    def test_abreviacoes_e_medidas(self):
        with usar_empresa(self.e1):
            cant = self.material()
            self.material(nome="Cantoneira 3/16", descricao_tecnica='CANTONEIRA L 1" X 3/16" ASTM A36 6M')
            chapa = self.material(nome="Chapa", descricao_tecnica='CHAPA FINA QUENTE 3/16" ASTM A36 1,20 X 3,00M',
                                  formato="plano", unidade="M2")
            l = correspondencia.candidatos("BARRA L 1X1/8 A36 6MT")
            self.assertEqual(correspondencia.automatico(l), cant)
            self.assertEqual(correspondencia.candidatos("CH A36 3/16 1200X3000")[0][0], chapa)
            self.assertIsNone(correspondencia.automatico(correspondencia.candidatos("BARRA L 1X1/4 A36")))

    def test_ia_sugere_so_entre_os_candidatos(self):
        with usar_empresa(self.e1):
            cant = self.material()
            self.app.config["IA_LIGADA"] = True
            original = correspondencia._pedir
            correspondencia._pedir = lambda *a, **k: (
                '{"itens": [{"indice": 1, "produto_id": %d, "confianca": "alta", "motivo": "mesma medida"},'
                ' {"indice": 2, "produto_id": 999, "confianca": "alta", "motivo": "inventado"}]}' % cant.id)
            try:
                r = correspondencia.sugerir_com_ia([{"indice": 1, "descricao": "PERFIL L 25X3", "unidade": "KG"},
                                                    {"indice": 2, "descricao": "OUTRA COISA", "unidade": "UN"}])
            finally:
                correspondencia._pedir = original
            self.assertEqual(list(r), [1])
            self.assertEqual(r[1][0], cant)


class TestFinanceiro(BaseAlmox):
    def titulo(self, valor, venc, cliente=None, desc="Serviço"):
        l = Lancamento(tipo="receber", descricao=desc, valor=Decimal(valor), vencimento=venc, cliente=cliente)
        db.session.add(l)
        db.session.flush()
        return l

    def test_ofx_baixa_sozinho_o_que_e_claro(self):
        with usar_empresa(self.e1):
            cli = Cliente(nome="Construtora Horizonte", documento="12345678000190")
            db.session.add(cli)
            d = hoje()
            unico = self.titulo("1500.00", d - timedelta(days=2), cli)
            a = self.titulo("800.00", d, Cliente(nome="Fulano"))
            b = self.titulo("800.00", d + timedelta(days=1), Cliente(nome="Beltrano"))
            tarifa_conta = banco.ContaBancaria(nome="C6", banco="C6 Bank")
            db.session.add(tarifa_conta)
            db.session.flush()
            arquivo = amostras.ofx([("A1", d, "1500.00", "PIX RECEBIDO CONSTRUTORA HORIZONTE"),
                                    ("A2", d, "800.00", "PIX RECEBIDO"),
                                    ("A3", d, "-12.90", "TARIFA PACOTE")], saldo="25000.00")
            r = banco.importar(tarifa_conta, arquivo.encode(), "Ana")
            self.assertEqual((r["novas"], r["automaticas"]), (3, 1))
            self.assertEqual((unico.pago_em, unico.forma), (d, "pix"))
            self.assertIsNone(a.pago_em)  # dois títulos de 800: fica para escolher
            self.assertEqual(banco.importar(tarifa_conta, arquivo.encode())["novas"], 0)
            self.assertEqual(tarifa_conta.saldo, Decimal("25000.00"))
            x800, xtarifa = (banco.ExtratoLinha.query.filter_by(fitid=f).one() for f in ("A2", "A3"))
            self.assertEqual(banco.candidatos(x800)[0][:2], [a, b])
            banco.baixar(x800, b, "Ana")
            banco.criar_lancamento(xtarifa, "Tarifa C6", "Tarifas bancárias", "Ana")
            self.assertEqual(b.pago_em, d)
            self.assertEqual(Lancamento.query.filter_by(tipo="pagar").one().valor_pago, Decimal("12.90"))
            banco.desfazer(x800, "Ana")
            self.assertIsNone(b.pago_em)
            db.session.commit()

    def test_saneamento_e_alertas(self):
        with usar_empresa(self.e1):
            d = hoje()
            cli = Cliente(nome="Cliente antigo")
            db.session.add(cli)
            for n in range(10):
                self.titulo("1000", d + timedelta(days=10 + n), cli)
            dup1 = self.titulo("2000", d - timedelta(days=400), cli, "Fatura velha")
            dup2 = self.titulo("2000", d - timedelta(days=400), cli, "Fatura velha")
            irreal = self.titulo("499000", d - timedelta(days=30), cli, "Importado do sistema antigo")
            r = saneamento.auditoria_receber()
            self.assertEqual(set(r["grupos"]["duplicados"]), {dup1, dup2})
            self.assertEqual(r["grupos"]["fora_do_padrao"], [irreal])
            self.assertEqual(r["faixas"]["mais180"]["valor"], Decimal(4000))
            self.assertIsNotNone(saneamento.sanear(irreal, "cancelar", {"motivo": "curto"}, "Ana"))
            self.assertIsNone(saneamento.sanear(irreal, "cancelar", {"motivo": "Valor irreal do sistema antigo"}, "Ana"))
            self.assertIsNone(saneamento.sanear(dup1, "baixa_antiga", {"motivo": "Recebido em 2025 conforme extrato",
                                                                         "pago_em": str(d - timedelta(days=380))}, "Ana"))
            self.assertIsNone(saneamento.sanear(dup2, "valor", {"motivo": "Valor correto conforme NF", "valor": "1.800,00"}, "Ana"))
            db.session.commit()
            self.assertEqual(Lancamento.query.filter_by(descricao="Importado do sistema antigo").count(), 0)
            self.assertEqual(dup2.valor, Decimal("1800.00"))
            h = LancamentoHistorico.query.order_by(LancamentoHistorico.id).all()
            self.assertEqual([x.acao for x in h], ["cancelado", "baixa_antiga", "valor"])
            self.assertIn("499000.00", h[0].antes)
            # alerta: saldo do banco não cobre o que vence
            conta = banco.ContaBancaria(nome="Itaú", saldo=Decimal(500), saldo_em=d)
            db.session.add(conta)
            db.session.add(Lancamento(tipo="pagar", descricao="Gerdau", valor=Decimal(3000), vencimento=d + timedelta(days=3)))
            db.session.commit()
            a = saneamento.alertas()
            self.assertEqual(a["negativo_em"][0], d + timedelta(days=3))
            self.assertEqual(a["pagar"]["semana_total"], Decimal(3000))
