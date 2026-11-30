"""Visita técnica (envio do aparelho sem duplicar, fotos e croqui, vira OS), proposta escrita pela IA (simulada) e
cópia de segurança (dados da empresa, sem segredos, com arquivos; cópia automática pelas rotinas)."""
import base64
import io
import json
import zipfile
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from erp.models import Cliente, Empresa, OrdemServico, OSAnexo, VisitaTecnica, db
from erp.services import almox, correspondencia, proposta_ia
from erp.tenant import usar_empresa
from tests.test_almox import BaseAlmox

TOKEN = "t" * 32


def imagem(formato="JPEG"):
    b = io.BytesIO()
    Image.new("RGB", (40, 30), (90, 120, 200)).save(b, formato)
    mime = "image/jpeg" if formato == "JPEG" else "image/png"
    return f"data:{mime};base64," + base64.b64encode(b.getvalue()).decode()


def visita_json(chave="abc12345xyz"):
    return {"chave": chave, "cliente_nome": "Padaria Bom Pão", "telefone": "(19) 98888-7777",
            "endereco": "Rua das Flores, 10", "data": "2026-11-28", "servico": "Escada marinheiro com gaiola",
            "medidas": [{"descricao": "altura da laje", "valor": "6,20", "unidade": "m"}, {"descricao": "", "valor": ""}],
            "observacoes": "Acesso pelos fundos.", "fotos": [{"imagem": imagem(), "legenda": "fachada"}],
            "croqui": imagem("PNG")}


class TestVisita(BaseAlmox):
    def test_envio_sem_duplicar_e_vira_os(self):
        h = self.cliente_http("um@x.com")
        self.assertIn("visita.js", self.app.test_client().get("/visita").get_data(as_text=True))
        self.assertIn("/visita", h.get("/sw.js").get_data(as_text=True))
        r1 = h.post("/api/visitas/enviar", json=visita_json(), headers={"X-CSRF": h.token}).get_json()
        r2 = h.post("/api/visitas/enviar", json=visita_json(), headers={"X-CSRF": h.token}).get_json()
        self.assertEqual((r1["ok"], r1["nova"], r2["nova"], r1["id"]), (True, True, False, r2["id"]))
        self.assertEqual(self.app.test_client().post("/api/visitas/enviar", json=visita_json("outra12345")).status_code, 400)
        with usar_empresa(self.e1):
            v = VisitaTecnica.query.one()
            self.assertEqual(len(v.fotos), 1)
            self.assertTrue(v.croqui.startswith(b"\x89PNG"))
            self.assertEqual(json.loads(v.medidas), [{"descricao": "altura da laje", "valor": "6,20", "unidade": "m"}])
            vid = v.id
        html = h.get(f"/visitas/{vid}").get_data(as_text=True)
        self.assertIn("altura da laje", html)
        self.assertIn("orcamento-rapido?descricao=", html)
        self.assertNotIn("style=", html)
        self.assertEqual(h.get(f"/visitas/{vid}/croqui").mimetype, "image/png")
        r = h.post(f"/visitas/{vid}", data={"_csrf": h.token, "acao": "criar_os"})
        with usar_empresa(self.e1):
            v = db.session.get(VisitaTecnica, vid)
            o = v.os
            self.assertEqual(o.descricao, "Escada marinheiro com gaiola")
            self.assertEqual(o.cliente.nome, "Padaria Bom Pão")
            self.assertEqual(OSAnexo.query.filter_by(os_id=o.id).count(), 2)  # foto e croqui
            self.assertIn("Rua das Flores", o.observacoes)
        self.assertTrue(r.headers["Location"].endswith(f"/os/{o.id}"))
        # vendedor registra visita, mas não abre OS
        self.usuario("vendedor", "vend@x.com")
        v2 = self.cliente_http("vend@x.com")
        self.assertTrue(v2.post("/api/visitas/enviar", json=visita_json("vend123456"), headers={"X-CSRF": v2.token}).get_json()["ok"])
        self.assertEqual(v2.post(f"/visitas/{vid}", data={"_csrf": v2.token, "acao": "criar_os"}).status_code, 403)


def resposta_ia(d):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(d))], stop_reason="end_turn")


