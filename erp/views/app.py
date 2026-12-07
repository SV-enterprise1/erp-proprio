"""Aplicativo instalável (PWA): manifesto, service worker, tela sem conexão e instruções de instalação.

O app é o próprio sistema publicado, aberto em tela cheia a partir do ícone. O service worker guarda só os arquivos
estáticos (estilo, scripts, ícones) e a tela "sem conexão"; páginas com dados nunca ficam guardadas no aparelho."""
import hashlib
import os

from flask import Blueprint, current_app, render_template, url_for

bp = Blueprint("app", __name__)
NOME = "ERP"
COR = "#0A2A6B"


def versao():
    """Muda a cada publicação (o Render informa o commit; fora dele, o conteúdo dos arquivos estáticos): o app baixa
    os arquivos novos e apaga os antigos."""
    v = os.getenv("RENDER_GIT_COMMIT") or current_app.config.get("VERSAO_APP")
    if not v:
        h = hashlib.sha1()
        for nome in ("erp.css", "erp.js"):
            with open(os.path.join(current_app.static_folder, nome), "rb") as f:
                h.update(f.read())
        v = h.hexdigest()
    return v[:12]


@bp.get("/manifest.webmanifest")
def manifesto():
    icone = lambda nome, lado, uso="any": {"src": url_for("static", filename=f"app/{nome}"), "sizes": f"{lado}x{lado}",
                                           "type": "image/png", "purpose": uso}
    atalhos = [("Modo campo (sem internet)", "Campo", "campo.tela"), ("Apontar horas", "Apontar", "apont.inicio"), ("Ordens de serviço", "OS", "almox.lista"),
               ("Saída de material", "Saída", "almox.saida"), ("Cotações", "Cotações", "cot.lista")]
    dados = {
        "name": NOME, "short_name": NOME, "id": "/", "start_url": "/?app=1", "scope": "/",
        "display": "standalone", "orientation": "any", "lang": "pt-BR", "dir": "ltr",
        "background_color": "#EDF0F5", "theme_color": COR,
        "description": "Ordens de serviço, almoxarifado, compras e financeiro da metalúrgica.",
        "categories": ["business", "productivity"],
        "icons": [icone("icone-192.png", 192), icone("icone-512.png", 512),
                  icone("icone-maskable-192.png", 192, "maskable"), icone("icone-maskable-512.png", 512, "maskable")],
        "shortcuts": [{"name": nome, "short_name": curto, "url": url_for(ep),
                       "icons": [{"src": url_for("static", filename="app/icone-192.png"), "sizes": "192x192"}]}
                      for nome, curto, ep in atalhos],
    }
    resp = current_app.response_class(current_app.json.dumps(dados), mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@bp.get("/sw.js")
def service_worker():
    arquivos = [url_for("app.offline"), url_for("campo.tela"), url_for("visita.campo")] + [url_for("static", filename=f) for f in (
        "erp.css", "erp.js", "campo.js", "visita.js", "leitor.js", "vendor/zxing.min.js", "app/icone-192.png", "app/icone-512.png", "app/favicon.png", "app/apple-touch-icon.png")]
    corpo = render_template("app/sw.js", versao=versao(), arquivos=arquivos, offline=url_for("app.offline"))
    resp = current_app.response_class(corpo, mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"  # o navegador confere a versão a cada abertura
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@bp.get("/offline")
def offline():
    return render_template("app/offline.html")


@bp.get("/app")
def instalar():
    return render_template("app/instalar.html")


# App Android (Trusted Web Activity): o site declara que confia no app assinado com esta chave, e o app abre o
# ERP em tela cheia, sem a barra do navegador. Trocar a chave exige publicar a nova impressão digital aqui.
APP_ANDROID = "br.com.erpproprio.app"
ANDROID_SHA256 = ["27:2A:91:04:A1:B6:39:FA:AD:41:A2:3B:8B:DE:CA:B5:7C:D8:26:B0:8B:82:56:9D:EC:47:4D:E8:FF:9E:2C:26"]


@bp.get("/.well-known/assetlinks.json")
def assetlinks():
    from flask import jsonify
    return jsonify([{"relation": ["delegate_permission/common.handle_all_urls"],
                     "target": {"namespace": "android_app", "package_name": APP_ANDROID,
                                "sha256_cert_fingerprints": ANDROID_SHA256}}])
