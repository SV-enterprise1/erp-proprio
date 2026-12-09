import os
import sys
from datetime import timedelta

import click
from dotenv import load_dotenv
from flask import Flask, render_template
from flask_migrate import Migrate

from erp.models import db
from erp.util import brl, campo, qtd

load_dotenv()

PASTA_MIGRACOES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "migrations")

CHAVE_FRACA = "troque-esta-chave-em-producao"


def create_app(config=None):
    app = Flask(__name__)
    url = os.getenv("DATABASE_URL") or "sqlite:///" + os.path.join(app.instance_path, "erp.db")
    # PostgreSQL sempre pelo driver psycopg 3 (o padrão do SQLAlchemy 2.1; o Neon e o Render dão "postgres(ql)://")
    for prefixo in ("postgres://", "postgresql://"):
        if url.startswith(prefixo):
            url = "postgresql+psycopg://" + url[len(prefixo):]
    producao = os.getenv("PRODUCAO") == "1"  # publicado na internet (Render)
    app.config.update(
        PRODUCAO=producao,
        SECRET_KEY=os.getenv("SECRET_KEY") or CHAVE_FRACA,
        SQLALCHEMY_DATABASE_URI=url,
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True, "pool_recycle": 280},  # o Neon fecha conexões paradas
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=producao or bool(os.getenv("COOKIE_SEGURO")),
        # quem pode criar empresa em /criar-conta (em produção, só o primeiro acesso, com o banco vazio)
        CADASTRO_ABERTO=os.getenv("CADASTRO_ABERTO", "0" if producao else "1") == "1",
        ROTINAS_TOKEN=os.getenv("ROTINAS_TOKEN", ""),  # senha do endereço que roda as rotinas de hora em hora
        MAX_CONTENT_LENGTH=60 * 1024 * 1024,  # ZIP de XMLs, extratos e várias fotos de celular de uma vez
        NFE_PROVEDOR=os.getenv("NFE_PROVEDOR", "sefaz"),  # sefaz (direto, com o certificado de cada empresa) | api
        NFE_API_URL=os.getenv("NFE_API_URL", ""),
        NFE_API_TOKEN=os.getenv("NFE_API_TOKEN", ""),
        IA_MODELO=os.getenv("IA_MODELO", "claude-opus-5-5"),
        IA_LIMITE_EMPRESA=int(os.getenv("IA_LIMITE_EMPRESA") or 300),  # pedidos à IA por dia (custo)
        IA_LIMITE_USUARIO=int(os.getenv("IA_LIMITE_USUARIO") or 80),  # IA: correspondência de nomes e análise de cotações
        IA_LIGADA=bool(os.getenv("ANTHROPIC_API_KEY")) and os.getenv("IA_LIGADA", "1") == "1",
        IA_SINCRONO=False,  # testes: a leitura da lista e a pesquisa de preços rodam na hora (sem thread)
        # opcional: lojas perto pelo Google Places; sem ela, o mapa usa o OpenStreetMap (grátis, sem chave)
        GOOGLE_MAPS_API_KEY=os.getenv("GOOGLE_MAPS_API_KEY", ""),
        # opcional: e-mail automático do pedido de preço (sem ele, o botão abre o e-mail pronto no computador)
        SMTP_HOST=os.getenv("SMTP_HOST", ""), SMTP_PORTA=os.getenv("SMTP_PORTA", "587"),
        SMTP_USUARIO=os.getenv("SMTP_USUARIO", ""), SMTP_SENHA=os.getenv("SMTP_SENHA", ""),
        SMTP_REMETENTE=os.getenv("SMTP_REMETENTE", ""),
    )
    if config:
        app.config.update(config)
    if str(app.config["SQLALCHEMY_DATABASE_URI"]).startswith("postgresql+psycopg"):
        # sem "prepared statements" no servidor: funciona também pela conexão com pooling do Neon (PgBouncer)
        opcoes = dict(app.config.get("SQLALCHEMY_ENGINE_OPTIONS") or {})
        opcoes["connect_args"] = {**opcoes.get("connect_args", {}), "prepare_threshold": None}
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = opcoes
    if app.config["PRODUCAO"]:
        if str(app.config["SQLALCHEMY_DATABASE_URI"]).startswith("sqlite") and not app.config.get("PERMITIR_SQLITE"):
            raise RuntimeError("Em produção, defina DATABASE_URL com o PostgreSQL (Neon). Sem ela os dados ficariam num "
                               "arquivo temporário do servidor e seriam perdidos a cada reinício.")
        chave = app.config["SECRET_KEY"] or ""
        if chave == CHAVE_FRACA or len(chave) < 32:
            raise RuntimeError("Em produção, defina SECRET_KEY com pelo menos 32 caracteres aleatórios. Atenção: ela "
                               "também cifra o certificado e as chaves guardadas; se mudar, eles precisam ser "
                               "enviados de novo.")
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # https e IP real atrás do Render
    os.makedirs(app.instance_path, exist_ok=True)
    db.init_app(app)
    # flask --app wsgi db migrate -m "..." gera a migração de uma mudança nos modelos (veja o README)
    # render_as_batch: o SQLite não altera colunas no lugar; no PostgreSQL vira o ALTER TABLE normal
    Migrate(app, db, directory=PASTA_MIGRACOES, compare_type=True, render_as_batch=True)

    import erp.tenant  # noqa: F401  (liga o filtro por empresa)
    from erp import seguranca
    seguranca.ligar(app)

    from erp.views import (almox, app as app_pwa, apontamento, avisos as avisos_view, campo as modo_campo, cliente, secao, assistente, auth, banco, cadastros, compras, config as cfg, cotacoes, entradas, estoque,
                           financeiro, fiscal, fornecedor, importacao, orcamento, painel, projeto, relatorios, sst, vendas, nfse, rastreio, manutencao as manut, visita, agenda_equipe, tv, soldagem, pessoas as pessoas_view, qualidade_nc, implantacao, producao)
    for bp in (auth.bp, painel.bp, cadastros.bp, estoque.bp, compras.bp, vendas.bp, financeiro.bp, relatorios.bp,
               cfg.bp, fiscal.bp, almox.bp, cotacoes.bp, entradas.bp, banco.bp, importacao.bp, orcamento.bp, apontamento.bp,
               projeto.bp, fornecedor.bp, app_pwa.bp, modo_campo.bp,
               avisos_view.bp, cliente.bp, secao.bp, assistente.bp, sst.bp, nfse.bp, rastreio.bp, manut.bp, visita.bp, agenda_equipe.bp, tv.bp, soldagem.bp, pessoas_view.bp, qualidade_nc.bp, implantacao.bp, producao.bp):
        app.register_blueprint(bp)
    from erp.services import saude
    saude.ligar(app)
    from erp.services import auditoria
    auditoria.ligar()
    from erp.services import passos
    app.jinja_env.globals["ajuda"] = passos.ajuda
    from erp import rotinas
    app.register_blueprint(rotinas.bp)

    app.jinja_env.globals["cadastro_liberado"] = auth.cadastro_liberado

    @app.get("/ping")
    def ping():
        """Para o UptimeRobot manter o servidor acordado. Não toca no banco, exceto para disparar as rotinas
        (em segundo plano) quando a última passou de 1 hora."""
        import time

        from flask import current_app, request

        from erp.services import passos
        passos.ULTIMO_PING["em"] = time.time()
        rotinas.talvez_rodar(current_app._get_current_object(), request.host_url)
        return "ok", 200, {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"}

    @app.get("/saude")
    def saude():
        """Para o Render saber que o sistema está no ar (e que o banco responde)."""
        db.session.execute(db.text("SELECT 1"))
        return {"ok": True}

    app.add_template_filter(brl, "brl")
    app.add_template_filter(qtd, "qtd")
    app.add_template_filter(campo, "campo")
    from erp import menu
    app.jinja_env.globals["menu_secoes"] = menu.para_menu
    app.jinja_env.globals["menu_atual"] = menu.atual

    @app.template_filter("pct")
    def pct(v):
        return f"{float(v or 0):.1f}%".replace(".", ",")

    @app.template_filter("dt")
    def dt(v, formato="%d/%m/%Y"):
        if v is None:
            return ""
        if hasattr(v, "hour"):
            v = v - timedelta(hours=3)
            formato = formato if formato != "%d/%m/%Y" else "%d/%m/%Y %H:%M"
        return v.strftime(formato)

    @app.errorhandler(413)
    def _grande(e):
        from flask import flash, redirect, request
        flash("Envio grande demais (mais de 60 MB de uma vez). Mande menos fotos por vez.", "erro")
        return redirect(request.referrer or "/")

    @app.errorhandler(500)
    def _erro_servidor(e):
        # o erro já foi guardado em Saúde do sistema (e avisado no celular de quem cuida das configurações)
        return render_template("erro.html", erro=e, interno=True), 500

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    def _erro(e):
        return render_template("erro.html", erro=e), e.code

    @app.cli.command("init-db")
    def init_db():
        """Aplica as migrações pendentes (roda a cada publicação). Banco antigo, sem migrações: é atualizado e marcado."""
        from erp.migracao import preparar_banco
        click.echo(preparar_banco())

    @app.cli.command("testar-copia")
    @click.argument("arquivo", type=click.Path(exists=True, dir_okay=False))
    @click.option("--empresa", type=int, help="Empresa da cópia (para registrar o resultado no sistema)")
    @click.option("--enviar", is_flag=True, help="Registra o resultado no sistema (ERP_URL e ROTINAS_TOKEN)")
    def testar_copia(arquivo, empresa, enviar):
        """Restaura a cópia num banco separado e confere se está completa (o GitHub roda todo mês)."""
        import json
        import sys
        import urllib.request

        from erp.services import backup
        with open(arquivo, "rb") as f:
            r = backup.testar(f)
        click.echo(f"{arquivo}: {'OK' if r['ok'] else 'COM PROBLEMA'} · {r['tabelas']} tabela(s), "
                   f"{r['registros']} registro(s)")
        for p in r["problemas"]:
            click.echo(f"  ERRO {p}")
        if enviar and empresa:
            url = (os.getenv("ERP_URL") or "").rstrip("/") + f"/rotinas/teste-copia/{empresa}"
            pedido = urllib.request.Request(url, data=json.dumps(r).encode(), method="POST", headers={
                "Content-Type": "application/json", "X-Rotinas-Token": os.getenv("ROTINAS_TOKEN", ""),
                "User-Agent": "erp-proprio"})
            with urllib.request.urlopen(pedido, timeout=120) as resp:
                click.echo(f"  resultado registrado no sistema ({resp.status})")
        if not r["ok"]:
            sys.exit(1)

    @app.cli.command("desligar-duas-etapas")
    @click.argument("email")
    def desligar_duas_etapas(email):
        """Desliga a verificação em duas etapas de um usuário (perdeu o celular e é o único dono)."""
        from erp.models import Usuario
        from erp.services import duas_etapas
        from erp.tenant import usar_empresa
        u = db.session.execute(db.select(Usuario).filter_by(email=email.strip().lower()),
                               execution_options={"todas_empresas": True}).scalar_one_or_none()
        if u is None:
            click.echo("Usuário não encontrado.")
            sys.exit(1)
        with usar_empresa(u.empresa_id):
            duas_etapas.desligar(u)
            u.sessao_versao = (u.sessao_versao or 0) + 1
            db.session.commit()
        click.echo(f"Verificação em duas etapas desligada para {u.email}.")

    @app.cli.command("criar-empresa")
    @click.option("--nome", prompt="Nome da empresa")
    @click.option("--email", prompt="E-mail do dono")
    @click.password_option(prompt="Senha do dono")
    def criar_empresa(nome, email, password):
        """Cria uma empresa e o usuário dono."""
        from erp.migracao import preparar_banco
        from erp.views.auth import nova_empresa
        preparar_banco()
        _, erro = nova_empresa(nome, "Dono", email, password)
        click.echo(erro or f"Empresa criada. Entre com {email}.")

    @app.cli.command("transmitir-nfce")
    def transmitir_nfce():
        """Transmite as NFC-e em contingência de todas as empresas (agende a cada 15 minutos)."""
        from erp.models import Empresa, NotaFiscal
        from erp.services import fiscal
        from erp.tenant import usar_empresa
        ids = [eid for (eid,) in db.session.execute(
            db.select(NotaFiscal.empresa_id).where(db.or_(NotaFiscal.status == "contingencia",
                                                          NotaFiscal.substituida_por_id.isnot(None))).distinct(),
            execution_options={"todas_empresas": True})]
        for eid in ids:
            with usar_empresa(eid):
                emp = db.session.get(Empresa, eid)
                _, msg = fiscal.transmitir_pendentes()
                click.echo(f"{emp.nome}: {msg}")
        if not ids:
            click.echo("Nenhuma NFC-e pendente.")

    @app.cli.command("agenda")
    def agenda_cmd():
        """Sincroniza as contas a pagar/receber com a Agenda do Google (agende a cada hora)."""
        from erp import rotinas
        click.echo("\n".join(rotinas.agenda()))

    @app.cli.command("banco")
    def banco_cmd():
        """Busca o extrato das contas conectadas pela Pluggy e concilia (agende a cada hora)."""
        from erp import rotinas
        click.echo("\n".join(rotinas.banco()))

    @app.cli.command("rotinas")
    def rotinas_cmd():
        """Extrato dos bancos conectados e depois a Agenda do Google (uma tarefa agendada só, a cada hora)."""
        from erp import rotinas
        click.echo("\n".join(rotinas.banco() + rotinas.agenda() + rotinas.cobrancas() + rotinas.regua() + rotinas.notificacoes()))

    @app.cli.command("demo")
    def demo():
        """Cria a empresa de demonstração (demo@erp.local / demo12345) com produtos, compras e vendas."""
        from erp.demo import carregar
        from erp.migracao import preparar_banco
        preparar_banco()
        click.echo(carregar())

    return app
