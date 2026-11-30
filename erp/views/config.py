"""Dados da empresa e usuários."""
from decimal import Decimal

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from erp.models import ACESSOS, AREA_MODULO, AREAS, MODULOS, PAPEIS, Empresa, Usuario, db
from erp.seguranca import login_obrigatorio
from erp.util import CENTAVO, numero, so_digitos
from erp.views import achar

bp = Blueprint("cfg", __name__, url_prefix="/config")


@bp.route("/", methods=["GET", "POST"])
@login_obrigatorio("config")
def empresa():
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        f = request.form
        try:
            markup = numero(f.get("markup_padrao"), CENTAVO, Decimal(60))
            imposto = numero(f.get("imposto_venda"), CENTAVO, Decimal(0))
        except ValueError:
            flash("Confira markup e imposto (%).", "erro")
            return redirect(request.url)
        e.nome = (f.get("nome") or e.nome).strip()[:160]
        e.documento = so_digitos(f.get("documento"))
        e.uf = (f.get("uf") or "").upper()[:2]
        e.telefone = (f.get("telefone") or "").strip()[:30]
        e.endereco = (f.get("endereco") or "").strip()[:300]
        e.markup_padrao, e.imposto_venda = markup, imposto
        if f.get("modulos_no_form"):
            for m in MODULOS:
                e.ligar(m, bool(f.get(f"modulo_{m}")))
        db.session.commit()
        flash("Dados da empresa salvos.", "ok")
        return redirect(request.url)
    return render_template("cfg/empresa.html", e=e, modulos=MODULOS)


@bp.route("/usuarios", methods=["GET", "POST"])
@login_obrigatorio("config")
def usuarios():
    if request.method == "POST":
        f = request.form
        papel = f.get("papel") if f.get("papel") in PAPEIS else "vendedor"
        if f.get("id"):
            u = achar(Usuario, int(f["id"]))
            if u.id == g.usuario.id and (papel != "dono" or not f.get("ativo")):
                flash("Você não pode tirar o seu próprio acesso de dono.", "erro")
                return redirect(request.url)
            u.papel, u.ativo = papel, bool(f.get("ativo"))
            if f.get("personalizar") and papel != "dono":
                u.acessos = ",".join(a for a in AREAS if a in f.getlist("area"))
                if not u.acessos:
                    flash("Marque pelo menos uma permissão (ou desative o usuário).", "erro")
                    db.session.rollback()
                    return redirect(request.url)
            elif "personalizar_no_form" in f:
                u.acessos = ""
            if f.get("senha"):
                if len(f["senha"]) < 8:
                    flash("A senha precisa de pelo menos 8 caracteres.", "erro")
                    return redirect(request.url)
                u.definir_senha(f["senha"])
            db.session.commit()
            flash("Usuário atualizado.", "ok")
            return redirect(request.url)
        email = (f.get("email") or "").strip().lower()
        nome = (f.get("nome") or "").strip()[:120]
        existe = db.session.execute(db.select(Usuario).filter_by(email=email),
                                    execution_options={"todas_empresas": True}).first()
        if not nome or "@" not in email:
            flash("Informe nome e e-mail.", "erro")
        elif existe:
            flash("Esse e-mail já é usado.", "erro")
        elif len(f.get("senha") or "") < 8:
            flash("A senha precisa de pelo menos 8 caracteres.", "erro")
        else:
            u = Usuario(nome=nome, email=email, papel=papel)
            u.definir_senha(f["senha"])
            db.session.add(u)
            db.session.commit()
            flash(f"Usuário {nome} criado. Passe o e-mail e a senha para ele entrar.", "ok")
        return redirect(request.url)
    e = g.usuario.empresa
    areas = {a: n for a, n in AREAS.items()
             if not AREA_MODULO.get(a[:-4] if a.endswith("_ver") else a) or e.tem(AREA_MODULO[a.replace("_ver", "")])}
    return render_template("cfg/usuarios.html", usuarios=Usuario.query.order_by(Usuario.nome).all(), papeis=PAPEIS,
                           areas=areas, padroes={p: ACESSOS[p] for p in ACESSOS})


@bp.route("/minha-senha", methods=["GET", "POST"])
@login_obrigatorio()
def minha_senha():
    if request.method == "POST":
        f = request.form
        if not g.usuario.confere(f.get("atual") or ""):
            flash("Senha atual incorreta.", "erro")
        elif len(f.get("nova") or "") < 8:
            flash("A nova senha precisa de pelo menos 8 caracteres.", "erro")
        else:
            g.usuario.definir_senha(f["nova"])
            db.session.commit()
            flash("Senha trocada.", "ok")
            return redirect(url_for("painel.inicio"))
    return render_template("cfg/senha.html")


