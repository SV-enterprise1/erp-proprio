"""Importação por planilha (.xlsx ou .csv): produtos e materiais, saldos iniciais de estoque, clientes e fornecedores.

Tudo ou nada: a planilha inteira é conferida antes e, se qualquer linha tiver erro, nada é gravado. "Conferir" faz o
mesmo caminho sem gravar. Uma linha que já existe no cadastro (mesmo código ou nome; para pessoas, mesmo CPF/CNPJ ou
nome) é atualizada só nas colunas preenchidas: célula vazia não apaga o que está no sistema."""
import csv
import io
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal

from erp.models import Categoria, Cliente, Fornecedor, Produto, db
from erp.services import almox, estoque
from erp.util import CENTAVO, MILESIMO, QUATRO, cnpj_valido, cpf_valido, numero, so_digitos, desarmar_planilha

LIMITE_LINHAS = 5000
UNIDADES = ["UN", "KG", "G", "L", "ML", "M", "M2", "CX", "PC", "PAR", "KIT", "JG", "RL"]
APELIDOS_UNIDADE = {"UND": "UN", "UNID": "UN", "UNIDADE": "UN", "U": "UN", "PÇ": "PC", "PCA": "PC", "PECA": "PC",
                    "PEÇA": "PC", "M²": "M2", "MT": "M", "MTS": "M", "METRO": "M", "KGS": "KG", "QUILO": "KG",
                    "LT": "L", "LITRO": "L", "CXA": "CX", "CAIXA": "CX", "ROLO": "RL", "JOGO": "JG", "PR": "PAR"}

