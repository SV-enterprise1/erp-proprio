import re
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENTAVO = Decimal("0.01")
MILESIMO = Decimal("0.001")
QUATRO = Decimal("0.0001")
CEM = Decimal(100)
ZERO = Decimal(0)


def hoje():
    """Data de hoje no horário de Brasília."""
    return (datetime.now(timezone.utc) - timedelta(hours=3)).date()


def data_br(momento):
    return (momento - timedelta(hours=3)).date() if momento else hoje()


def numero(texto, casas=None, padrao=None):
    """Lê '1.234,56', '1234.56' ou 'R$ 10'. Texto vazio devolve `padrao`; inválido levanta ValueError."""
    if isinstance(texto, (int, float, Decimal)):
        v = Decimal(str(texto))
    else:
        t = (texto or "").replace("R$", "").replace(" ", "").replace("%", "")
        if not t:
            if padrao is None:
                raise ValueError("vazio")
            return padrao
        if "," in t:
            t = t.replace(".", "").replace(",", ".")
        try:
            v = Decimal(t)
        except InvalidOperation:
            raise ValueError(texto)
    if not v.is_finite():
        raise ValueError(texto)
    return v.quantize(casas, ROUND_HALF_UP) if casas else v


_MILHAR = re.compile(r"^\s*(R\$)?\s*-?\d{1,3}(\.\d{3})+\s*$")


def dinheiro(texto, casas=None, padrao=None):
    """Valor digitado em reais: como numero(), mas "3.800" é três mil e oitocentos (ponto de milhar, como se
    escreve no Brasil). "3,8" e "3.8" continuam três vírgula oito. Não use em quantidades ou fatores."""
    if isinstance(texto, str) and _MILHAR.match(texto):
        texto = texto.replace(".", "")
    return numero(texto, casas, padrao)


def data(texto, padrao=None):
    if not texto:
        return padrao
    return date.fromisoformat(texto)


def ler_prazos(texto):
    """'30/60/90' -> [30, 60, 90]; vazio -> []. Levanta ValueError."""
    t = (texto or "").replace(" ", "").replace(",", "/").strip("/")
    if not t:
        return []
    dias = [int(x) for x in t.split("/")]
    if len(dias) > 24 or any(not 0 <= d <= 720 for d in dias):
        raise ValueError(texto)
    return dias


def parcelas(total, dias, base):
    """[(rotulo, vencimento, valor)] dividindo `total` pelos prazos (a última leva a sobra dos centavos)."""
    dias = dias or [0]
    total = Decimal(total).quantize(CENTAVO)
    valor = (total / len(dias)).quantize(CENTAVO, "ROUND_DOWN")
    return [(f"{n}/{len(dias)}" if len(dias) > 1 else "", base + timedelta(days=d),
             valor if n < len(dias) else total - valor * (len(dias) - 1)) for n, d in enumerate(dias, 1)]


def mais_meses(d, n):
    mes = d.month - 1 + n
    ano, mes = d.year + mes // 12, mes % 12 + 1
    for dia in (d.day, 30, 29, 28):
        try:
            return date(ano, mes, dia)
        except ValueError:
            continue


def so_digitos(texto, limite=14):
    return "".join(c for c in (texto or "") if c.isdigit())[:limite]


def brl(v):
    v = Decimal(str(v or 0))
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def qtd(v):
    """Quantidade sem zeros sobrando: 2.000 -> 2; 1.500 -> 1,5."""
    v = Decimal(str(v or 0))
    t = f"{v.normalize():f}" if v == v.to_integral() else f"{v:f}".rstrip("0").rstrip(".")
    if "." in t:
        inteiro, dec = t.split(".")
        return f"{int(inteiro):,}".replace(",", ".") + "," + dec
    return f"{int(Decimal(t)):,}".replace(",", ".")


def campo(v):
    """Número para preencher um campo de formulário: sem separador de milhar, vírgula decimal (1234,5)."""
    v = Decimal(str(v or 0))
    t = f"{v:f}"
    if "." in t:
        t = t.rstrip("0").rstrip(".")
    return t.replace(".", ",")


def _digito(base, pesos):
    resto = sum(int(d) * p for d, p in zip(base, pesos)) % 11
    return "0" if resto < 2 else str(11 - resto)


def cpf_valido(cpf):
    if len(cpf or "") != 11 or cpf == cpf[0] * 11 or not cpf.isdigit():
        return False
    d1 = _digito(cpf[:9], range(10, 1, -1))
    return cpf[9:] == d1 + _digito(cpf[:9] + d1, range(11, 1, -1))


def cnpj_valido(cnpj):
    if len(cnpj or "") != 14 or cnpj == cnpj[0] * 14 or not cnpj.isdigit():
        return False
    pesos = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    d1 = _digito(cnpj[:12], pesos)
    return cnpj[12:] == d1 + _digito(cnpj[:12] + d1, [6] + pesos)


def desarmar_planilha(wb):
    """Nenhum texto vira fórmula: o openpyxl grava como fórmula todo texto que começa com "=", e um nome de fornecedor
    (vindo do XML da nota), uma descrição ou o estabelecimento lido de um recibo poderiam rodar no Excel de quem abre
    (ex.: mandar dados para fora). O sistema não exporta fórmulas de propósito, então todas viram texto."""
    for ws in wb.worksheets:
        for linha in ws.iter_rows():
            for c in linha:
                if c.data_type == "f":
                    c.data_type = "s"
    return wb
