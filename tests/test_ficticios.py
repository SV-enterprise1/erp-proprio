"""Notas e extratos fictícios no jeito de fornecedores e bancos reais (exemplos/gerar_ficticios.py): usina em mm e
kg, revenda abreviada em polegada e bitola, loja de solda com caixa e lata, Itaú (OFX 1 com vírgula) e C6 (OFX 2)."""
import importlib.util
import os
from decimal import Decimal

from erp.models import ContaBancaria, ExtratoLinha, Lancamento, NotaEntrada, db
from erp.services import banco, entrada
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox

_caminho = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "exemplos", "gerar_ficticios.py")
_spec = importlib.util.spec_from_file_location("gerar_ficticios", _caminho)
fic = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fic)


class TestNotasFicticias(BaseAlmox):
    def cadastro(self):
        self.configurar(cnpj=fic.EMPRESA)
        from erp.demo import MATERIAIS
        from erp.models import Produto
        for (nome, tec, un, tipo, fmt, comp, larg, peso, custo, ncm, troca, minimo) in MATERIAIS:
            db.session.add(Produto(nome=nome, descricao_tecnica=tec.upper(), unidade=un, tipo=tipo, formato=fmt,
                                   comprimento_padrao=Decimal(comp) if comp else None,
                                   largura_padrao=Decimal(larg) if larg else None,
                                   peso_unitario=Decimal(peso) if peso else None, preco=0, estoque=0))
        db.session.commit()

    def conferir(self, arquivo):
        entrada.importar_arquivo(arquivo, fic.NOTAS[arquivo].encode())
        n = NotaEntrada.query.order_by(NotaEntrada.id.desc()).first()
        _, linhas, avisos = entrada.conferencia(n)
        return [(l["produto"].nome if l["produto"] else None,
                 (l["it"]["quantidade"] * l["fator"]).quantize(Decimal("0.001")) if l["fator"] else None)
                for l in linhas], avisos

    def test_usina_em_mm_e_kg(self):
        with usar_empresa(self.e1):
            self.cadastro()
            r, avisos = self.conferir("01_usina_mm_kg.xml")
            self.assertEqual(avisos, [])
            self.assertEqual(r, [("Cantoneira 1 x 1/8", Decimal("300.000")),
                                 ("Cantoneira 1.1/2 x 3/16", Decimal("72.000")),
                                 ("Barra chata 1.1/2 x 1/4", Decimal("59.684")),
                                 ("Chapa 3/16", Decimal("21.593"))])

    def test_revenda_abreviada_bitola_e_item_novo(self):
        with usar_empresa(self.e1):
            self.cadastro()
            r, _ = self.conferir("02_revenda_abreviada.xml")
            self.assertEqual(r[:4], [("Cantoneira 1 x 1/8", Decimal("120.000")),
                                     ("Tubo quadrado 30 x 30 x 1,5", Decimal("90.000")),
                                     ("Perfil U enrijecido 100 x 50", Decimal("48.000")),
                                     ("Chapa 1/8", Decimal("7.200"))])
            self.assertEqual(r[4], (None, None))  # parafuso não está no cadastro: criar novo na conferência

    def test_solda_embalagem_e_marca(self):
        with usar_empresa(self.e1):
            self.cadastro()
            r, _ = self.conferir("03_solda_caixa_marca.xml")
            nomes = [x[0] for x in r]
            self.assertEqual(nomes[2:], ["Arame MIG 1,0mm", "Luva de raspa"])
            self.assertEqual([x[1] for x in r[2:]], [Decimal("45.000"), Decimal("24.000")])  # carretel 15 kg; par
            n = NotaEntrada.query.one()
            _, linhas, _ = entrada.conferencia(n)
            self.assertEqual(linhas[0]["candidatos"][0][0].nome, "Disco de corte 7")  # em dúvida (disco inox)
            self.assertEqual(linhas[0]["fator"], 25)  # caixa C/25 já sugerida
            self.assertIsNone(linhas[1]["produto"])  # "OK 46.00" é marca: escolha à mão (ou IA) e o sistema aprende

    def test_filtros_da_importacao(self):
        with usar_empresa(self.e1):
            self.cadastro()
            for nome, esperado in (("04_outro_cnpj.xml", "não é o desta empresa"), ("05_sem_protocolo.xml", "protocolo")):
                _, avisos = self.conferir(nome)
                self.assertTrue(any(esperado in a for a in avisos), avisos)
            self.assertIn("NFC-e", entrada.importar_arquivo("x", fic.NOTAS["06_nfce.xml"].encode())[2][0])
            self.assertIn("XML válido", entrada.importar_arquivo("x", fic.NOTAS["07_quebrado.xml"].encode())[2][0])


class TestExtratosFicticios(BaseAlmox):
    def test_itau_e_c6(self):
        with usar_empresa(self.e1):
            from erp.models import Cliente
            from erp.util import hoje
            from datetime import timedelta
            d = hoje()
            agro = Cliente(nome="Agro Silos do Vale")
            db.session.add(agro)
            com_juros = Lancamento(tipo="receber", descricao="Venda #2", valor=Decimal("3700"),
                                   vencimento=d - timedelta(days=5), cliente=agro)
            f1, f2 = (Lancamento(tipo="receber", descricao=f"Fatura {n}", valor=Decimal("4200"),
                                 vencimento=d - timedelta(days=400), cliente=agro) for n in (1, 2))
            energia = Lancamento(tipo="pagar", descricao="Energia elétrica", valor=Decimal("2350"), vencimento=d)
            db.session.add_all([com_juros, f1, f2, energia])
            itau, c6 = ContaBancaria(nome="Itaú"), ContaBancaria(nome="C6")
            db.session.add_all([itau, c6])
            db.session.flush()
            r = banco.importar(itau, fic.ofx_itau().encode("latin-1"))
            self.assertEqual((r["novas"], r["automaticas"]), (5, 1))
            self.assertEqual((itau.saldo, energia.pago_em), (Decimal("21480.55"), d))
            self.assertEqual(banco.importar(c6, fic.ofx_c6().encode())["novas"], 3)
            self.assertEqual(c6.saldo, Decimal("38485.10"))
            x_juros = ExtratoLinha.query.filter_by(valor=Decimal("3712.35")).one()
            s = banco.sugestoes(x_juros)[0]
            self.assertEqual((s["tipo"], s["titulos"], s["dif"]), ("aproximado", [com_juros], Decimal("12.35")))
            banco.baixar_varios(x_juros, [com_juros])
            self.assertEqual(com_juros.valor_pago, Decimal("3712.35"))
            x_ted = ExtratoLinha.query.filter_by(valor=Decimal("8400")).one()
            soma = next(s for s in banco.sugestoes(x_ted) if s["tipo"] == "soma")
            self.assertEqual(set(soma["titulos"]), {f1, f2})
            banco.baixar_varios(x_ted, soma["titulos"])
            self.assertTrue(f1.pago_em and f2.pago_em)
            banco.desfazer(x_ted)
            self.assertFalse(f1.pago_em or f2.pago_em)
            with self.assertRaises(banco.ErroBanco):
                banco.baixar_varios(x_ted, [f1, com_juros])  # soma diferente do banco