# Colunas de cada planilha: chave interna -> (título no modelo, exemplo, explicação). Outros títulos aceitos em
# APELIDOS. A ordem é a do modelo para baixar.
COLUNAS = {
    "produtos": {
        "codigo": ("Código", "CANT-1X18", "Opcional. Se preenchido, é por ele que a linha encontra o produto."),
        "nome": ("Nome", "Cantoneira 1\" x 1/8\"", "Obrigatório."),
        "unidade": ("Unidade", "M", "UN, KG, G, L, ML, M, M2, CX, PC, PAR, KIT, JG ou RL. Vazio = UN."),
        "categoria": ("Categoria", "Aço", "Criada sozinha se ainda não existir."),
        "tipo": ("Tipo", "Matéria-prima", "Matéria-prima, Consumível ou Mercadoria. Vazio = Mercadoria."),
        "descricao_tecnica": ("Descrição técnica", "CANTONEIRA L 1\" X 1/8\" ASTM A36 6M", "Nome padrão da empresa."),
        "norma": ("Norma", "ASTM A36", ""),
        "preco": ("Preço de venda", "25,90", ""),
        "markup": ("Markup %", "", "Vazio = o da categoria ou o padrão da empresa."),
        "estoque_minimo": ("Estoque mínimo", "12", ""),
        "ncm": ("NCM", "7216.10.00", "8 números."),
        "ean": ("Código de barras", "", "EAN/GTIN: 8, 12, 13 ou 14 números."),
        "saldo": ("Saldo", "36", "Opcional: quantidade em estoque hoje (mesma regra da planilha de saldos)."),
        "custo": ("Custo unitário", "11,40", "Opcional: custo médio do saldo, por unidade."),
    },
    "saldos": {
        "codigo": ("Código", "CANT-1X18", "Código ou nome do produto já cadastrado."),
        "nome": ("Nome", "Cantoneira 1\" x 1/8\"", ""),
        "saldo": ("Saldo", "36", "Obrigatório: a quantidade contada. O estoque passa a ser este número."),
        "custo": ("Custo unitário", "11,40", "Opcional: passa a ser o custo médio do produto."),
    },
    "clientes": {
        "nome": ("Nome", "Construtora Exemplo Ltda", "Obrigatório."),
        "documento": ("CPF/CNPJ", "11.222.333/0001-81", "Se preenchido, é por ele que a linha encontra o cliente."),
        "ie": ("Inscrição estadual", "", "Vazio = não contribuinte."),
        "telefone": ("Telefone", "(11) 99999-0000", ""),
        "email": ("E-mail", "compras@exemplo.com.br", ""),
        "cep": ("CEP", "01310-100", ""),
        "endereco": ("Rua", "Av. Paulista", ""),
        "numero": ("Número", "1000", ""),
        "complemento": ("Complemento", "", ""),
        "bairro": ("Bairro", "Bela Vista", ""),
        "municipio": ("Cidade", "São Paulo", ""),
        "cod_municipio": ("Código IBGE", "3550308", "Da cidade, para a NF-e."),
        "uf": ("UF", "SP", ""),
        "limite_credito": ("Limite de crédito", "", "Vazio = sem limite."),
        "observacoes": ("Observações", "", ""),
    },
    "fornecedores": {
        "nome": ("Nome", "Aços Exemplo Ltda", "Obrigatório."),
        "documento": ("CPF/CNPJ", "11.444.777/0001-61", "Se preenchido, é por ele que a linha encontra o fornecedor."),
        "contato": ("Contato", "Maria (vendas)", ""),
        "telefone": ("Telefone", "(11) 3333-0000", ""),
        "email": ("E-mail", "vendas@exemplo.com.br", ""),
        "uf": ("UF", "SP", ""),
        "frete_pct": ("Frete %", "3", "Frete médio sobre as compras."),
        "observacoes": ("Observações", "", ""),
    },
    "os": {
        "numero": ("Nº da OS", "1012", "Opcional. Vazio = o sistema numera. Repetir o número atualiza a OS já importada."),
        "descricao": ("Serviço", "Escada marinheiro com gaiola 6 m", "Obrigatório: o que foi feito (o orçamento por kg compara por aqui)."),
        "cliente": ("Cliente", "Construtora Exemplo Ltda", "Criado sozinho se ainda não existir."),
        "documento": ("CPF/CNPJ do cliente", "", "Opcional: ajuda a achar o cliente certo."),
        "abertura": ("Abertura", "02/03/2025", "Data em que a OS começou. Vazio = a do encerramento."),
        "encerramento": ("Encerramento", "28/03/2025", "Obrigatório: data da entrega (é o mês do faturamento no DRE)."),
        "valor": ("Valor faturado", "14.800,00", "Obrigatório: quanto foi cobrado do cliente."),
        "peso_kg": ("Peso do aço (kg)", "520", "Recomendado: é a base do orçamento rápido por kg."),
        "custo_material": ("Custo de material", "5.900,00", "Opcional: aço, consumíveis, tinta."),
        "custo_mao_obra": ("Custo de mão de obra", "3.100,00", "Opcional."),
        "horas": ("Horas trabalhadas", "96", "Opcional."),
        "custo_terceiros": ("Custo de terceiros", "800,00", "Opcional: galvanização, frete, guindaste..."),
        "observacoes": ("Observações", "", ""),
    },
    "os_abertas": {
        "numero": ("Nº da OS", "1045", "Opcional: o número que a OS já tem no papel. Vazio = o sistema numera."),
        "descricao": ("Serviço", "Mezanino 6 x 8 m com escada", "Obrigatório: o que está sendo feito."),
        "cliente": ("Cliente", "Construtora Exemplo Ltda", "Criado sozinho se ainda não existir."),
        "documento": ("CPF/CNPJ do cliente", "", "Opcional: ajuda a achar o cliente certo."),
        "abertura": ("Abertura", "10/11/2026", "Quando a OS começou. Vazio = hoje."),
        "previsao": ("Entrega prevista", "18/12/2026", "Recomendado: entra no cronograma e na capacidade."),
        "responsavel": ("Responsável", "Glauso", "Quem toca a OS na oficina."),
        "valor": ("Valor fechado", "48.000,00", "Opcional: o valor vendido ao cliente."),
        "local_obra": ("Local da obra", "Rua das Indústrias, 200 - Guarulhos", "Vazio = o endereço do cliente."),
        "custo_material": ("Material já gasto", "12.300,00", "Opcional: o que já saiu do estoque ou foi comprado para ela."),
        "custo_mao_obra": ("Mão de obra já gasta", "4.200,00", "Opcional."),
        "horas": ("Horas já trabalhadas", "130", "Opcional."),
        "custo_terceiros": ("Terceiros já gastos", "", "Opcional: galvanização, frete, guindaste..."),
        "observacoes": ("Observações", "", ""),
    },
    "contas": {
        "tipo": ("Pagar ou receber", "Pagar", "Obrigatório: Pagar ou Receber."),
        "descricao": ("Descrição", "Chapa xadrez - NF 8812 parcela 2/3", "Obrigatório."),
        "pessoa": ("Fornecedor / cliente", "Aços Exemplo Ltda", "Criado sozinho se ainda não existir."),
        "documento": ("CPF/CNPJ", "", "Opcional: ajuda a achar o fornecedor ou cliente certo."),
        "valor": ("Valor", "3.250,00", "Obrigatório."),
        "vencimento": ("Vencimento", "15/12/2026", "Obrigatório."),
        "categoria": ("Categoria", "Matéria-prima", "Opcional (ex.: Aluguel, Energia, Matéria-prima)."),
        "nota": ("Nº da nota / boleto", "8812", "Opcional."),
        "parcela": ("Parcela", "2/3", "Opcional."),
        "os": ("Nº da OS", "", "Opcional: a OS desta conta (o faturamento ou o gasto da obra)."),
        "observacoes": ("Observações", "", ""),
    },
}
TITULOS = {"produtos": "Produtos e materiais", "saldos": "Saldos de estoque", "clientes": "Clientes",
           "fornecedores": "Fornecedores", "os_abertas": "OS em andamento", "contas": "Contas a pagar e receber",
           "os": "OS antigas (histórico)"}
# quem pode importar cada planilha (áreas de Usuario.pode)
AREAS = {"produtos": ("produtos",), "saldos": ("estoque",), "clientes": ("clientes",),
         "fornecedores": ("fornecedores",), "os_abertas": ("os",), "contas": ("financeiro",), "os": ("os",)}
