"""Pessoas e administração: colaboradores (férias, ASO, documentos), Meu espaço, documentos da empresa, ferramentas
(cautela), pacote do contador e o relatório diário de obra (RDO)."""
from datetime import timedelta
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import (AlocacaoEquipe, CautelaFerramenta, Colaborador, DocumentoColaborador, DocumentoEmpresa, Empresa,
                        ExameOcupacional, Ferias, Ferramenta, OrdemServico, OSCusto, RelatorioObra, Usuario, db)
from erp.seguranca import login_obrigatorio
from erp.services import contador, documentos, pessoas, rdo
from erp.util import data, hoje
from erp.views import achar, autor

bp = Blueprint("pessoas", __name__)


def _arq(nome):
    a = request.files.get(nome)
    return (a.filename, a.read()) if a and a.filename else None


def _baixar(obj, nome_attr="arquivo_nome", mime_attr="arquivo_mime"):
    if not getattr(obj, nome_attr):
        abort(404)
    r = Response(obj.arquivo, mimetype=getattr(obj, mime_attr) or "application/octet-stream")
    r.headers["Content-Disposition"] = f"inline; filename*=UTF-8''{quote(getattr(obj, nome_attr))}"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Cache-Control"] = "private, no-store"
    return r


def _rh():
    if not g.usuario.pode("rh"):
        abort(403)


# ---------- colaboradores (RH) ----------
@bp.route("/pessoas", methods=["GET", "POST"])
@login_obrigatorio("rh")
def inicio():
    if request.method == "POST":
        f = request.form
        try:
            if f.get("acao") == "holerites":
                arq = _arq("pdf")
                r = pessoas.separar_holerites(arq[1] if arq else b"", f.get("competencia"), f.get("tipo") or "holerite",
                                              autor())
                db.session.commit()
                flash(f"{len(r['enviados'])} colaborador(es) receberam o documento"
                      + (f"; páginas sem dono (nome não encontrado): {', '.join(map(str, r['sem_dono']))}"
                         if r["sem_dono"] else "") + ".", "ok" if not r["sem_dono"] else "erro")
            elif f.get("acao") == "novo":
                nome = " ".join((f.get("nome") or "").split())[:120]
                if not nome:
                    raise pessoas.ErroPessoas("Informe o nome.")
                if Colaborador.query.filter(db.func.lower(Colaborador.nome) == nome.lower()).first():
                    raise pessoas.ErroPessoas("Já existe um colaborador com esse nome.")
                c = Colaborador(nome=nome, setor=" ".join((f.get("setor") or "").split())[:60],
                                admitido_em=data(f.get("admitido_em")))
                db.session.add(c)
                db.session.commit()
                return redirect(url_for("pessoas.colaborador", cid=c.id))
        except (pessoas.ErroPessoas, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, pessoas.ErroPessoas) else "Data inválida.", "erro")
        return redirect(url_for("pessoas.inicio"))
    return render_template("pessoas/inicio.html", p=pessoas.painel(), tipos_doc=pessoas.TIPOS_DOC,
                           desligados=Colaborador.query.filter_by(ativo=False).order_by(Colaborador.nome).all(),
                           mes=f"{contador.mes_anterior()[0]}-{contador.mes_anterior()[1]:02d}")


def _usos_colaborador(c):
    """Onde a pessoa aparece: as ligações do banco e as horas apontadas (gravadas pelo nome)."""
    from erp.views.cadastros import usos
    lista = usos(c)
    horas = OSCusto.query.filter(OSCusto.grupo == "mao_de_obra", db.func.lower(OSCusto.colaborador) == c.nome.lower()).count()
    if horas:
        lista.append(("apontamento(s) de horas", horas))
    return lista


