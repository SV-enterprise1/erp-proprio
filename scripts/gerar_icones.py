"""Gera os ícones do aplicativo (PWA) em erp/static/app/. Rode de novo só se mudar o desenho.

    python scripts/gerar_icones.py [caminho/da/fonte-negrito.ttf]
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

AZUL_ESCURO, AZUL = (10, 42, 107), (27, 77, 219)
PASTA = os.path.join(os.path.dirname(__file__), "..", "erp", "static", "app")
FONTE = sys.argv[1] if len(sys.argv) > 1 else "/usr/share/fonts/opentype/inter/InterDisplay-Bold.otf"


def desenhar(lado, margem=0.0, cantos=True):
    """Quadrado azul-escuro com "ERP" em branco e uma barra azul (perfil de aço) embaixo. `margem` é a área
    segura dos ícones "maskable" (o Android recorta em círculo/gota)."""
    img = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    raio = int(lado * 0.22) if cantos else 0
    d.rounded_rectangle((0, 0, lado - 1, lado - 1), raio, fill=AZUL_ESCURO)
    util = lado * (1 - 2 * margem)
    x0 = lado * margem
    fonte = ImageFont.truetype(FONTE, int(util * 0.36))
    texto = "ERP"
    caixa = d.textbbox((0, 0), texto, font=fonte)
    larg, alt = caixa[2] - caixa[0], caixa[3] - caixa[1]
    ty = x0 + util * 0.30
    d.text(((lado - larg) / 2 - caixa[0], ty - caixa[1]), texto, font=fonte, fill="white")
    barra_y = ty + alt + util * 0.09
    d.rounded_rectangle((x0 + util * 0.22, barra_y, x0 + util * 0.78, barra_y + util * 0.075), int(util * 0.02),
                        fill=AZUL)
    return img


def main():
    os.makedirs(PASTA, exist_ok=True)
    for lado in (192, 512):
        desenhar(lado).save(os.path.join(PASTA, f"icone-{lado}.png"), optimize=True)
        desenhar(lado, margem=0.12, cantos=False).save(os.path.join(PASTA, f"icone-maskable-{lado}.png"), optimize=True)
    desenhar(180, cantos=False).convert("RGB").save(os.path.join(PASTA, "apple-touch-icon.png"), optimize=True)
    desenhar(64).save(os.path.join(PASTA, "favicon.png"), optimize=True)


if __name__ == "__main__":
    main()