APELIDOS = {
    "codigo": ["cod", "codigo_interno", "sku", "referencia", "ref"],
    "nome": ["descricao", "produto", "razao_social", "nome_razao_social", "material"],
    "unidade": ["un", "und", "unid", "unidade_de_medida"],
    "categoria": ["grupo", "familia"],
    "descricao_tecnica": ["descricao_padrao", "nomenclatura"],
    "preco": ["preco", "preco_venda", "valor_venda", "preco_de_venda"],
    "markup": ["markup", "margem"],
    "estoque_minimo": ["minimo", "estoque_min"],
    "ean": ["ean", "gtin", "codigo_de_barras", "cod_barras"],
    "saldo": ["estoque", "quantidade", "qtd", "qtde", "saldo_atual", "estoque_atual"],
    "custo": ["custo", "custo_unitario", "custo_medio", "preco_de_custo", "valor_unitario"],
    "documento": ["cpf_cnpj", "cnpj", "cpf", "cnpj_cpf", "documento"],
    "ie": ["inscricao_estadual", "insc_estadual"],
    "telefone": ["fone", "celular", "whatsapp"],
    "email": ["e_mail", "email"],
    "endereco": ["rua", "logradouro", "endereco"],
    "numero": ["numero", "n", "no"],
    "municipio": ["cidade", "municipio"],
    "cod_municipio": ["codigo_ibge", "ibge", "cod_ibge"],
    "uf": ["estado", "uf"],
    "limite_credito": ["limite", "limite_de_credito"],
    "frete_pct": ["frete", "frete_pct", "frete_%"],
    "observacoes": ["obs", "observacao", "observacoes"],
    "valor": ["valor_faturado", "faturado", "valor_total", "total", "valor_cobrado"],
    "peso_kg": ["peso", "kg", "peso_aco", "peso_do_aco"],
    "abertura": ["data_abertura", "data_inicio", "inicio"],
    "encerramento": ["data_encerramento", "data_entrega", "entrega", "fim", "data"],
    "cliente": ["cliente_nome", "nome_cliente"],
    "custo_material": ["material", "custo_materiais"],
    "custo_mao_obra": ["mao_de_obra", "custo_mao_de_obra", "mo"],
    "custo_terceiros": ["terceiros", "servicos_terceiros"],
    "horas": ["horas_trabalhadas", "hh", "horas_ja_trabalhadas"],
    "previsao": ["entrega", "data_entrega", "prazo", "previsao_de_entrega", "entrega_prevista"],
    "pessoa": ["fornecedor", "cliente", "favorecido", "nome"],
    "nota": ["nota", "nf", "numero_nota", "boleto", "documento_fiscal"],
    "tipo": ["pagar_receber", "pagar_ou_receber", "natureza"],
}


class ErroArquivo(Exception):
    """O arquivo não pôde ser lido (formato, cabeçalho)."""


@dataclass
class Resultado:
    tipo: str
    novos: int = 0
    atualizados: int = 0
    linhas: int = 0
    erros: list = field(default_factory=list)  # [(nº da linha na planilha, mensagem)]
    avisos: list = field(default_factory=list)
    ignoradas: list = field(default_factory=list)  # colunas que o sistema não conhece
    gravado: bool = False


def _chave(texto):
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().lower().strip()
    return "_".join(t.replace("/", " ").replace("-", " ").replace(".", " ").replace("(", " ").replace(")", " ")
                    .split())


def _mapa_colunas(tipo):
    mapa = {}
    for chave, (titulo, _, _) in COLUNAS[tipo].items():
        mapa[_chave(titulo)] = chave
        mapa[chave] = chave
        for apelido in APELIDOS.get(chave, []):
            mapa.setdefault(_chave(apelido), chave)
    return mapa


# ---------- leitura do arquivo ----------
def ler(conteudo, nome_arquivo, tipo):
    """Devolve (linhas, ignoradas): linhas = [(nº da linha, {coluna: valor})] e as colunas desconhecidas."""
    nome = (nome_arquivo or "").lower()
    if nome.endswith(".xlsx") or conteudo[:2] == b"PK":
        tabela = _ler_xlsx(conteudo)
    elif nome.endswith((".csv", ".txt")):
        tabela = _ler_csv(conteudo)
    else:
        raise ErroArquivo("Envie a planilha em .xlsx (Excel) ou .csv. Arquivo .xls antigo: abra no Excel e salve "
                          "como .xlsx.")
    # o cabeçalho é a primeira linha com algum título conhecido (o modelo tem uma linha de instrução antes)
    mapa = _mapa_colunas(tipo)
    for i, linha in enumerate(tabela[:10]):
        chaves = [mapa.get(_chave(c)) for c in linha]
        if {"nome", "codigo", "documento", "descricao", "encerramento"} & set(chaves):
            break
    else:
        raise ErroArquivo("Não achei o cabeçalho. A primeira linha precisa ter os títulos das colunas, como no "
                          "modelo (pelo menos \"Nome\", \"Código\" ou \"CPF/CNPJ\").")
    ignoradas = [str(c).strip() for c, k in zip(linha, chaves) if k is None and str(c or "").strip()]
    linhas = []
    for n, valores in enumerate(tabela[i + 1:], start=i + 2):
        if all(v is None or str(v).strip() == "" for v in valores):
            continue
        dados = {}
        for k, v in zip(chaves, valores):
            if k and k not in dados:
                dados[k] = v
        linhas.append((n, dados))
    if len(linhas) > LIMITE_LINHAS:
        raise ErroArquivo(f"A planilha tem {len(linhas)} linhas; o limite é {LIMITE_LINHAS} por vez. Divida em partes.")
    return linhas, ignoradas


