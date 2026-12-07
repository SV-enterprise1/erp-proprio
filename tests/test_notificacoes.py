"""Notificações no celular (Web Push): criptografia conferida decifrando como o aparelho decifra, assinatura VAPID,
inscrição, preferências, quem recebe, rotina diária sem repetir, inscrição vencida e gatilhos."""
import json
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from erp.models import AvisoEnviado, Fornecedor, Lancamento, PushInscricao, Usuario, db
from erp.services import almox, avisos, cotacao, pedido_preco, webpush
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_almox import BaseAlmox

FCM = "https://fcm.googleapis.com/fcm/send/abc123"


def aparelho():
    """Chaves de um 'aparelho' de teste (como o navegador gera)."""
    privada = ec.generate_private_key(ec.SECP256R1())
    publica = privada.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = b"0123456789abcdef"
    return privada, webpush.b64(publica), webpush.b64(auth)


def decifrar(corpo, privada, p256dh, auth):
    """Lado do aparelho (RFC 8291): só quem tem a chave privada lê."""
    salt, idlen = corpo[:16], corpo[20]
    as_publica_bytes = corpo[21:21 + idlen]
    cifrado = corpo[21 + idlen:]
    as_publica = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_publica_bytes)
    ecdh = privada.exchange(ec.ECDH(), as_publica)
    prk_chave = webpush._hmac(webpush.de_b64(auth), ecdh)
    ikm = webpush._hmac(prk_chave, b"WebPush: info\x00" + webpush.de_b64(p256dh) + as_publica_bytes + b"\x01")
    prk = webpush._hmac(salt, ikm)
    cek = webpush._hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = webpush._hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    claro = AESGCM(cek).decrypt(nonce, cifrado, None)
    assert claro.endswith(b"\x02")
    return json.loads(claro[:-1])


class Resposta:
    def __init__(self, status):
        self.status_code, self.text = status, ""


