"""Empresa de demonstração: uma metalúrgica com aço (barras em metros, chapas em m²), consumíveis de troca, OS,
compras recebidas, saídas de material com retalho, contas a receber com problemas para sanear e arquivos de
exemplo (XML de fornecedor e extrato OFX) na pasta exemplos/."""
import os
from datetime import timedelta
from decimal import Decimal

from erp import amostras
from erp.models import Cliente, Fornecedor, Lancamento, Produto, ProdutoFornecedor, Usuario, db
from erp.services import almox, compras, financeiro, vendas
from erp.tenant import usar_empresa
from erp.util import hoje

# nome, descrição técnica, unidade, tipo, formato, comprimento, largura, peso (kg/m ou kg/m²), custo, ncm, troca, mínimo
MATERIAIS = [
    ("Cantoneira 1 x 1/8", 'CANTONEIRA L 1" X 1/8" ASTM A36 6M', "M", "materia_prima", "longo", 6, None, "1.19",
     "10.20", "72162100", False, 30),
    ("Cantoneira 1.1/2 x 3/16", 'CANTONEIRA L 1.1/2" X 3/16" ASTM A36 6M', "M", "materia_prima", "longo", 6, None,
     "2.68", "22.90", "72162100", False, 24),
    ("Barra chata 1.1/2 x 1/4", 'BARRA CHATA 1.1/2" X 1/4" SAE 1020 6M', "M", "materia_prima", "longo", 6, None, "1.90",
     "16.40", "72142000", False, 18),
    ("Tubo quadrado 30 x 30 x 1,5", "TUBO QUADRADO 30 X 30 X 1,50MM 6M", "M", "materia_prima", "longo", 6, None, "1.33",
     "13.80", "73066100", False, 30),
    ("Perfil U enrijecido 100 x 50", "PERFIL U ENRIJECIDO 100 X 50 X 17 X 2,00MM 6M", "M", "materia_prima", "longo", 6,
     None, "3.66", "31.50", "72166110", False, 24),
    ("Chapa 3/16", 'CHAPA FINA QUENTE 3/16" ASTM A36 1,20 X 3,00M', "M2", "materia_prima", "plano", 3, "1.2", "37.29",
     "298.00", "72085200", False, 7),
    ("Chapa 1/8", 'CHAPA FINA QUENTE 1/8" ASTM A36 1,20 X 3,00M', "M2", "materia_prima", "plano", 3, "1.2", "24.88",
     "199.00", "72085300", False, 7),
    ("Disco de corte 7", 'DISCO DE CORTE 7" X 1/16" X 7/8"', "UN", "consumivel", "", None, None, None, "6.20",
     "68042211", True, 20),
    ("Disco de desbaste 7", 'DISCO DE DESBASTE 7" X 1/4" X 7/8"', "UN", "consumivel", "", None, None, None, "11.90",
     "68042211", True, 10),
    ("Eletrodo 6013 2,5mm", "ELETRODO E6013 2,50MM", "KG", "consumivel", "", None, None, None, "24.50", "83111000",
     False, 10),
    ("Arame MIG 1,0mm", "ARAME MIG ER70S-6 1,00MM CARRETEL 15KG", "KG", "consumivel", "", None, None, None, "17.80",
     "72292000", False, 15),
    ("Luva de raspa", "LUVA DE RASPA CANO LONGO", "PAR", "consumivel", "", None, None, None, "14.00", "42032100", True,
     6),
]