def _ler_xlsx(conteudo):
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True)
    except Exception:
        raise ErroArquivo("Não consegui abrir a planilha. Confira se é um arquivo .xlsx do Excel.")
    ws = wb.worksheets[0]
    return [list(r) for r in ws.iter_rows(values_only=True)]


def _ler_csv(conteudo):
    for cod in ("utf-8-sig", "cp1252"):
        try:
            texto = conteudo.decode(cod)
            break
        except UnicodeDecodeError:
            continue
    primeira = texto.split("\n", 1)[0]
    sep = ";" if primeira.count(";") >= primeira.count(",") else ","  # Excel em português salva com ;
    return [linha for linha in csv.reader(io.StringIO(texto), delimiter=sep)]


# ---------- valores ----------
def _texto(v, limite):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return " ".join(str(v).split())[:limite]


def _digitos(v, tamanhos):
    """Só os números. Uma célula numérica do Excel perde os zeros da frente: completa até o tamanho certo."""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    d = so_digitos(str(v) if v is not None else "", max(tamanhos))
    if isinstance(v, int) and d:
        for t in sorted(tamanhos):
            if len(d) < t and t - len(d) <= 3:
                return d.zfill(t)
    return d


def _numero(v, casas, nome):
    if v is None or str(v).strip() == "":
        return None
    try:
        return numero(v if isinstance(v, (int, float, Decimal)) else str(v), casas)
    except (ValueError, ArithmeticError):
        raise ValueError(f"{nome}: \"{v}\" não é um número.")


def _preenchido(dados, chave):
    v = dados.get(chave)
    return v is not None and str(v).strip() != ""


# ---------- importação ----------
def importar(tipo, linhas, autor="", gravar=False):
    """Confere (e, com gravar=True e nenhuma linha com erro, grava) a planilha. Devolve o Resultado."""
    r = Resultado(tipo=tipo, linhas=len(linhas))
    fn = {"produtos": _produto, "saldos": _saldo, "clientes": _pessoa, "fornecedores": _pessoa, "os": _os,
          "os_abertas": _os_aberta, "contas": _conta}[tipo]
    vistos = {}
    cache = {"categorias": {_chave(c.nome): c for c in Categoria.query.all()}}
    try:
        with db.session.no_autoflush:
            for n, dados in linhas:
                try:
                    obj, novo = fn(tipo, dados, autor, cache, r, n)
                except ValueError as e:
                    r.erros.append((n, str(e)))
                    continue
                if id(obj) in vistos:  # o mesmo cadastro em duas linhas (pelo código numa e pelo nome na outra)
                    r.erros.append((n, f"Repetida: a linha {vistos[id(obj)][0]} já trata do mesmo cadastro."))
                    continue
                vistos[id(obj)] = (n, obj)  # guarda o objeto: sem ele, o Python pode reaproveitar o mesmo id()
                if novo:
                    r.novos += 1
                else:
                    r.atualizados += 1
        if gravar and not r.erros:
            if tipo in ("os", "os_abertas"):
                _acertar_numeracao_os()
            db.session.commit()
            r.gravado = True
        else:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        raise
    return r


def _achar_produto(dados, cache):
    """Pelo código; sem código, pelo nome (sem diferenciar maiúsculas). Devolve o produto ou None."""
    codigo = _texto(dados.get("codigo"), 40)
    nome = _texto(dados.get("nome"), 160)
    if "produtos" not in cache:
        todos = Produto.query.all()
        cache["produtos"] = ({p.codigo: p for p in todos if p.codigo},
                             {_chave(p.nome): p for p in todos})
    por_codigo, por_nome = cache["produtos"]
    if codigo:
        return por_codigo.get(codigo)
    if nome:
        return por_nome.get(_chave(nome))
    raise ValueError("Informe o código ou o nome do produto.")


def _ler_saldo(p, dados, autor, r, n):
    saldo = _numero(dados.get("saldo"), MILESIMO, "Saldo")
    custo = _numero(dados.get("custo"), QUATRO, "Custo unitário")
    if saldo is None:
        if custo is not None:
            raise ValueError("Custo unitário sem o saldo: preencha a quantidade também.")
        return
    if saldo < 0 or (custo is not None and custo < 0):
        raise ValueError("Saldo e custo não podem ser negativos.")
    if saldo and custo is None and not p.custo_medio:
        r.avisos.append((n, f"{p.nome}: saldo sem custo; o estoque fica sem valor até a primeira compra."))
    if custo is not None:
        p.custo_medio = custo
    diferenca = saldo - Decimal(p.estoque or 0)
    if diferenca:
        estoque.movimentar(p, diferenca, "cadastro", autor, "Importação de planilha", custo=custo)