@bp.route("/pessoas/<int:cid>", methods=["GET", "POST"])
@login_obrigatorio("rh")
def colaborador(cid):
    c = achar(Colaborador, cid)
    if request.method == "POST":
        f, acao, ancora = request.form, request.form.get("acao"), ""
        try:
            if acao == "dados":
                c.admitido_em = data(f.get("admitido_em"))
                c.setor = " ".join((f.get("setor") or "").split())[:60]
                uid = f.get("usuario", type=int)
                if uid:
                    u = achar(Usuario, uid)
                    outro = Colaborador.query.filter(Colaborador.usuario_id == u.id, Colaborador.id != c.id).first()
                    if outro:
                        raise pessoas.ErroPessoas(f"Esse usuário já está ligado a {outro.nome}.")
                c.usuario_id = uid or None
                flash("Dados salvos.", "ok")
            elif acao == "desligar":
                c.ativo = False
                avisos = []
                ferr = documentos.em_uso(c.id)
                if ferr:
                    avisos.append(f"ainda está com {len(ferr)} ferramenta(s) emprestada(s): registre a devolução")
                if c.usuario_id:
                    u = db.session.get(Usuario, c.usuario_id)
                    if u and u.ativo:
                        avisos.append(f"o login {u.email} continua ativo: desative em Configurações → Usuários")
                flash(f"{c.nome} desligado: sai da agenda, do apontamento, das saídas e da capacidade; o histórico fica."
                      + (" Atenção: " + "; ".join(avisos) + "." if avisos else ""), "aviso" if avisos else "ok")
            elif acao == "reativar":
                c.ativo = True
                flash(f"{c.nome} reativado.", "ok")
            elif acao == "excluir":
                u = _usos_colaborador(c)
                if u:
                    raise pessoas.ErroPessoas(f"Não dá para excluir: {c.nome} tem " + ", ".join(f"{n} {r}" for r, n in u)
                                              + ". Desligue em vez de excluir (o histórico fica).")
                nome = c.nome
                db.session.delete(c)
                db.session.commit()
                flash(f"{nome} excluído.", "ok")
                return redirect(url_for("pessoas.inicio"))
            elif acao == "ferias":
                _f, avisos = pessoas.registrar_ferias(c, data(f.get("periodo")), data(f.get("inicio")), f.get("dias"),
                                                      f.get("abono"), f.get("obs"), autor())
                flash("Férias registradas e marcadas na agenda." + (" " + " ".join(avisos) if avisos else ""),
                      "ok" if not avisos else "aviso")
                ancora = "#ferias"
            elif acao == "cancelar_ferias":
                fe = achar(Ferias, f.get("ferias", type=int) or 0)
                if fe.colaborador_id != c.id:
                    abort(404)
                pessoas.cancelar_ferias(fe)
                ancora = "#ferias"
            elif acao == "aso":
                pessoas.registrar_aso(c, f, data(f.get("data")), _arq("arquivo"))
                flash("Exame registrado.", "ok")
                ancora = "#aso"
            elif acao == "documento":
                pessoas.enviar_documento(c, f.get("tipo"), f.get("competencia"), f.get("descricao"), _arq("arquivo"),
                                         autor())
                flash("Documento enviado" + (": aparece no Meu espaço dele." if c.usuario_id else
                                             " (ligue um usuário para ele ver no celular)."), "ok")
                ancora = "#documentos"
            elif acao == "apagar_documento":
                x = achar(DocumentoColaborador, f.get("documento", type=int) or 0)
                if x.colaborador_id != c.id:
                    abort(404)
                db.session.delete(x)
                ancora = "#documentos"
            db.session.commit()
        except (pessoas.ErroPessoas, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, pessoas.ErroPessoas) else "Data ou número inválido.", "erro")
        return redirect(url_for("pessoas.colaborador", cid=c.id) + ancora)
    ps = pessoas.periodos(c)
    return render_template("pessoas/colaborador.html", c=c, usos=_usos_colaborador(c), periodos=ps, aso=pessoas.situacao_aso(c),
                           exames=ExameOcupacional.query.filter_by(colaborador_id=c.id)
                           .order_by(ExameOcupacional.data.desc()).all(),
                           docs=DocumentoColaborador.query.filter_by(colaborador_id=c.id)
                           .order_by(DocumentoColaborador.id.desc()).limit(60).all(),
                           ferramentas=documentos.em_uso(c.id), tipos_aso=pessoas.TIPOS_ASO, tipos_doc=pessoas.TIPOS_DOC,
                           usuarios=Usuario.query.filter_by(ativo=True).order_by(Usuario.nome).all(), hoje=hoje(),
                           abertos=[p for p in ps if p["saldo"] and p["situacao"] != "quitado"])


@bp.get("/pessoas/aso/<int:xid>/arquivo")
@login_obrigatorio("rh")
def aso_arquivo(xid):
    return _baixar(achar(ExameOcupacional, xid))