def carregar():
    if db.session.execute(db.select(Usuario).filter_by(email="demo@erp.local"),
                          execution_options={"todas_empresas": True}).first():
        return "A empresa de demonstração já existe (demo@erp.local / demo12345)."
    from erp.views.auth import nova_empresa
    dono, erro = nova_empresa("Metalúrgica Demo", "Ana (dona)", "demo@erp.local", "demo12345")
    if erro:
        return erro
    with usar_empresa(dono.empresa_id):
        for nome, email, papel in (("Glauso (supervisor)", "supervisor@erp.local", "supervisor"),
                                   ("Marcos (almoxarife)", "almox@erp.local", "almoxarife"),
                                   ("Paula (compras)", "compras@erp.local", "estoquista"),
                                   ("Rita (financeiro)", "financeiro@erp.local", "financeiro")):
            u = Usuario(nome=nome, email=email, papel=papel)
            u.definir_senha("demo12345")
            db.session.add(u)
        usina = Fornecedor(nome="Aços Exemplo (usina)", documento="11222333000181", uf="SP", frete_pct=Decimal(2))
        revenda = Fornecedor(nome="Revenda de Aço Local", documento="44555666000172", uf="SP", frete_pct=Decimal(0))
        abrasivos = Fornecedor(nome="Abrasivos & Solda Ltda", documento="77888999000105", uf="SP")
        db.session.add_all([usina, revenda, abrasivos])
        clientes = [Cliente(nome="Construtora Horizonte", documento="12345678000190", uf="SP"),
                    Cliente(nome="Agro Silos do Vale", documento="98765432000110", uf="MG"),
                    Cliente(nome="Indústria Plástica Norte", documento="11444777000161", uf="SP")]
        db.session.add_all(clientes)
        db.session.flush()
        from werkzeug.datastructures import MultiDict
        from erp.services import fiscal
        fiscal.ler_config(fiscal.config(), MultiDict({
            "razao_social": "Metalurgica Demo Ltda", "cnpj": "11444777000161", "ie": "110042490114", "crt": "1",
            "logradouro": "Rua das Indústrias", "numero": "100", "bairro": "Distrito Industrial",
            "municipio": "São Paulo", "cod_municipio": "3550308", "uf": "SP", "cep": "01001000", "ambiente": "2",
            "serie": "1", "proximo_1": "1", "proximo_2": "1"}))
        prods = []
        for (nome, tec, un, tipo, fmt, comp, larg, peso, custo, ncm, troca, minimo) in MATERIAIS:
            p = Produto(nome=nome, descricao_tecnica=tec.upper(), unidade=un, tipo=tipo, formato=fmt,
                        comprimento_padrao=Decimal(comp) if comp else None,
                        largura_padrao=Decimal(larg) if larg else None,
                        peso_unitario=Decimal(peso) if peso else None, exige_troca=troca, ncm=ncm, estoque=0,
                        estoque_minimo=minimo, preco=(Decimal(custo) * Decimal("1.6")).quantize(Decimal("0.01")),
                        norma="ASTM A36" if "A36" in tec else ("SAE 1020" if "1020" in tec else ""))
            forn = abrasivos if tipo == "consumivel" else usina
            p.custos.append(ProdutoFornecedor(fornecedor=forn, preco_compra=Decimal(custo), principal=True))
            if tipo == "materia_prima":
                p.custos.append(ProdutoFornecedor(fornecedor=revenda, preco_compra=Decimal(custo) * Decimal("1.08")))
            db.session.add(p)
            prods.append(p)
        db.session.flush()
        autor = "Ana (dona)"
        interna = almox.nova_os("Almoxarifado: reposição de estoque e consumíveis", autor, interna=True,
                                responsavel="Marcos")
        estrutura = almox.nova_os("Estrutura metálica do mezanino", autor, clientes[0].id, "Glauso",
                                  previsao=hoje() + timedelta(days=20))
        portao = almox.nova_os("Portão basculante 4 x 2,5 m", autor, clientes[1].id, "Glauso",
                               previsao=hoje() + timedelta(days=8))
        # compras recebidas: aço para a OS da estrutura, consumíveis para a OS interna
        c1 = compras.nova(usina, [(p, {"M": 60, "M2": Decimal("7.2")}[p.unidade]) for p in prods
                                  if p.tipo == "materia_prima"], autor, os=estrutura)
        c1.condicao = "28/56"
        compras.receber(c1, {"nota": "8821"}, autor)
        c2 = compras.nova(abrasivos, [(p, 40) for p in prods if p.tipo == "consumivel"], autor, os=interna)
        compras.receber(c2, {"nota": "3310"}, autor)
        cant, chapa, tubo, disco = prods[0], prods[5], prods[3], prods[7]
        almox.retirar(estrutura, cant, Decimal("14.5"), "João (soldador)", "Marcos (almoxarife)",
                      sobra={"comprimento": Decimal("3.5"), "localizacao": "Rack A"})
        almox.retirar(estrutura, chapa, Decimal("1.8"), "João (soldador)", "Marcos (almoxarife)",
                      sobra={"comprimento": Decimal("1.5"), "largura": Decimal("1.2"), "localizacao": "Chapas 2"})
        almox.retirar(estrutura, disco, 3, "Pedro (montador)", "Marcos (almoxarife)", gasto_devolvido=3)
        almox.retirar(portao, tubo, 18, "Pedro (montador)", "Marcos (almoxarife)")
        almox.registrar(estrutura, "anotacao", "Base soldada e conferida; falta pintura.", "Glauso (supervisor)")
        # faturamento das OS a prazo, e títulos antigos para sanear
        for cli, valor in ((clientes[0], "18500"), (clientes[1], "7400"), (clientes[2], "4200")):
            servico = Produto(nome=f"Serviço de caldeiraria ({cli.nome})", unidade="UN", tipo="mercadoria",
                              preco=Decimal(valor), estoque=Decimal(1), ncm="73089010")
            db.session.add(servico)
            db.session.flush()
            v = vendas.nova("pedido", dono, cli)
            vendas.incluir(v, servico, 1)
            vendas.confirmar(v, "boleto", "0" if cli is clientes[2] else "30/60", "demo")
        d = hoje()
        for desc, valor, venc in (("Fatura 1022 (sistema antigo)", "499000.00", d - timedelta(days=40)),
                                  ("Fatura 0877 (sistema antigo)", "4200.00", d - timedelta(days=420)),
                                  ("Fatura 0877 (sistema antigo)", "4200.00", d - timedelta(days=420))):
            db.session.add(Lancamento(tipo="receber", descricao=desc, valor=Decimal(valor), vencimento=venc,
                                      cliente=clientes[1], categoria="Serviço"))
        for desc, cat, valor in (("Aluguel do galpão", "Aluguel", "6800"),
                                 ("Energia elétrica", "Energia, água e internet", "2350")):
            financeiro.criar({"tipo": "pagar", "descricao": desc, "categoria": cat, "valor": Decimal(valor),
                              "vencimento": d}, repetir=3)
        db.session.commit()
        exemplos(d)
    return ("Empresa de demonstração criada (Metalúrgica Demo). Senha de todos: demo12345\n"
            "  Dono: demo@erp.local · Supervisor: supervisor@erp.local · Almoxarife: almox@erp.local\n"
            "  Compras: compras@erp.local · Financeiro: financeiro@erp.local\n"
            "  Para testar a importação: pasta exemplos/ (nota XML de fornecedor e extrato OFX)")


