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
from erp.util import CENTAVO, MILESIMO, QUATRO, cnpj_valido, cpf_valido, numero, so_digitos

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
}
TITULOS = {"produtos": "Produtos e materiais", "saldos": "Saldos de estoque", "clientes": "Clientes",
           "fornecedores": "Fornecedores"}
# quem pode importar cada planilha (áreas de Usuario.pode)
AREAS = {"produtos": ("produtos",), "saldos": ("estoque",), "clientes": ("clientes",),
         "fornecedores": ("fornecedores",)}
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
        if {"nome", "codigo", "documento"} & set(chaves):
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
    fn = {"produtos": _produto, "saldos": _saldo, "clientes": _pessoa, "fornecedores": _pessoa}[tipo]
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
                    r.erros.append((n, f"Repetida: a linha {vistos[id(obj)]} já trata do mesmo cadastro."))
                    continue
                vistos[id(obj)] = n
                if novo:
                    r.novos += 1
                else:
                    r.atualizados += 1
        if gravar and not r.erros:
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
    wb.save(saida)
    return saida.getvalue()