class TestPropostaIA(BaseAlmox):
    def test_escreve_com_visita_orcamento_e_estilo(self):
        self.app.config["IA_LIGADA"] = True
        with usar_empresa(self.e1):
            c = Cliente(nome="Padaria Bom Pão")
            db.session.add(c)
            db.session.flush()
            antiga = almox.nova_os("Portão de correr", "Ana", cliente_id=c.id)
            antiga.proposta_escopo, antiga.proposta_pagamento = "- Portão em metalon 50x30", "40% no aceite e 60% na entrega"
            o = almox.nova_os("Escada marinheiro", "Ana", cliente_id=c.id)
            o.valor_venda = 4800
            db.session.flush()
            db.session.add(VisitaTecnica(chave="k1234567890", os_id=o.id, data=o.aberta_em.date(), tecnico="Carlos",
                                         servico="Escada com gaiola", medidas='[{"descricao": "altura", "valor": "6,2", "unidade": "m"}]'))
            db.session.commit()
            oid = o.id
        d = {"escopo": "- Fabricação de escada marinheiro com gaiola, 6,2 m", "prazo": "20 dias úteis após o aceite",
             "pagamento": "40% no aceite e 60% na entrega", "validade_dias": 15, "garantia": "12 meses",
             "observacoes": "Não incluso: obra civil e chumbadores.", "pontos_a_confirmar": ["Tipo de pintura"]}
        h = self.cliente_http("um@x.com")
        self.assertIn("Escrever proposta com IA", h.get(f"/os/{oid}/orcamento").get_data(as_text=True))
        with mock.patch.object(correspondencia, "chamar", return_value=resposta_ia(d)) as chamar:
            r = h.post(f"/os/{oid}/orcamento", data={"_csrf": h.token, "acao": "proposta_ia",
                                                     "pedido_ia": "incluir pintura"}, follow_redirects=True)
        texto = chamar.call_args.args[1][0]["content"]
        self.assertIn("Medidas: altura 6,2 m", texto)
        self.assertIn("R$ 4.800,00", texto)
        self.assertIn("40% no aceite e 60% na entrega", texto)  # estilo das propostas anteriores
        self.assertIn("incluir pintura", texto)
        self.assertEqual(chamar.call_args.kwargs["output_config"]["format"]["type"], "json_schema")
        self.assertIn("Confirme: Tipo de pintura", r.get_data(as_text=True))
        with usar_empresa(self.e1):
            o = db.session.get(OrdemServico, oid)
            self.assertEqual((o.proposta_prazo, o.proposta_validade, o.proposta_garantia),
                             ("20 dias úteis após o aceite", 15, "12 meses"))
            self.assertIn("obra civil", o.proposta_obs)


class TestBackup(BaseAlmox):
    def test_copia_manual_e_automatica(self):
        with usar_empresa(self.e1):
            c = Cliente(nome="Construtora Alfa", documento="11444777000161")
            db.session.add(c)
            o = almox.nova_os("Galpão", "Ana")
            from erp.services import anexos
            anexos.anexar(o, "foto.png", base64.b64decode(imagem("PNG").split(",")[1]), "fachada", "Ana")
            o.proposta_token = "segredo-do-link-1234567890"
            db.session.commit()
        with usar_empresa(self.e2):
            db.session.add(Cliente(nome="Cliente da outra empresa"))
            db.session.commit()
        h = self.cliente_http("um@x.com")
        self.assertIn("Baixar os dados", h.get("/config/backup").get_data(as_text=True))
        z = zipfile.ZipFile(io.BytesIO(h.get("/config/backup?baixar=1").data))
        nomes = z.namelist()
        self.assertIn("planilha.xlsx", nomes)
        self.assertIn("LEIAME.txt", nomes)
        clientes = json.loads(z.read("dados/cliente.json"))
        self.assertEqual([x["nome"] for x in clientes], ["Construtora Alfa"])  # nada da outra empresa
        usuarios = json.loads(z.read("dados/usuario.json"))
        self.assertTrue(usuarios and all("senha_hash" not in u for u in usuarios))
        os_ = json.loads(z.read("dados/ordem_servico.json"))
        self.assertTrue(all("proposta_token" not in x for x in os_))
        self.assertNotIn(b"segredo-do-link", b"".join(z.read(n) for n in nomes))
        self.assertFalse(any(n.startswith("arquivos/") for n in nomes))
        completo = zipfile.ZipFile(io.BytesIO(h.get("/config/backup?baixar=1&arquivos=1").data))
        self.assertTrue(any(n.startswith("arquivos/os_anexo/") and n.endswith("foto.png") for n in completo.namelist()))
        # cópia automática (GitHub Actions)
        self.app.config["ROTINAS_TOKEN"] = TOKEN
        anon = self.app.test_client()
        self.assertEqual(anon.post("/rotinas/backup/empresas").status_code, 404)
        ids = anon.post("/rotinas/backup/empresas", headers={"X-Rotinas-Token": TOKEN}).get_json()["empresas"]
        self.assertIn(self.e1, ids)
        r = anon.post(f"/rotinas/backup/{self.e1}", headers={"X-Rotinas-Token": TOKEN})
        self.assertEqual(r.mimetype, "application/zip")
        self.assertIn("dados/lancamento.json", zipfile.ZipFile(io.BytesIO(r.data)).namelist())
        with usar_empresa(self.e1):
            self.assertIsNotNone(db.session.get(Empresa, self.e1).backup_em)
        self.usuario("financeiro", "fin@x.com")
        self.assertNotEqual(self.cliente_http("fin@x.com").get("/config/backup?baixar=1").status_code, 200)
