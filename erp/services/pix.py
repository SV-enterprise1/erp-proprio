"""PIX próprio: QR code e "copia e cola" com a chave PIX da empresa, no padrão BR Code do Banco Central (EMV, PIX
estático com valor e identificador). Não depende de banco nem de serviço pago: o dinheiro cai direto na conta da
chave. A baixa é pela conciliação bancária (o valor e o identificador aparecem no extrato)."""
import io
import re
import unicodedata
from decimal import Decimal


class ErroPix(Exception):
    pass


def _ascii(texto, limite):
    t = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    t = re.sub(r"[^A-Za-z0-9 .\-/]", " ", t)
    return " ".join(t.split())[:limite]


def normalizar_chave(chave):
    """Valida e padroniza a chave: CPF/CNPJ (só números), e-mail, celular (+55...) ou aleatória (EVP)."""
    c = (chave or "").strip()
    if not c:
        raise ErroPix("Informe a chave PIX da empresa.")
    if "@" in c:
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", c) or len(c) > 77:
            raise ErroPix("E-mail inválido como chave PIX.")
        return c.lower()
    if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", c):
        return c.lower()
    digitos = re.sub(r"\D", "", c)
    if c.startswith("+") or (len(digitos) in (12, 13) and digitos.startswith("55")):
        if len(digitos) not in (12, 13):
            raise ErroPix("Celular como chave PIX: +55, DDD e número (ex.: +5519999991234).")
        return "+" + digitos
    if len(digitos) in (10, 11) and re.fullmatch(r"\(?\d{2}\)?\s*9?\d{4}[\s-]?\d{4}", c) and not c.isdigit():
        return "+55" + digitos  # celular escrito como (19) 99999-1234
    if len(digitos) in (11, 14):
        return digitos  # CPF ou CNPJ (11 números puros contam como CPF: celular, use +55)
    raise ErroPix("Chave PIX não reconhecida: use CPF/CNPJ, e-mail, celular com +55 ou a chave aleatória.")


def _campo(id_, valor):
    return f"{id_}{len(valor):02d}{valor}"


def crc16(texto):
    crc = 0xFFFF
    for b in texto.encode():
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return f"{crc:04X}"


def payload(chave, nome, cidade, valor=None, txid="***", mensagem=""):
    """O texto do "copia e cola" (também é o conteúdo do QR)."""
    chave = normalizar_chave(chave)
    nome, cidade = _ascii(nome, 25), _ascii(cidade, 15)
    if not nome or not cidade:
        raise ErroPix("Informe o nome do recebedor e a cidade do PIX nas configurações da empresa.")
    txid = re.sub(r"[^A-Za-z0-9]", "", txid or "")[:25] or "***"
    conta = _campo("00", "br.gov.bcb.pix") + _campo("01", chave)
    msg = _ascii(mensagem, 40)
    if msg and len(conta) + len(msg) + 4 <= 99:
        conta += _campo("02", msg)
    texto = _campo("00", "01") + _campo("26", conta) + _campo("52", "0000") + _campo("53", "986")
    if valor is not None:
        v = Decimal(valor).quantize(Decimal("0.01"))
        if v <= 0:
            raise ErroPix("Valor do PIX precisa ser maior que zero.")
        texto += _campo("54", f"{v:.2f}")
    texto += _campo("58", "BR") + _campo("59", nome) + _campo("60", cidade) + _campo("62", _campo("05", txid))
    texto += "6304"
    return texto + crc16(texto)


def qr_svg(texto):
    """QR code em SVG (só caminhos, sem estilo inline) para pôr direto na página."""
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(texto, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    saida = io.BytesIO()
    img.save(saida)
    svg = saida.getvalue().decode()
    svg = svg[svg.index("<svg"):]
    svg = re.sub(r'\s(width|height)="[^"]*"', "", svg, count=2)  # o tamanho vem do CSS
    return svg.replace("<svg", '<svg class="qr-pix" role="img" aria-label="QR code do PIX"', 1)


def da_empresa(e):
    return bool(e and e.pix_chave and e.pix_nome and e.pix_cidade)


def cobranca(e, l, os_numero=None):
    """PIX de uma parcela do contas a receber: {"copia_cola", "svg", "txid"}."""
    txid = f"OS{os_numero}P{l.id}" if os_numero else f"L{l.id}"
    texto = payload(e.pix_chave, e.pix_nome, e.pix_cidade, l.valor, txid,
                    f"OS {os_numero}" if os_numero else (l.descricao or ""))
    return {"copia_cola": texto, "svg": qr_svg(texto), "txid": txid}
