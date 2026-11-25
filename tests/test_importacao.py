"""Importação por planilha: produtos (com saldo e custo), saldos, clientes e fornecedores; tudo ou nada; tela."""
import io
from decimal import Decimal

from openpyxl import Workbook, load_workbook

from erp.models import Categoria, Cliente, Fornecedor, MovimentoEstoque, Produto, Usuario, db
from erp.services import importacao as imp
from erp.tenant import usar_empresa
from tests.test_erp import Base


def xlsx(linhas):
    wb = Workbook()
    for linha in linhas:
        wb.active.append(linha)
    saida = io.BytesIO()
    wb.save(saida)
    return saida.getvalue()


class TestImportacao(Base):
    def rodar(self, tipo, linhas, gravar=True, nome="p.xlsx"):
        conteudo = xlsx(linhas) if nome.endswith(".xlsx") else linhas
        lidas, _ = imp.ler(conteudo, nome, tipo)
        return imp.importar(tipo, lidas, "Teste", gravar=gravar)

    def test_produtos_novos_com_saldo_e_custo(self):
        with usar_empresa(self.e1):
            r = self.rodar("produtos", [
                ["Código", "Nome", "Unidade", "Categoria", "Tipo", "Preço de venda", "NCM", "Saldo", "Custo unitário"],
                ["CANT-1", "Cantoneira 1x1/8", "MT", "Aço", "Matéria-prima", "25,90", 72161000, 36, "11,40"],
                ["DISCO", "Disco de corte 7\"", "pç", "Consumíveis", "consumivel", 12.5, "", "", ""],
            ])
            self.assertEqual((r.novos, r.atualizados, r.erros), (2, 0, []))
            self.assertTrue(r.gravado)
            p = Produto.query.filter_by(codigo="CANT-1").one()
            self.assertEqual((p.unidade, p.tipo, p.ncm, p.preco), ("M", "materia_prima", "72161000", Decimal("25.90")))
            self.assertEqual((p.estoque, p.custo_medio, p.categoria.nome), (Decimal(36), Decimal("11.40"), "Aço"))
            m = MovimentoEstoque.query.filter_by(produto_id=p.id).one()
            self.assertEqual((m.tipo, m.quantidade, m.custo_unitario), ("cadastro", Decimal(36), Decimal("11.40")))
            d = Produto.query.filter_by(codigo="DISCO").one()
            self.assertEqual((d.unidade, d.tipo, d.estoque), ("PC", "consumivel", 0))
            self.assertEqual(Categoria.query.count(), 2)
        with usar_empresa(self.e2):  # a outra empresa não vê nada
            self.assertEqual(Produto.query.count(), 0)

    def test_atualiza_so_o_que_veio_preenchido(self):
        with usar_empresa(self.e1):
            self.rodar("produtos", [["Código", "Nome", "Preço de venda", "Estoque mínimo"],
                                    ["P1", "Parafuso", "1,00", 50]])
            r = self.rodar("produtos", [["Código", "Nome", "Preço de venda", "Estoque mínimo"],
                                        ["P1", "", "1,20", ""]])
            self.assertEqual((r.novos, r.atualizados), (0, 1))
            p = Produto.query.filter_by(codigo="P1").one()
            self.assertEqual((p.nome, p.preco, p.estoque_minimo), ("Parafuso", Decimal("1.20"), Decimal(50)))

    def test_tudo_ou_nada(self):
        with usar_empresa(self.e1):
            r = self.rodar("produtos", [["Código", "Nome", "Unidade", "NCM"],
                                        ["A", "Bom", "UN", ""],
                                        ["B", "Unidade ruim", "BALDE", ""],
                                        ["C", "NCM ruim", "UN", "123"],
                                        ["A", "Repetido", "UN", ""]])
            self.assertFalse(r.gravado)
            self.assertEqual([n for n, _ in r.erros], [3, 4, 5])
            self.assertIn("BALDE", r.erros[0][1])
            self.assertEqual(Produto.query.count(), 0)
            # conferir não grava, mesmo sem erro
            r = self.rodar("produtos", [["Nome"], ["Só conferindo"]], gravar=False)
            self.assertEqual((r.novos, r.erros, r.gravado), (1, [], False))
            self.assertEqual(Produto.query.count(), 0)

    def test_saldos_acerta_o_estoque(self):
        with usar_empresa(self.e1):
            self.rodar("produtos", [["Código", "Nome", "Saldo"], ["X", "Chapa 3mm", 10]])
            r = self.rodar("saldos", [["Código", "Nome", "Saldo", "Custo unitário"],
                                      ["X", "", "7,5", "200"],
                                      ["", "chapa 3MM", "8", ""],
                                      ["NAO", "", "1", ""]])
            self.assertEqual(len(r.erros), 2)  # chapa repetida (achada pelo nome) e produto que não existe
            self.assertIn("não está cadastrado", r.erros[1][1])
            r = self.rodar("saldos", [["Código", "Saldo", "Custo unitário"], ["X", "7,5", "200"]])
            self.assertTrue(r.gravado)
            p = Produto.query.filter_by(codigo="X").one()
            self.assertEqual((p.estoque, p.custo_medio), (Decimal("7.5"), Decimal(200)))
            self.assertEqual([m.quantidade for m in MovimentoEstoque.query.filter_by(produto_id=p.id)
                              .order_by(MovimentoEstoque.id)], [Decimal(10), Decimal("-2.5")])

    def test_clientes_e_fornecedores(self):
        with usar_empresa(self.e1):
            r = self.rodar("clientes", [["Razão social", "CNPJ", "CEP", "Cidade", "UF", "Limite"],
                                        ["Construtora X", 11222333000181, 1310100, "São Paulo", "sp", "5.000,00"],
                                        ["Fulano", "123.456.789-00", "", "", "", ""]])
            self.assertEqual(len(r.erros), 1)  # CPF inválido
            self.assertIn("inválido", r.erros[0][1])
            r = self.rodar("clientes", [["Nome", "CPF/CNPJ", "CEP", "Cidade", "UF", "Limite de crédito"],
                                        ["Construtora X", 11222333000181, 1310100, "São Paulo", "sp", "5.000,00"]])
            c = Cliente.query.one()
            self.assertEqual((c.documento, c.cep, c.uf, c.limite_credito),
                             ("11222333000181", "01310100", "SP", Decimal(5000)))
            r = self.rodar("clientes", [["CPF/CNPJ", "Telefone"], ["11.222.333/0001-81", "(11) 9999"]])
            self.assertEqual((r.novos, r.atualizados), (0, 1))
            self.assertEqual((Cliente.query.one().telefone, Cliente.query.one().nome), ("(11) 9999", "Construtora X"))
            r = self.rodar("fornecedores", "Nome;Frete %;UF\nAços Y;3,5;MG\n".encode("cp1252"), nome="f.csv")
            self.assertTrue(r.gravado)
            f = Fornecedor.query.one()
            self.assertEqual((f.nome, f.frete_pct, f.uf), ("Aços Y", Decimal("3.5"), "MG"))

    def test_arquivo_ruim(self):
        with self.assertRaises(imp.ErroArquivo):
            imp.ler(b"qualquer coisa", "x.pdf", "produtos")
        with self.assertRaises(imp.ErroArquivo):
            imp.ler(xlsx([["Coluna", "Outra"], ["a", "b"]]), "x.xlsx", "produtos")

    def test_modelo_tem_os_titulos(self):
        wb = load_workbook(io.BytesIO(imp.modelo("produtos")))
        titulos = [c.value for c in wb.worksheets[0][1]]
        self.assertEqual(titulos[:2], ["Código", "Nome"])
        self.assertEqual(wb.worksheets[0].max_row, 1)  # sem linha de exemplo para ser importada sem querer
        lidas, ignoradas = imp.ler(imp.modelo("clientes"), "m.xlsx", "clientes")
        self.assertEqual((lidas, ignoradas), ([], []))

    def test_tela_e_permissoes(self):
        c = self.cliente_http()
        self.assertIn("Importar planilha", c.get("/importar").get_data(as_text=True))
        r = c.get("/importar/modelo/produtos")
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheet", r.mimetype)
        token = c.token
        arq = xlsx([["Nome", "Saldo"], ["Pela tela", 3]])
        r = c.post("/importar/produtos", data={"_csrf": token, "acao": "conferir",
                                               "arquivo": (io.BytesIO(arq), "p.xlsx")},
                   content_type="multipart/form-data")
        self.assertIn("Tudo certo", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            self.assertEqual(Produto.query.count(), 0)
        r = c.post("/importar/produtos", data={"_csrf": token, "acao": "importar",
                                               "arquivo": (io.BytesIO(arq), "p.xlsx")},
                   content_type="multipart/form-data")
        self.assertIn("gravados", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            self.assertEqual(Produto.query.one().estoque, Decimal(3))
            # vendedor: não importa produtos
            v = Usuario(nome="Vend", email="vend@x.com", papel="vendedor", empresa_id=self.e1)
            v.definir_senha("senha12345")
            db.session.add(v)
            db.session.commit()
        c2 = self.cliente_http("vend@x.com")
        self.assertEqual(c2.get("/importar/modelo/produtos").status_code, 404)
        html = c2.get("/importar").get_data(as_text=True)  # vendedor cadastra clientes: só essa aba
        self.assertIn("tipo=clientes", html)
        self.assertNotIn("tipo=produtos", html)
        self.assertNotIn("tipo=saldos", html)