@bp.get("/pessoas/documento/<int:did>")
@login_obrigatorio()
def documento(did):
    """O RH vê qualquer um; o colaborador, só os dele."""
    x = achar(DocumentoColaborador, did)
    if not g.usuario.pode("rh"):
        if x.colaborador.usuario_id != g.usuario.id:
            abort(404)
        if not x.visto_em:
            from erp.models import agora_utc
            x.visto_em = agora_utc()
            db.session.commit()
    return _baixar(x)


# ---------- Meu espaço ----------
@bp.get("/eu")
@login_obrigatorio()
def meu_espaco():
    c = pessoas.colaborador_do_usuario(g.usuario)
    if c is None:
        return render_template("pessoas/eu.html", c=None)
    from erp.services import despesas as desp
    from erp.services import sst
    d = hoje()
    agenda = (AlocacaoEquipe.query.filter(AlocacaoEquipe.colaborador_id == c.id, AlocacaoEquipe.data >= d,
                                          AlocacaoEquipe.data <= d + timedelta(days=7))
              .order_by(AlocacaoEquipe.data).all())
    return render_template("pessoas/eu.html", c=c, periodos=pessoas.periodos(c), aso=pessoas.situacao_aso(c),
                           docs=DocumentoColaborador.query.filter_by(colaborador_id=c.id)
                           .order_by(DocumentoColaborador.id.desc()).limit(36).all(),
                           tipos_doc=pessoas.TIPOS_DOC, sst=sst.situacao_colaborador(c, d),
                           ferramentas=documentos.em_uso(c.id), agenda=agenda,
                           proximas=Ferias.query.filter(Ferias.colaborador_id == c.id, Ferias.inicio >= d)
                           .order_by(Ferias.inicio).all(),
                           despesas=desp.do_colaborador(c), categorias=desp.CATEGORIAS, hoje=d,
                           abertas=OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.numero.desc())
                           .limit(100).all())


# ---------- documentos da empresa ----------
def _pode_docs():
    if not (g.usuario.pode("rh") or g.usuario.pode("config") or g.usuario.pode("financeiro")):
        abort(403)


@bp.route("/documentos-empresa", methods=["GET", "POST"])
@login_obrigatorio()
def documentos_empresa():
    _pode_docs()
    if request.method == "POST":
        f = request.form
        try:
            if f.get("acao") == "arquivar":
                x = achar(DocumentoEmpresa, f.get("documento", type=int) or 0)
                x.ativo = False
            else:
                x = documentos.salvar(f, data(f.get("emitido_em")), data(f.get("vence_em")), _arq("arquivo"), autor())
                flash(f"{x.nome} salvo" + (f", vence em {x.vence_em:%d/%m/%Y}." if x.vence_em else "."), "ok")
            db.session.commit()
        except (documentos.ErroDocumento, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, documentos.ErroDocumento) else "Data inválida.", "erro")
        return redirect(url_for("pessoas.documentos_empresa"))
    historico = (DocumentoEmpresa.query.filter_by(ativo=False).order_by(DocumentoEmpresa.id.desc()).limit(40).all())
    return render_template("pessoas/documentos.html", p=documentos.painel(), tipos=documentos.TIPOS,
                           validades=documentos.VALIDADE_DIAS, historico=historico)


@bp.get("/documentos-empresa/<int:did>/arquivo")
@login_obrigatorio()
def documento_empresa_arquivo(did):
    _pode_docs()
    return _baixar(achar(DocumentoEmpresa, did))


# ---------- ferramentas ----------
def _pode_ferramentas():
    if not (g.usuario.pode("almoxarifado") or g.usuario.pode("os")):
        abort(403)