class TestNotificacoes(BaseAlmox):
    def inscrever(self, email="um@x.com", endpoint=FCM):
        privada, p256dh, auth = aparelho()
        h = self.cliente_http(email)
        r = h.post("/avisos/inscrever", json={"inscricao": {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
                                              "aparelho": "Android · Chrome (app)"}, headers={"X-CSRF": h.token})
        return r, (privada, p256dh, auth), h

    def test_criptografia_e_vapid(self):
        with self.app.app_context():
            chave = webpush.chave_publica_b64()
            self.assertEqual(len(webpush.de_b64(chave)), 65)
            self.assertEqual(chave, webpush.chave_publica_b64())  # a mesma a cada vez (vem da SECRET_KEY)
            privada, p256dh, auth = aparelho()
            with mock.patch.object(webpush.requests, "post", return_value=Resposta(201)) as post:
                webpush.enviar({"endpoint": FCM, "p256dh": p256dh, "auth": auth},
                               {"titulo": "OS 12 atrasada", "texto": "ação"}, "https://erp.exemplo")
            corpo, cab = post.call_args.kwargs["data"], post.call_args.kwargs["headers"]
            self.assertEqual(decifrar(corpo, privada, p256dh, auth)["titulo"], "OS 12 atrasada")
            self.assertEqual(cab["Content-Encoding"], "aes128gcm")
            # assinatura VAPID confere com a chave pública do servidor
            t = cab["Authorization"].split("t=")[1].split(",")[0]
            k = cab["Authorization"].split("k=")[1]
            self.assertEqual(k, chave)
            cabeca, carga, assinatura = t.split(".")
            sig = webpush.de_b64(assinatura)
            publica = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.de_b64(k))
            publica.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                           f"{cabeca}.{carga}".encode(), ec.ECDSA(hashes.SHA256()))
            claims = json.loads(webpush.de_b64(carga))
            self.assertEqual((claims["aud"], claims["sub"]), ("https://fcm.googleapis.com", "https://erp.exemplo"))
            # endereço que não é de serviço de push: nem tenta
            self.assertFalse(webpush.endpoint_valido("https://site-qualquer.com/x"))
            self.assertFalse(webpush.endpoint_valido("http://fcm.googleapis.com/x"))
            self.assertTrue(webpush.endpoint_valido("https://web.push.apple.com/QW"))
            self.assertTrue(webpush.endpoint_valido("https://wns2-par02p.notify.windows.com/w/?token=1"))
            with mock.patch.object(webpush.requests, "post", return_value=Resposta(410)):
                with self.assertRaises(webpush.Expirada):
                    webpush.enviar({"endpoint": FCM, "p256dh": p256dh, "auth": auth}, {}, "x")

    def test_inscricao_preferencias_e_tela(self):
        r, (privada, p256dh, auth), h = self.inscrever()
        self.assertEqual(r.get_json(), {"ok": True})
        _, (privada, p256dh, auth), h = self.inscrever()  # de novo, o mesmo aparelho (chaves novas): não duplica
        r, _, _ = self.inscrever(endpoint="https://evil.example.com/push")
        self.assertEqual(r.status_code, 400)
        with usar_empresa(self.e1):
            self.assertEqual(PushInscricao.query.count(), 1)
        html = h.get("/avisos").get_data(as_text=True)
        for texto in ("Ativar notificações", "Fornecedor respondeu a cotação", "Contas vencendo hoje",
                      "Android · Chrome (app)", "data-chave="):
            self.assertIn(texto, html)
        self.assertNotIn("style=", html)
        h.post("/avisos", data={"_csrf": h.token, "acao": "preferencias", "tipo": ["os_atrasada"]})
        with usar_empresa(self.e1):
            u = Usuario.query.filter_by(email="um@x.com").one()
            self.assertEqual(avisos.desligados(u), {"cotacao_resposta", "ia_pronta", "contas_dia", "proposta_resposta", "entrega_assinada", "resumo_semanal", "sst", "manutencao", "caixa", "pedido_atrasado", "fornecedor_pedido", "erro_sistema", "avaliacao_cliente", "agenda_amanha", "chamado_garantia", "pos_obra", "rh", "documentos", "ferramentas", "despesa", "nc", "desenho"})
        with mock.patch.object(webpush.requests, "post", return_value=Resposta(201)) as post:
            r = h.post("/avisos", data={"_csrf": h.token, "acao": "teste"}, follow_redirects=True)
        self.assertIn("teste enviada para 1 aparelho", r.get_data(as_text=True))
        self.assertEqual(decifrar(post.call_args.kwargs["data"], privada, p256dh, auth)["url"], "/avisos")
        sw = self.app.test_client().get("/sw.js").get_data(as_text=True)
        self.assertIn('addEventListener("push"', sw)
        self.assertIn("notificationclick", sw)

    def test_quem_recebe_e_inscricao_vencida(self):
        self.usuario("vendedor", "vend@x.com")
        self.usuario("financeiro", "fin@x.com")
        self.inscrever("um@x.com", FCM + "dono")
        self.inscrever("vend@x.com", FCM + "vend")
        _, (pf, kf, af), _ = self.inscrever("fin@x.com", FCM + "fin")
        with usar_empresa(self.e1):
            with mock.patch.object(webpush.requests, "post", return_value=Resposta(201)) as post:
                n = avisos.avisar("contas_dia", "Contas", "2 a pagar hoje", "/financeiro/alertas")
            self.assertEqual(n, 2)  # dono e financeiro; vendedor não tem financeiro
            destinos = {c.args[0] for c in post.call_args_list}
            self.assertEqual(destinos, {FCM + "dono", FCM + "fin"})
            # o aparelho do financeiro desinstalou o app: a inscrição some
            def responde(url, **kw):
                return Resposta(410 if url.endswith("fin") else 201)
            with mock.patch.object(webpush.requests, "post", side_effect=responde):
                avisos.avisar("contas_dia", "Contas", "x")
            self.assertEqual({x.endpoint for x in PushInscricao.query.all()}, {FCM + "dono", FCM + "vend"})

    def test_rotina_diaria_uma_vez_so(self):
        _, (privada, p256dh, auth), _ = self.inscrever()
        with usar_empresa(self.e1):
            o = almox.nova_os("Portão", "Ana", previsao=hoje() - timedelta(days=2))
            db.session.add(Lancamento(tipo="pagar", descricao="Aço", valor=Decimal("1500"), vencimento=hoje()))
            db.session.add(Lancamento(tipo="receber", descricao="OS 3", valor=Decimal("800"),
                                      vencimento=hoje() - timedelta(days=5)))
            db.session.commit()
            cedo = datetime.combine(hoje(), datetime.min.time()) + timedelta(hours=6)
            from erp.services import previsao_caixa
            with mock.patch.object(webpush.requests, "post", return_value=Resposta(201)) as post, \
                    mock.patch.object(previsao_caixa, "texto_aviso", return_value=("", "")):  # o aviso de segunda tem teste próprio
                self.assertEqual(avisos.rotina(cedo), [])  # antes das 7h, nada
                linhas = avisos.rotina(cedo + timedelta(hours=2))
                db.session.commit()
                self.assertEqual(len(linhas), 2)
                mensagens = [decifrar(c.kwargs["data"], privada, p256dh, auth) for c in post.call_args_list]
                self.assertEqual(mensagens[0]["titulo"], "1 OS atrasada(s)")
                self.assertIn(f"OS {o.numero}", mensagens[0]["texto"])
                self.assertIn("1 a pagar hoje (R$ 1.500,00)", mensagens[1]["texto"])
                self.assertIn("1 a receber vencida(s)", mensagens[1]["texto"])
                avisos.rotina(cedo + timedelta(hours=3))  # uma hora depois: não repete
                self.assertEqual(post.call_count, 2)
            self.assertEqual(AvisoEnviado.query.count(), 2)

    def test_fornecedor_respondeu_avisa_compras(self):
        _, (privada, p256dh, auth), _ = self.inscrever()
        with usar_empresa(self.e1):
            p = self.material()
            o = almox.nova_os("Escada", "Ana")
            c = cotacao.nova(o, "Ana")
            item = cotacao.incluir(c, p, Decimal(10))
            f = Fornecedor(nome="Aço Forte")
            db.session.add(f)
            db.session.flush()
            x = cotacao.adicionar_fornecedor(c, f)
            db.session.commit()
            from werkzeug.datastructures import MultiDict
            with mock.patch.object(webpush.requests, "post", return_value=Resposta(201)) as post:
                pedido_preco.salvar_resposta(c, x, MultiDict({f"preco_{item.id}": "15"}))
            msg = decifrar(post.call_args.kwargs["data"], privada, p256dh, auth)
            self.assertEqual(msg["titulo"], f"Aço Forte respondeu a cotação #{c.numero}")
            self.assertEqual(msg["url"], f"/compras/cotacoes/{c.id}#pedir")

    def test_aviso_nao_derruba_a_acao(self):
        self.inscrever()
        with usar_empresa(self.e1):
            with mock.patch.object(webpush.requests, "post", side_effect=webpush.requests.ConnectionError):
                self.assertEqual(avisos.avisar("os_atrasada", "x", "y"), 1)  # falhou o envio, seguiu
            self.assertEqual(PushInscricao.query.count(), 1)  # falha de rede não apaga a inscrição