def exemplos(d):
    """Grava em exemplos/ uma NF-e de fornecedor (com descrições diferentes do cadastro) e um extrato OFX."""
    pasta = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "exemplos")
    os.makedirs(pasta, exist_ok=True)
    itens = [("4471", "BARRA L 1X1/8 A36 6MT", "72162100", "KG", "142.8000", "8.40", "0"),
             ("4490", "CANT. ABAS IGUAIS 1.1/2 X 3/16 6M", "72162100", "BR", "6.0000", "128.90", "0"),
             ("7310", "CH A36 3/16 1200X3000", "72085200", "KG", "268.4000", "7.95", "0"),
             ("8802", "TB QUAD 30X30X1,50 6MT", "73066100", "PC", "10.0000", "79.80", "0")]
    xml = amostras.xml_nfe(1501, itens, emitente=("11222333000181", "ACOS EXEMPLO USINA LTDA"),
                           destinatario="11444777000161", emissao=d - timedelta(days=1),
                           duplicatas=[(d + timedelta(days=28), "2000.00"), (d + timedelta(days=56), "2904.70")])
    with open(os.path.join(pasta, "nfe_fornecedor_aco.xml"), "w", encoding="utf-8") as f:
        f.write(xml)
    extrato = amostras.ofx([("C6-0001", d, "4200.00", "PIX RECEBIDO INDUSTRIA PLASTICA NORTE"),
                            ("C6-0002", d, "-14.90", "TARIFA PACOTE DE SERVICOS"),
                            ("C6-0003", d, "-6800.00", "PAGAMENTO BOLETO ALUGUEL GALPAO")],
                           saldo="38500.00", quando=d)
    with open(os.path.join(pasta, "extrato_c6.ofx"), "w", encoding="latin-1") as f:
        f.write(extrato)