@bp.route("/ferramentas", methods=["GET", "POST"])
@login_obrigatorio()
def ferramentas():
    _pode_ferramentas()
    if request.method == "POST":
        f, acao = request.form, request.form.get("acao")
        try:
            if acao == "cadastrar":
                x = documentos.cadastrar_ferramenta(f)
                flash(f"{x.nome} cadastrada.", "ok")
            elif acao == "entregar":
                x = achar(Ferramenta, f.get("ferramenta", type=int) or 0)
                c = achar(Colaborador, f.get("colaborador", type=int) or 0)
                documentos.entregar(x, c, f.get("assinatura"), data(f.get("previsao")), f.get("os", type=int),
                                    f.get("obs"), autor())
                flash(f"{x.nome} entregue a {c.nome}.", "ok")
            elif acao == "devolver":
                ca = achar(CautelaFerramenta, f.get("cautela", type=int) or 0)
                documentos.devolver(ca, f.get("estado"), f.get("obs"), autor())
                flash(f"{ca.ferramenta.nome} devolvida.", "ok")
            elif acao == "situacao":
                x = achar(Ferramenta, f.get("ferramenta", type=int) or 0)
                if x.situacao == "emprestada" or f.get("situacao") not in ("disponivel", "manutencao", "baixada"):
                    raise documentos.ErroDocumento("Ferramenta com técnico: registre a devolução primeiro.")
                x.situacao = f.get("situacao")
            db.session.commit()
        except (documentos.ErroDocumento, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, documentos.ErroDocumento) else "Data inválida.", "erro")
        return redirect(url_for("pessoas.ferramentas"))
    d = hoje()
    return render_template("pessoas/ferramentas.html", em_uso=documentos.em_uso(), hoje=d,
                           todas=Ferramenta.query.order_by(Ferramenta.nome).all(), situacoes=documentos.SITUACOES,
                           estados=documentos.ESTADOS,
                           colaboradores=Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all(),
                           abertas=OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.numero.desc())
                           .limit(200).all())