@bp.route("/agenda", methods=["GET", "POST"])
@login_obrigatorio("config")
def agenda():
    from erp.services import agenda as svc
    c = svc.config()
    if request.method == "POST":
        f = request.form
        acao = f.get("acao")
        try:
            if acao == "credencial":
                arq = request.files.get("arquivo")
                if not arq or not arq.filename:
                    raise svc.ErroAgenda("Escolha o arquivo JSON da conta de serviço.")
                svc.salvar_credencial(c, arq.read())
                flash(f"Chave salva. Agora compartilhe a agenda com {c.conta_servico}.", "ok")
            elif acao == "salvar":
                c.calendario_id = (f.get("calendario_id") or "").strip()[:200]
                dias = f.get("dias_antes", type=int) or 3
                c.dias_antes = max(1, min(dias, 28))
                c.pagar, c.receber = bool(f.get("pagar")), bool(f.get("receber"))
                if f.get("ligada"):
                    svc.conectar(c).testar()
                    c.ligada = True
                    r = svc.sincronizar(c)
                    flash(f"Agenda ligada: {r['criados']} evento(s) criado(s), {r['atualizados']} atualizado(s), "
                          f"{r['apagados']} apagado(s).", "ok")
                else:
                    c.ligada = False
                    flash("Configuração salva (agenda desligada).", "ok")
            elif acao == "sincronizar":
                r = svc.sincronizar(c)
                flash(f"Sincronizado: {r['criados']} criado(s), {r['atualizados']} atualizado(s), "
                      f"{r['apagados']} apagado(s).", "ok")
            elif acao == "desligar":
                n = svc.desligar(c)
                flash(f"Agenda desligada e {n} evento(s) apagado(s) dela.", "ok")
        except svc.ErroAgenda as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(request.url)
        db.session.commit()
        return redirect(request.url)
    proximos, total = svc.resumo_proximos(c)
    return render_template("cfg/agenda.html", c=c, proximos=proximos, total=total, avisos=svc.avisos(c.dias_antes))


@bp.route("/cobranca", methods=["GET", "POST"])
@login_obrigatorio("config")
def cobranca():
    from erp.services import asaas, pix
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        f = request.form
        try:
            if f.get("acao") == "testar":
                flash(f"Asaas conectado: {asaas.testar(e)}.", "ok")
            else:
                chave = (f.get("pix_chave") or "").strip()
                e.pix_chave = pix.normalizar_chave(chave) if chave else ""
                e.pix_nome = " ".join((f.get("pix_nome") or "").split())[:25]
                e.pix_cidade = " ".join((f.get("pix_cidade") or "").split())[:15]
                if e.pix_chave:
                    pix.payload(e.pix_chave, e.pix_nome, e.pix_cidade, 1)  # confere se gera um PIX válido
                if f.get("asaas_remover"):
                    e.asaas_chave = ""
                else:
                    asaas.salvar_chave(e, f.get("asaas_chave"), f.get("asaas_ambiente"))
                flash("Cobrança salva.", "ok")
            db.session.commit()
        except (pix.ErroPix, asaas.ErroAsaas) as ex:
            db.session.rollback()
            flash(str(ex), "erro")
        return redirect(url_for("cfg.cobranca"))
    return render_template("cfg/cobranca.html", e=e, asaas_ligado=asaas.ligado(e))


@bp.get("/backup")
@login_obrigatorio("config")
def backup():
    from erp.services import backup as svc_backup
    if request.args.get("baixar"):
        arquivo, nome, _ = svc_backup.gerar(g.usuario.empresa_id, arquivos=request.args.get("arquivos") == "1")
        from flask import send_file
        return send_file(arquivo, mimetype="application/zip", as_attachment=True, download_name=nome)
    e = db.session.get(Empresa, g.usuario.empresa_id)
    return render_template("cfg/backup.html", e=e)


@bp.route("/saude", methods=["GET", "POST"])
@login_obrigatorio("config")
def saude():
    from erp.models import ErroSistema
    from erp.services import saude as svc_saude
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "checar":
            r = svc_saude.checar()
            flash(f"Checagem: {r['total']} tela(s) abertas, " + ("nenhuma com erro." if r["ok"] else
                  f"{len(r['falhas'])} com erro."), "ok" if r["ok"] else "erro")
        elif acao in ("resolver", "resolver_todos"):
            q = ErroSistema.query.filter(db.or_(ErroSistema.empresa_id == g.usuario.empresa_id,
                                                ErroSistema.empresa_id.is_(None)), ErroSistema.resolvido.is_(False))
            if acao == "resolver":
                q = q.filter(ErroSistema.id == (request.form.get("erro", type=int) or 0))
            for e in q.all():
                e.resolvido = True
            db.session.commit()
            flash("Marcado como resolvido.", "ok")
        return redirect(url_for("cfg.saude"))
    return render_template("cfg/saude.html", s=svc_saude.resumo(g.usuario.empresa_id))