def _produto(tipo, dados, autor, cache, r, n):
    p = _achar_produto(dados, cache)
    novo = p is None
    if novo:
        if not _preenchido(dados, "nome"):
            raise ValueError("Produto novo precisa do nome.")
        p = Produto(estoque=Decimal(0), ativo=True, unidade="UN", tipo="mercadoria", formato="", origem=0,
                    preco=Decimal(0), estoque_minimo=Decimal(0), preco_auto=False, exige_troca=False)
    if _preenchido(dados, "nome"):
        p.nome = _texto(dados["nome"], 160)
    if _preenchido(dados, "codigo"):
        p.codigo = _texto(dados["codigo"], 40)
    if _preenchido(dados, "unidade"):
        u = _texto(dados["unidade"], 10).upper().replace(" ", "")
        u = APELIDOS_UNIDADE.get(u, u)
        if u not in UNIDADES:
            raise ValueError(f"Unidade \"{dados['unidade']}\" não existe. Use {', '.join(UNIDADES)}.")
        p.unidade = u
    if _preenchido(dados, "tipo"):
        t = _chave(dados["tipo"])
        tipos = {_chave(v.split(" /")[0]): k for k, v in almox.TIPOS_PRODUTO.items()}
        tipos.update({k: k for k in almox.TIPOS_PRODUTO})
        if t not in tipos:
            raise ValueError(f"Tipo \"{dados['tipo']}\": use Matéria-prima, Consumível ou Mercadoria.")
        p.tipo = tipos[t]
    if _preenchido(dados, "categoria"):
        nome_cat = _texto(dados["categoria"], 80)
        cat = cache["categorias"].get(_chave(nome_cat))
        if cat is None:
            cat = Categoria(nome=nome_cat)
            db.session.add(cat)
            cache["categorias"][_chave(nome_cat)] = cat
        p.categoria = cat
    if _preenchido(dados, "descricao_tecnica"):
        p.descricao_tecnica = _texto(dados["descricao_tecnica"], 200).upper()
    if _preenchido(dados, "norma"):
        p.norma = _texto(dados["norma"], 60)
    for campo, casas, nome in (("preco", CENTAVO, "Preço de venda"), ("estoque_minimo", MILESIMO, "Estoque mínimo"),
                               ("markup", CENTAVO, "Markup %")):
        v = _numero(dados.get(campo), casas, nome)
        if v is not None:
            if v < 0:
                raise ValueError(f"{nome} não pode ser negativo.")
            setattr(p, campo, v)
    if _preenchido(dados, "ncm"):
        ncm = _digitos(dados["ncm"], (8,))
        if len(ncm) != 8:
            raise ValueError("O NCM tem 8 números (ex.: 7216.10.00).")
        p.ncm = ncm
    if _preenchido(dados, "ean"):
        ean = so_digitos(_texto(dados["ean"], 20))
        if len(ean) not in (8, 12, 13, 14):
            raise ValueError("O código de barras (EAN/GTIN) tem 8, 12, 13 ou 14 números.")
        p.ean = ean
    if p.codigo:
        outro = cache["produtos"][0].get(p.codigo)
        if outro is not None and outro is not p:
            raise ValueError(f"Já existe outro produto com o código {p.codigo}.")
    if novo:
        db.session.add(p)
        if p.codigo:
            cache["produtos"][0][p.codigo] = p
        cache["produtos"][1][_chave(p.nome)] = p
    _ler_saldo(p, dados, autor, r, n)
    if p.preco_auto:
        sugerido = estoque.preco_sugerido(p)
        if sugerido:
            p.preco = sugerido
    return p, novo


def _saldo(tipo, dados, autor, cache, r, n):
    p = _achar_produto(dados, cache)
    if p is None:
        quem = _texto(dados.get("codigo"), 40) or _texto(dados.get("nome"), 160)
        raise ValueError(f"Produto \"{quem}\" não está cadastrado (importe antes a planilha de produtos).")
    if not _preenchido(dados, "saldo"):
        raise ValueError("Preencha o saldo.")
    _ler_saldo(p, dados, autor, r, n)
    return p, False


LIMITES_PESSOA = {"nome": 160, "contato": 120, "telefone": 30, "email": 120, "endereco": 300, "numero": 20,
                  "complemento": 60, "bairro": 60, "municipio": 60, "observacoes": 4000}