@bp.get("/ferramentas/termo/<int:cid>.pdf")
@login_obrigatorio()
def termo(cid):
    _pode_ferramentas()
    c = achar(Colaborador, cid)
    return Response(documentos.termo_pdf(c, db.session.get(Empresa, g.usuario.empresa_id)), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="cautela_{c.id}.pdf"'})


# ---------- contador ----------
@bp.route("/contador", methods=["GET", "POST"])
@login_obrigatorio("financeiro")
def contador_pacote():
    e = db.session.get(Empresa, g.usuario.empresa_id)
    if request.method == "POST":
        f = request.form
        try:
            if f.get("acao") == "config":
                email = (f.get("email") or "").strip()[:160]
                if email and ("@" not in email or " " in email):
                    raise contador.ErroContador("E-mail do contador inválido.")
                e.contador_email, e.contador_enviar = email, bool(f.get("enviar")) and bool(email)
                db.session.commit()
                flash("Salvo.", "ok")
            elif f.get("acao") == "enviar":
                ano, mes = _mes(f.get("mes"))
                contador.enviar(e.id, ano, mes)
                flash(f"Pacote de {mes:02d}/{ano} enviado para {e.contador_email}.", "ok")
        except contador.ErroContador as ex:
            flash(str(ex), "erro")
        except Exception as ex:  # SMTP fora do ar etc.
            flash(f"Não consegui enviar: {type(ex).__name__}.", "erro")
        return redirect(url_for("pessoas.contador_pacote"))
    if request.args.get("baixar"):
        try:
            ano, mes = _mes(request.args.get("mes"))
        except contador.ErroContador as ex:
            flash(str(ex), "erro")
            return redirect(url_for("pessoas.contador_pacote"))
        conteudo, nome, _ = contador.gerar(e.id, ano, mes)
        return Response(conteudo, mimetype="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{nome}"'})
    from erp.services import correio
    ano, mes = contador.mes_anterior()
    return render_template("pessoas/contador.html", e=e, mes=f"{ano}-{mes:02d}", email_ligado=correio.ligado())


def _mes(texto):
    try:
        ano, mes = (texto or "").split("-")
        ano, mes = int(ano), int(mes)
        if not (2000 <= ano <= 2100 and 1 <= mes <= 12):
            raise ValueError
        return ano, mes
    except ValueError:
        raise contador.ErroContador("Escolha o mês.")


# ---------- RDO ----------
def _rdo_edita():
    return g.usuario.pode("os") or g.usuario.pode("almoxarifado")


@bp.route("/os/<int:oid>/rdo", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def rdo_os(oid):
    o = achar(OrdemServico, oid)
    d = hoje()
    try:
        dia = data(request.values.get("dia")) or d
    except ValueError:
        dia = d
    if request.method == "POST":
        if not _rdo_edita():
            abort(403)
        f = request.form
        try:
            if f.get("acao") == "assinar":
                r = achar(RelatorioObra, f.get("rdo", type=int) or 0)
                if r.os_id != o.id:
                    abort(404)
                rdo.assinar(r, f.get("nome"), f.get("assinatura"))
                flash(f"RDO de {r.data:%d/%m/%Y} assinado por {r.cliente_nome}.", "ok")
            else:
                fotos = [(a.filename, a.read()) for a in request.files.getlist("fotos") if a and a.filename]
                r = rdo.salvar(o, dia, f, fotos, autor())
                flash(f"RDO de {r.data:%d/%m/%Y} salvo. Peça ao cliente para assinar.", "ok")
            db.session.commit()
        except rdo.ErroRdo as ex:
            db.session.rollback()
            flash(str(ex), "erro")
        return redirect(url_for("pessoas.rdo_os", oid=o.id, dia=dia.isoformat()))
    atual = rdo.do_dia(o, dia)
    return render_template("pessoas/rdo.html", o=o, dia=dia, hoje=d, atual=atual, climas=rdo.CLIMAS,
                           fotos=rdo.fotos(atual) if atual else [], lista=rdo.da_os(o), edita=_rdo_edita(),
                           equipe_agenda=rdo.equipe_da_agenda(o, dia))


@bp.get("/os/<int:oid>/rdo/<int:rid>/assinatura.png")
@login_obrigatorio("os_ver")
def rdo_assinatura(oid, rid):
    r = achar(RelatorioObra, rid)
    if r.os_id != oid or not r.assinatura:
        abort(404)
    return Response(r.assinatura, mimetype="image/png", headers={"Cache-Control": "private, no-store"})


# ---------- despesas de campo ----------
@bp.route("/despesas", methods=["GET", "POST"])
@login_obrigatorio("financeiro")
def despesas_lista():
    from erp.models import Despesa
    from erp.services import despesas as svc
    if request.method == "POST":
        f, acao = request.form, request.form.get("acao")
        try:
            if acao == "lancar":
                c = achar(Colaborador, f.get("colaborador", type=int) or 0)
                x = svc.lancar(c, f, _arq("recibo"), autor())
                flash(f"Despesa de {c.nome} lançada: R$ {x.valor}.", "ok")
            else:
                x = achar(Despesa, f.get("despesa", type=int) or 0)
                if acao == "aprovar":
                    svc.editar(x, f)
                    svc.aprovar(x, autor(), data(f.get("vencimento")))
                    flash(f"Aprovada: R$ {x.valor} no contas a pagar" + (f" e no custo da OS {x.os.numero}." if x.os
                                                                         else "."), "ok")
                elif acao == "recusar":
                    svc.recusar(x, f.get("motivo"), autor())
                    flash("Recusada; o técnico recebe o motivo.", "ok")
                elif acao == "desfazer":
                    svc.desfazer(x)
                    flash("Voltou para pendente.", "ok")
            db.session.commit()
        except (svc.ErroDespesa, ValueError) as ex:
            db.session.rollback()
            flash(str(ex) if isinstance(ex, svc.ErroDespesa) else "Data ou valor inválido.", "erro")
        return redirect(url_for("pessoas.despesas_lista"))
    return render_template("pessoas/despesas.html", pendentes=svc.pendentes(), categorias=svc.CATEGORIAS,
                           decididas=Despesa.query.filter(Despesa.status != "pendente")
                           .options(db.selectinload(Despesa.colaborador), db.selectinload(Despesa.os))
                           .order_by(Despesa.decidido_em.desc()).limit(60).all(),
                           resumo=svc.resumo_mes(), hoje=hoje(),
                           colaboradores=Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all(),
                           abertas=OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.numero.desc())
                           .limit(200).all())


@bp.post("/despesas/minha")
@login_obrigatorio()
def despesa_minha():
    from erp.services import despesas as svc
    c = pessoas.colaborador_do_usuario(g.usuario)
    if c is None:
        abort(403)
    try:
        x = svc.lancar(c, request.form, _arq("recibo"), autor())
        db.session.commit()
        flash(f"Despesa enviada para aprovação: R$ {x.valor}"
              + (f" ({svc.CATEGORIAS[x.categoria].lower()}, {x.estabelecimento})" if x.estabelecimento else "") + ".", "ok")
    except svc.ErroDespesa as ex:
        db.session.rollback()
        flash(str(ex), "erro")
    return redirect(url_for("pessoas.meu_espaco") + "#despesas")


@bp.get("/despesas/<int:did>/recibo")
@login_obrigatorio()
def despesa_recibo(did):
    from erp.models import Despesa
    x = achar(Despesa, did)
    if not g.usuario.pode("financeiro") and x.colaborador.usuario_id != g.usuario.id:
        abort(404)
    return _baixar(x)
