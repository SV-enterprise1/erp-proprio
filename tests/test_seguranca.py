"""Testes de segurança (os dois pentests viram verificação automática no CI): isolamento entre empresas (IDOR por
id na URL e no corpo), login obrigatório, permissão por papel, CSRF, cabeçalhos, open redirect, portais públicos
por token, XXE no leitor de XML de nota, escalonamento de papel, mass-assignment e robustez numérica."""
import io
import os
import re
import tempfile

from PIL import Image

from erp import CHAVE_FRACA, create_app
from erp.models import (Cliente, Colaborador, Fornecedor, Lancamento, OrdemServico, ProcedimentoSolda, Produto,
                        QualificacaoSoldador, Usuario, db)
from erp.services import almox, anexos
from erp.tenant import usar_empresa
from erp.util import hoje
from tests.test_erp import Base


def _foto():
    b = io.BytesIO()
    Image.new("RGB", (40, 30), (80, 80, 80)).save(b, "PNG")
    return b.getvalue()


class TestSeguranca(Base):
    def _limitado(self):
        """Usuário da empresa 1 só com o financeiro (sem OS, compras, config)."""
        u = Usuario(nome="Op", email="op@x.com", papel="financeiro", empresa_id=self.e1)
        u.definir_senha("senha12345")
        db.session.add(u)
        db.session.commit()
        return u

    def _recursos_da_dois(self):
        """Cria um recurso de cada tipo SÓ na empresa 2 e devolve as URLs que não podem vazar para a empresa 1."""
        with usar_empresa(self.e2):
            cli = Cliente(nome="Cliente B", telefone="(19) 90000-0000")
            forn = Fornecedor(nome="Fornecedor B")
            prod = Produto(nome="Produto B", preco=10, estoque=5)
            col = Colaborador(nome="Soldador B")
            db.session.add_all([cli, forn, prod, col])
            db.session.flush()
            o = almox.nova_os("Obra secreta da B", "Dono B", cliente_id=cli.id)
            a = anexos.anexar(o, "planta.png", _foto(), "planta", "Dono B")
            a.visivel_cliente = False
            lan = Lancamento(tipo="receber", descricao="Fatura B", valor=1000, vencimento=hoje(), os_id=o.id)
            eps = ProcedimentoSolda(codigo="EPS-B", processo="SMAW", arquivo_nome="eps.pdf",
                                    arquivo_mime="application/pdf", arquivo=b"%PDF-1.4 teste")
            db.session.add_all([lan, eps])
            db.session.flush()
            q = QualificacaoSoldador(colaborador_id=col.id, processo="SMAW", realizado_em=hoje(),
                                     arquivo_nome="rqs.pdf", arquivo_mime="application/pdf", arquivo=b"%PDF-1.4 teste")
            db.session.add(q)
            db.session.flush()
            r = {"os": o.id, "cliente": cli.id, "fornecedor": forn.id, "produto": prod.id, "colaborador": col.id,
                 "lancamento": lan.id, "anexo": a.id, "eps": eps.id, "qualif": q.id}
            db.session.commit()
        # (url, tem_controle_positivo): 200 para o dono da 2, 404 para a 1
        return r, [
            (f"/os/{r['os']}", True), (f"/os/{r['os']}/qualidade", True), (f"/os/{r['os']}/orcamento", True),
            (f"/os/{r['os']}/databook.pdf", True), (f"/os/anexo/{r['anexo']}", True),
            (f"/clientes/{r['cliente']}", True), (f"/fornecedores/{r['fornecedor']}", True),
            (f"/produtos/{r['produto']}", True), (f"/financeiro/cobranca/{r['lancamento']}", True),
            (f"/seguranca/colaborador/{r['colaborador']}", True),
            (f"/seguranca/colaborador/{r['colaborador']}/ficha.pdf", True),
            (f"/soldagem/eps/{r['eps']}/documento", True),
            (f"/soldagem/qualificacao/{r['qualif']}/documento", True),
            (f"/pessoas/{r['colaborador']}", True), (f"/os/{r['os']}/rdo", True),
            (f"/ferramentas/termo/{r['colaborador']}.pdf", True),
        ]

    def test_idor_entre_empresas_get(self):
        _r, urls = self._recursos_da_dois()
        # controle positivo: o dono da empresa 2 alcança cada recurso (pega erro de rota e prova o isolamento)
        dois = self.cliente_http("dois@x.com")
        for url, positivo in urls:
            if positivo:
                self.assertLess(dois.get(url).status_code, 400, f"dono da 2 deveria abrir {url}")
        # negativo: o dono da empresa 1 não alcança nenhum (404), e nunca um 500
        um = self.cliente_http("um@x.com")
        for url, _ in urls:
            r = um.get(url)
            self.assertEqual(r.status_code, 404, f"VAZOU: {url} devolveu {r.status_code} para a outra empresa")
            self.assertNotIn(b"Obra secreta", r.data)

    def test_idor_escrita_e_corpo(self):
        r, _ = self._recursos_da_dois()
        um = self.cliente_http("um@x.com")
        # POST mexendo na OS da 2
        self.assertEqual(um.post(f"/os/{r['os']}/qualidade", data={"_csrf": um.token, "acao": "iniciar"}).status_code,
                         404)
        # editar o dono da 2 pelo campo 'id' do form de usuários → achar() filtra → 404
        dois_id = db.session.execute(db.select(Usuario.id).filter_by(email="dois@x.com"),
                                     execution_options={"todas_empresas": True}).scalar()
        self.assertEqual(um.post("/config/usuarios",
                                 data={"_csrf": um.token, "id": str(dois_id), "papel": "vendedor", "ativo": "1"}
                                 ).status_code, 404)
        with usar_empresa(self.e2):
            self.assertEqual(db.session.get(Usuario, dois_id).papel, "dono")

    def test_login_obrigatorio(self):
        anon = self.app.test_client()
        for url in ["/painel", "/os", "/financeiro/", "/config/", "/dono", "/soldagem", "/os/capacidade"]:
            r = anon.get(url)
            self.assertIn(r.status_code, (301, 302), f"{url} abriu sem login ({r.status_code})")
            self.assertIn("/entrar", r.headers.get("Location", ""))

    def test_permissao_por_papel(self):
        self._limitado()
        with usar_empresa(self.e1):
            o = almox.nova_os("OS da 1", "Dono Um")
            db.session.commit()
            oid = o.id
        op = self.cliente_http("op@x.com")
        self.assertEqual(op.post(f"/os/{oid}/qualidade", data={"_csrf": op.token, "acao": "iniciar"}).status_code, 403)
        self.assertIn(op.get("/config/").status_code, (302, 403))
        self.assertIn(op.get("/config/usuarios").status_code, (302, 403))
        # não consegue criar um usuário dono
        op.post("/config/usuarios", data={"_csrf": op.token, "nome": "Hacker", "email": "hack@x.com", "papel": "dono",
                                          "senha": "senha12345"})
        with usar_empresa(self.e1):
            self.assertIsNone(Usuario.query.filter_by(email="hack@x.com").first())

    def test_csrf(self):
        um = self.cliente_http("um@x.com")
        self.assertEqual(um.post("/config/", data={"nome": "X"}).status_code, 400)
        self.assertEqual(um.post("/config/", data={"nome": "X", "_csrf": "falso"}).status_code, 400)

    def test_cabecalhos_de_seguranca(self):
        r = self.cliente_http("um@x.com").get("/painel")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertIn("default-src 'self'", r.headers.get("Content-Security-Policy", ""))
        self.assertNotIn("unsafe-inline", r.headers.get("Content-Security-Policy", ""))

    def test_open_redirect(self):
        for proximo in ("https://evil.example/x", "//evil.example", "/\\evil.example"):
            c = self.app.test_client()
            t = re.search(r'name="_csrf" value="([^"]+)"', c.get("/entrar").get_data(as_text=True)).group(1)
            r = c.post(f"/entrar?proximo={proximo}", data={"email": "um@x.com", "senha": "senha12345", "_csrf": t})
            self.assertNotIn("evil.example", r.headers.get("Location", ""))

    def test_portais_publicos(self):
        r, _ = self._recursos_da_dois()
        from erp.services import portal
        with usar_empresa(self.e2):
            o = db.session.get(OrdemServico, r["os"])
            token = portal.gerar_link(o)
            db.session.commit()
        anon = self.app.test_client()
        self.assertEqual(anon.get("/acompanhar/xxxxxxxxxxxxxxxxxxxxxx").status_code, 404)
        # anexo não-visível não é servido pelo portal, mesmo com o token certo
        self.assertEqual(anon.get(f"/acompanhar/{token}/arquivo/{r['anexo']}").status_code, 404)
        # data book não liberado ao cliente não abre
        self.assertEqual(anon.get(f"/acompanhar/{token}/databook.pdf").status_code, 404)
        self.assertIn(anon.get("/oficina/tv/xxxxxxxxxxxxxxxxxxxxxx").status_code, (302, 404))

    def test_xxe_no_parse_de_xml(self):
        from erp.services import entrada
        seg = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        seg.write("SEGREDO-NAO-VAZA")
        seg.close()
        try:
            xxe = (f'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file://{seg.name}">]>'
                   "<nfeProc><NFe><infNFe><emit><xNome>&e;</xNome></emit></infNFe></NFe></nfeProc>")
            try:
                raiz = entrada._parse(xxe.encode())
                texto = "".join(raiz.itertext()) if raiz is not None else ""
            except Exception:  # recusar o DOCTYPE também é seguro
                texto = ""
            self.assertNotIn("SEGREDO-NAO-VAZA", texto)
        finally:
            os.unlink(seg.name)

    def test_mass_assignment_empresa_id(self):
        um = self.cliente_http("um@x.com")
        um.post("/clientes/novo", data={"_csrf": um.token, "nome": "Cliente Plantado", "documento": "",
                                        "empresa_id": str(self.e2)})
        with usar_empresa(self.e2):
            self.assertIsNone(Cliente.query.filter_by(nome="Cliente Plantado").first())
        with usar_empresa(self.e1):
            self.assertIsNotNone(Cliente.query.filter_by(nome="Cliente Plantado").first())

    def test_robustez_numerica(self):
        um = self.cliente_http("um@x.com")
        for valor in ("-1000", "abc", "1e999", "99999999999999999999", "0", ""):
            r = um.post("/financeiro/novo", data={"_csrf": um.token, "tipo": "pagar", "descricao": "t",
                                                  "valor": valor, "vencimento": "2027-01-01"})
            self.assertNotEqual(r.status_code, 500, f"valor {valor!r} causou 500")

    def test_producao_recusa_segredo_fraco(self):
        with self.assertRaises(RuntimeError):
            create_app({"PRODUCAO": True, "SECRET_KEY": CHAVE_FRACA, "SQLALCHEMY_DATABASE_URI": "sqlite://"})
        with self.assertRaises(RuntimeError):
            create_app({"PRODUCAO": True, "SECRET_KEY": "curta", "SQLALCHEMY_DATABASE_URI": "sqlite://"})