def _pessoa(tipo, dados, autor, cache, r, n):
    modelo = Cliente if tipo == "clientes" else Fornecedor
    if tipo not in cache:
        todos = modelo.query.all()
        cache[tipo] = ({x.documento: x for x in todos if x.documento}, {_chave(x.nome): x for x in todos})
    por_doc, por_nome = cache[tipo]
    doc = _digitos(dados.get("documento"), (11, 14)) if _preenchido(dados, "documento") else ""
    if doc and not (cpf_valido(doc) or cnpj_valido(doc)):
        raise ValueError(f"CPF/CNPJ \"{dados['documento']}\" inválido.")
    nome = _texto(dados.get("nome"), 160)
    if doc:
        obj = por_doc.get(doc)
    elif nome:
        obj = por_nome.get(_chave(nome))
    else:
        raise ValueError("Informe o nome ou o CPF/CNPJ.")
    novo = obj is None
    if novo:
        if not nome:
            raise ValueError("Cadastro novo precisa do nome.")
        obj = modelo(ativo=True)
        if tipo == "fornecedores":
            obj.frete_pct = Decimal(0)
    if doc:
        obj.documento = doc
    for campo in COLUNAS[tipo]:
        if campo in ("documento", "limite_credito", "frete_pct") or not _preenchido(dados, campo):
            continue
        v = dados[campo]
        if campo == "ie":
            valor = so_digitos(_texto(v, 20)) if _chave(v) != "isento" else ""
        elif campo == "cep":
            valor = _digitos(v, (8,))
            if len(valor) != 8:
                raise ValueError(f"CEP \"{v}\" precisa de 8 números.")
        elif campo == "cod_municipio":
            valor = _digitos(v, (7,))
            if len(valor) != 7:
                raise ValueError("O código IBGE da cidade tem 7 números.")
        elif campo == "uf":
            valor = _texto(v, 2).upper()
        else:
            valor = _texto(v, LIMITES_PESSOA.get(campo, 60)) if campo != "observacoes" else str(v).strip()[:4000]
        setattr(obj, campo, valor)
    if tipo == "clientes":
        v = _numero(dados.get("limite_credito"), CENTAVO, "Limite de crédito")
        if v is not None:
            obj.limite_credito = v
    else:
        v = _numero(dados.get("frete_pct"), CENTAVO, "Frete %")
        if v is not None:
            if not 0 <= v <= 100:
                raise ValueError("Frete % fica entre 0 e 100.")
            obj.frete_pct = v
    if novo:
        db.session.add(obj)
        if doc:
            por_doc[doc] = obj
        por_nome[_chave(obj.nome)] = obj
    return obj, novo


# ---------- OS antigas (histórico) ----------
def _data_celula(v, nome):
    from datetime import date, datetime
    if v is None or str(v).strip() == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    t = str(v).strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(t[:10], fmt).date()
        except ValueError:
            continue
    raise ValueError(f"{nome}: \"{v}\" não é uma data (use 28/03/2025).")


def _os(tipo, dados, autor, cache, r, n):
    from datetime import datetime, time

    from erp.models import OrdemServico, OSCusto, proximo_numero
    descricao = _texto(dados.get("descricao"), 300)
    if not descricao:
        raise ValueError("Informe o serviço (o que foi feito).")
    fim = _data_celula(dados.get("encerramento"), "Encerramento")
    if fim is None:
        raise ValueError("Informe a data de encerramento.")
    inicio = _data_celula(dados.get("abertura"), "Abertura") or fim
    if inicio > fim:
        raise ValueError("A abertura está depois do encerramento.")
    valor = _numero(dados.get("valor"), CENTAVO, "Valor faturado")
    if not valor or valor <= 0:
        raise ValueError("Informe o valor faturado.")
    peso = _numero(dados.get("peso_kg"), Decimal("0.1"), "Peso")
    if peso is not None and peso < 0:
        raise ValueError("Peso não pode ser negativo.")
    custos = {g: _numero(dados.get(c), CENTAVO, t) for g, c, t in (
        ("material", "custo_material", "Custo de material"), ("mao_de_obra", "custo_mao_obra", "Custo de mão de obra"),
        ("terceiros", "custo_terceiros", "Custo de terceiros"))}
    horas = _numero(dados.get("horas"), MILESIMO, "Horas")
    if any(v is not None and v < 0 for v in list(custos.values()) + [horas]):
        raise ValueError("Custos e horas não podem ser negativos.")
    cliente = None
    nome_cli = _texto(dados.get("cliente"), 160)
    doc = _digitos(dados.get("documento"), (11, 14)) if _preenchido(dados, "documento") else ""
    if nome_cli or doc:
        if "clientes" not in cache:
            todos = Cliente.query.all()
            cache["clientes"] = ({x.documento: x for x in todos if x.documento}, {_chave(x.nome): x for x in todos})
        por_doc, por_nome = cache["clientes"]
        cliente = (por_doc.get(doc) if doc else None) or por_nome.get(_chave(nome_cli))
        if cliente is None:
            if not nome_cli:
                raise ValueError("Cliente novo precisa do nome.")
            cliente = Cliente(nome=nome_cli, documento=doc if doc and (cpf_valido(doc) or cnpj_valido(doc)) else "",
                              ativo=True)
            db.session.add(cliente)
            db.session.flush()
            if cliente.documento:
                por_doc[cliente.documento] = cliente
            por_nome[_chave(nome_cli)] = cliente
            r.avisos.append((n, f"Cliente novo: {nome_cli}"))
    numero_os = None
    if _preenchido(dados, "numero"):
        try:
            numero_os = int(Decimal(str(dados["numero"]).strip()))
        except (ValueError, ArithmeticError):
            raise ValueError(f"Nº da OS \"{dados['numero']}\" não é um número.")
    o = OrdemServico.query.filter_by(numero=numero_os).first() if numero_os else None
    novo = o is None
    if o is not None and not o.importada:
        raise ValueError(f"Já existe a OS {numero_os} feita no sistema: use outro número ou deixe vazio.")
    if novo:
        o = OrdemServico(numero=numero_os or proximo_numero("os"), importada=True, interna=False)
        db.session.add(o)
    meio_dia = time(15, 0)  # 12h em Brasília
    o.descricao, o.cliente_id, o.status = descricao, cliente.id if cliente else None, "encerrada"
    o.aberta_em, o.encerrada_em = datetime.combine(inicio, meio_dia), datetime.combine(fim, meio_dia)
    o.valor_venda, o.peso_historico = valor, peso
    o.observacoes = str(dados.get("observacoes") or "").strip()[:4000] or (o.observacoes or "")
    o.autor = (autor or "")[:120]
    db.session.flush()
    OSCusto.query.filter_by(os_id=o.id, descricao="Importado do histórico").delete()
    for grupo, v in custos.items():
        if v:
            qtd = horas if grupo == "mao_de_obra" and horas else Decimal(1)
            db.session.add(OSCusto(os_id=o.id, grupo=grupo, data=fim, descricao="Importado do histórico", quantidade=qtd,
                                   valor_unitario=(v / qtd).quantize(QUATRO), autor=(autor or "")[:120]))
    if peso is None:
        r.avisos.append((n, "Sem peso do aço: esta OS não entra no orçamento por kg."))
    return o, novo


def _achar_cliente(dados, cache, r, n, modelo=None):
    """Cliente (ou fornecedor) pelo CPF/CNPJ ou pelo nome; cria se não existir. Devolve None sem nome nem documento."""
    modelo = modelo or Cliente
    chave = f"pessoas_{modelo.__tablename__}"
    nome = _texto(dados.get("pessoa") or dados.get("cliente"), 160)
    doc = _digitos(dados.get("documento"), (11, 14)) if _preenchido(dados, "documento") else ""
    if not nome and not doc:
        return None
    if chave not in cache:
        todos = modelo.query.all()
        cache[chave] = ({x.documento: x for x in todos if x.documento}, {_chave(x.nome): x for x in todos})
    por_doc, por_nome = cache[chave]
    x = (por_doc.get(doc) if doc else None) or por_nome.get(_chave(nome))
    if x is None:
        if not nome:
            raise ValueError("Cadastro novo precisa do nome.")
        x = modelo(nome=nome, documento=doc if doc and (cpf_valido(doc) or cnpj_valido(doc)) else "", ativo=True)
        db.session.add(x)
        db.session.flush()
        if x.documento:
            por_doc[x.documento] = x
        por_nome[_chave(nome)] = x
        r.avisos.append((n, f"{'Cliente' if modelo is Cliente else 'Fornecedor'} novo: {nome}"))
    return x


def _os_aberta(tipo, dados, autor, cache, r, n):
    """OS que já está na oficina no dia da virada: entra aberta, com o que já foi gasto nela."""
    from datetime import datetime, time

    from erp.models import OrdemServico, OSCusto, proximo_numero
    from erp.util import hoje
    descricao = _texto(dados.get("descricao"), 300)
    if not descricao:
        raise ValueError("Informe o serviço (o que está sendo feito).")
    inicio = _data_celula(dados.get("abertura"), "Abertura") or hoje()
    if inicio > hoje():
        raise ValueError("A abertura está no futuro.")
    previsao = _data_celula(dados.get("previsao"), "Entrega prevista")
    valor = _numero(dados.get("valor"), CENTAVO, "Valor fechado")
    custos = {g: _numero(dados.get(c), CENTAVO, t) for g, c, t in (
        ("material", "custo_material", "Material já gasto"), ("mao_de_obra", "custo_mao_obra", "Mão de obra já gasta"),
        ("terceiros", "custo_terceiros", "Terceiros já gastos"))}
    horas = _numero(dados.get("horas"), MILESIMO, "Horas")
    if any(v is not None and v < 0 for v in list(custos.values()) + [horas, valor]):
        raise ValueError("Valores e horas não podem ser negativos.")
    cliente = _achar_cliente(dados, cache, r, n)
    numero_os = None
    if _preenchido(dados, "numero"):
        try:
            numero_os = int(Decimal(str(dados["numero"]).strip()))
        except (ValueError, ArithmeticError):
            raise ValueError(f"Nº da OS \"{dados['numero']}\" não é um número.")
    o = OrdemServico.query.filter_by(numero=numero_os).first() if numero_os else None
    novo = o is None
    if o is not None and o.status != "aberta":
        raise ValueError(f"A OS {numero_os} já existe e não está aberta: use outro número ou deixe vazio.")
    if novo:
        o = OrdemServico(numero=numero_os or proximo_numero("os"), interna=False, status="aberta")
        db.session.add(o)
    o.descricao, o.cliente_id = descricao, cliente.id if cliente else o.cliente_id
    o.aberta_em = datetime.combine(inicio, time(15, 0))  # 12h em Brasília
    if previsao:
        o.previsao = previsao
    elif novo:
        r.avisos.append((n, "Sem entrega prevista: a OS não entra no cronograma nem na capacidade."))
    if valor:
        o.valor_venda = valor
    for campo, limite in (("responsavel", 120), ("local_obra", 300)):
        if _preenchido(dados, campo):
            setattr(o, campo, _texto(dados.get(campo), limite))
    o.observacoes = str(dados.get("observacoes") or "").strip()[:4000] or (o.observacoes or "")
    o.autor = o.autor or (autor or "")[:120]
    db.session.flush()
    OSCusto.query.filter_by(os_id=o.id, descricao="Gasto antes do sistema").delete()
    for grupo, v in custos.items():
        if v:
            qtd = horas if grupo == "mao_de_obra" and horas else Decimal(1)
            db.session.add(OSCusto(os_id=o.id, grupo=grupo, data=hoje(), descricao="Gasto antes do sistema",
                                   quantidade=qtd, valor_unitario=(v / qtd).quantize(QUATRO), autor=(autor or "")[:120]))
    return o, novo


def _conta(tipo, dados, autor, cache, r, n):
    """Conta a pagar ou a receber em aberto no dia da virada (a mesma linha de novo não duplica)."""
    from erp.models import Fornecedor, Lancamento, OrdemServico
    from erp.util import hoje
    natureza = _chave(str(dados.get("tipo") or ""))
    natureza = {"pagar": "pagar", "a_pagar": "pagar", "p": "pagar", "despesa": "pagar", "receber": "receber",
                "a_receber": "receber", "r": "receber", "receita": "receber"}.get(natureza)
    if natureza is None:
        raise ValueError("Pagar ou receber: escreva Pagar ou Receber.")
    descricao = _texto(dados.get("descricao"), 160)
    if not descricao:
        raise ValueError("Informe a descrição.")
    valor = _numero(dados.get("valor"), CENTAVO, "Valor")
    if not valor or valor <= 0:
        raise ValueError("Informe o valor.")
    venc = _data_celula(dados.get("vencimento"), "Vencimento")
    if venc is None:
        raise ValueError("Informe o vencimento.")
    pessoa = _achar_cliente(dados, cache, r, n, Fornecedor if natureza == "pagar" else Cliente)
    o = None
    if _preenchido(dados, "os"):
        try:
            o = OrdemServico.query.filter_by(numero=int(Decimal(str(dados["os"]).strip()))).first()
        except (ValueError, ArithmeticError):
            o = None
        if o is None:
            raise ValueError(f"OS {dados['os']} não encontrada (importe as OS em andamento antes).")
    l = Lancamento.query.filter_by(tipo=natureza, valor=valor, vencimento=venc, descricao=descricao,
                                   pago_em=None).first()
    novo = l is None
    if novo:
        l = Lancamento(tipo=natureza, descricao=descricao, valor=valor, vencimento=venc)
        db.session.add(l)
    if pessoa is not None:
        if natureza == "pagar":
            l.fornecedor_id = pessoa.id
        else:
            l.cliente_id = pessoa.id
    if o is not None:
        l.os_id = o.id
    for campo, chave, limite in (("categoria", "categoria", 40), ("documento", "nota", 60), ("parcela", "parcela", 10),
                                 ("observacao", "observacoes", 300)):
        if _preenchido(dados, chave):
            setattr(l, campo, _texto(dados.get(chave), limite))
    if venc < hoje():
        r.avisos.append((n, f"Vencida em {venc:%d/%m/%Y}: entra como atrasada."))
    return l, novo


def _acertar_numeracao_os():
    """As próximas OS do sistema continuam depois do maior número importado."""
    from erp.models import OrdemServico, Sequencia
    maior = db.session.query(db.func.max(OrdemServico.numero)).scalar() or 0
    s = Sequencia.query.filter_by(nome="os").first()
    if s and s.ultimo < maior:
        s.ultimo = maior


# ---------- modelo para baixar ----------
def modelo(tipo):
    """Planilha .xlsx só com os títulos (pronta para preencher) e uma aba com exemplo e explicação de cada coluna."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = TITULOS[tipo][:31]
    colunas = COLUNAS[tipo]
    ws.append([titulo for titulo, _, _ in colunas.values()])
    for i, c in enumerate(ws[1], start=1):
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDE6F7")
        ws.column_dimensions[c.column_letter].width = max(14, len(str(c.value)) + 4)
    ws.freeze_panes = "A2"
    ajuda = wb.create_sheet("Como preencher")
    ajuda.append(["Coluna", "Exemplo", "Como preencher"])
    for c in ajuda[1]:
        c.font = Font(bold=True)
    for titulo, exemplo, explicacao in colunas.values():
        ajuda.append([titulo, exemplo, explicacao or "Opcional."])
    ajuda.append([])
    ajuda.append(["Atenção", "", "Só a primeira aba é lida, a partir da linha dos títulos."])
    ajuda.append(["", "", "Linha que já existe no sistema é atualizada só nas colunas preenchidas."])
    ajuda.append(["", "", "Se alguma linha tiver erro, nada é gravado: corrija e envie de novo."])
    for col, largura in (("A", 22), ("B", 36), ("C", 90)):
        ajuda.column_dimensions[col].width = largura
    saida = io.BytesIO()
    desarmar_planilha(wb).save(saida)
    return saida.getvalue()
