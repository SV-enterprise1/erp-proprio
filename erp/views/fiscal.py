"""Telas da NF-e: configuração, regras fiscais, emissão a partir da venda, notas e eventos."""
from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, url_for

from erp.models import NotaEvento, NotaFiscal, PerfilFiscal, Venda, db
from erp.seguranca import login_obrigatorio
from erp.services import fiscal as svc
from erp.util import data, hoje, so_digitos
from erp.views import achar, autor

bp = Blueprint("fiscal", __name__)


@bp.route("/fiscal/config", methods=["GET", "POST"])
@login_obrigatorio("certificado")
def config():
    c = svc.config()
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "certificado":
            arquivo = request.files.get("arquivo")
            erro = svc.salvar_certificado(c, arquivo.read() if arquivo else b"", request.form.get("senha") or "")
            if erro:
                db.session.rollback()
            else:
                db.session.commit()
            flash(erro or "Certificado guardado.", "erro" if erro else "ok")
        elif acao == "contingencia_ligar":
            erro = svc.ligar_contingencia(c, request.form.get("motivo"))
            db.session.commit()
            flash(erro or "Contingência ligada: as NFC-e saem offline até você desligar.", "erro" if erro else "ok")
        elif acao == "contingencia_desligar":
            svc.desligar_contingencia(c)
            db.session.commit()
            _, msg = svc.transmitir_pendentes(autor=autor())
            flash(f"Contingência desligada. {msg}", "ok")
        elif acao in ("status", "status_nfce"):
            db.session.commit()
            ok, msg = svc.status_sefaz(65 if acao == "status_nfce" else 55)
            flash(msg, "ok" if ok else "erro")
        else:
            erro = svc.ler_config(c, request.form)
            if erro:
                db.session.rollback()
                flash(erro, "erro")
                return render_template("fiscal/config.html", c=c, f=request.form, svc=svc, falta=svc.faltando(c),
                                       falta_nfce=svc.faltando_nfce(c))
            db.session.commit()
            flash("Configuração fiscal salva.", "ok")
        return redirect(url_for("fiscal.config"))
    db.session.commit()  # a configuração vazia criada na primeira visita
    return render_template("fiscal/config.html", c=c, f=None, svc=svc, falta=svc.faltando(c),
                           falta_nfce=svc.faltando_nfce(c))


@bp.post("/fiscal/nfce/transmitir")
@login_obrigatorio("pdv")
def transmitir():
    """Transmite as NFC-e emitidas em contingência."""
    resumo, msg = svc.transmitir_pendentes(autor=autor())
    flash(msg, "erro" if (resumo["sem_resposta"] or resumo["rejeitadas"]) else "ok")
    return redirect(request.referrer or url_for("fiscal.notas"))


@bp.get("/fiscal/cep/<cep>")
@login_obrigatorio()
def cep(cep):
    return jsonify(svc.consultar_cep(cep) or {})


@bp.get("/fiscal/regras")
@login_obrigatorio("fiscal")
def regras():
    return render_template("fiscal/regras.html", regras=PerfilFiscal.query.order_by(PerfilFiscal.nome).all(), svc=svc)


@bp.route("/fiscal/regras/nova", methods=["GET", "POST"])
@bp.route("/fiscal/regras/<int:rid>", methods=["GET", "POST"])
@login_obrigatorio("fiscal")
def regra(rid=None):
    r = achar(PerfilFiscal, rid) if rid else PerfilFiscal(cfop_estadual="5102", cfop_interestadual="6102",
                                                           icms_situacao="102", pis_cst="99", cofins_cst="99")
    if request.method == "POST":
        if request.form.get("excluir") and r.id:
            from erp.models import Produto
            if r.padrao or Produto.query.filter_by(perfil_fiscal_id=r.id).first():
                flash("A regra padrão ou usada por produtos não pode ser excluída.", "erro")
            else:
                db.session.delete(r)
                db.session.commit()
                flash("Regra excluída.", "ok")
                return redirect(url_for("fiscal.regras"))
            return redirect(request.url)
        erro = svc.ler_perfil(r, request.form)
        if erro:
            db.session.rollback()
            flash(erro, "erro")
        else:
            if not r.id:
                db.session.add(r)
            db.session.commit()
            flash("Regra fiscal salva.", "ok")
            return redirect(url_for("fiscal.regras"))
    return render_template("fiscal/regra.html", r=r, svc=svc)


@bp.get("/fiscal/notas")
@login_obrigatorio("fiscal")
def notas():
    status = request.args.get("status", "")
    q = NotaFiscal.query
    if status in svc.STATUS:
        q = q.filter_by(status=status)
    modelo = request.args.get("modelo", type=int)
    if modelo in (55, 65):
        q = q.filter_by(modelo=modelo)
    return render_template("fiscal/notas.html", modelo=modelo, notas=q.order_by(NotaFiscal.id.desc()).limit(300).all(), status=status,
                           svc=svc, c=svc.config(), hoje=hoje(), falta=svc.faltando(), pendentes=svc.pendentes(),
                           atrasadas=svc.atrasadas(),
                           inutilizacoes=NotaEvento.query.filter_by(tipo="inutilizacao").order_by(NotaEvento.id.desc())
                           .limit(20).all())


@bp.post("/fiscal/notas/inutilizar")
@login_obrigatorio("fiscal")
def inutilizar():
    try:
        inicio, fim = int(request.form.get("inicio") or 0), int(request.form.get("fim") or 0)
    except ValueError:
        inicio = fim = 0
    modelo = 65 if request.form.get("modelo") == "65" else 55
    ok, msg = svc.inutilizar(inicio, fim, request.form.get("justificativa"), autor(), modelo)
    flash(msg, "ok" if ok else "erro")
    return redirect(url_for("fiscal.notas"))


@bp.get("/fiscal/notas/xmls")
@login_obrigatorio("fiscal")
def xmls():
    try:
        ate = data(request.args.get("ate"), hoje())
        de = data(request.args.get("de"), ate.replace(day=1))
    except ValueError:
        flash("Datas inválidas.", "erro")
        return redirect(url_for("fiscal.notas"))
    zip_, n = svc.xmls_do_periodo(de, ate)
    return Response(zip_, mimetype="application/zip",
                    headers={"Content-Disposition": f"attachment; filename=nfe_{de}_{ate}.zip"})


@bp.route("/vendas/<int:vid>/nfe", methods=["GET", "POST"])
@login_obrigatorio("fiscal")
def emitir(vid):
    v = achar(Venda, vid)
    c = svc.config()
    if request.method == "POST":
        f = request.form
        if f.get("salvar_cliente") and v.cliente:  # o endereço completo fica no cadastro para a próxima nota
            cli = v.cliente
            cli.endereco, cli.numero, cli.complemento = f.get("logradouro", "")[:300], f.get("numero", "")[:20], \
                f.get("complemento", "")[:60]
            cli.bairro, cli.municipio = f.get("bairro", "")[:60], f.get("municipio", "")[:60]
            cli.cod_municipio, cli.cep = so_digitos(f.get("cod_municipio"), 7), so_digitos(f.get("cep"), 8)
            cli.uf, cli.ie = (f.get("uf") or "").upper()[:2], so_digitos(f.get("ie"))
            cli.documento = so_digitos(f.get("documento")) or cli.documento
            db.session.commit()
        ok, msg, avisos = svc.emitir(v, f, autor())
        flash(msg, "ok" if ok else "erro")
        for a in avisos:
            flash(a, "ok")
        if ok:
            return redirect(url_for("fiscal.nota", nid=v.notas[-1].id))
        return render_template("fiscal/emitir.html", v=v, c=c, f=f, svc=svc, falta=svc.faltando(c))
    db.session.commit()
    return render_template("fiscal/emitir.html", v=v, c=c, f=svc.preparar(v), svc=svc, falta=svc.faltando(c))


@bp.post("/vendas/<int:vid>/nfce")
@login_obrigatorio("pdv")
def emitir_nfce(vid):
    """NFC-e de uma venda já feita (quando não saiu no PDV ou foi rejeitada)."""
    v = achar(Venda, vid)
    ok, msg, avisos = svc.emitir_nfce(v, request.form.get("documento"), autor())
    flash(msg, "ok" if ok else "erro")
    for a in avisos:
        flash(a, "ok")
    return redirect(url_for("vendas.ver", vid=v.id))


@bp.get("/vendas/<int:vid>/danfce")
@login_obrigatorio("pdv")
def danfce_da_venda(vid):
    """Cupom (DANFCE) da NFC-e autorizada da venda: o PDV abre esta página para imprimir."""
    v = achar(Venda, vid)
    nota = next((n for n in reversed(v.notas) if n.modelo == 65 and n.status in ("autorizada", "cancelada",
                                                                                     "contingencia")), None)
    if not nota:
        return redirect(url_for("vendas.imprimir", vid=vid))
    try:
        pdf = svc.danfe_pdf(nota.xml, 65)
    except Exception as e:
        flash(f"Não foi possível gerar o DANFCE ({e.__class__.__name__}). O XML continua valendo.", "erro")
        return redirect(url_for("vendas.ver", vid=vid))
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=DANFCE-{nota.numero}.pdf"})


@bp.route("/fiscal/notas/<int:nid>", methods=["GET", "POST"])
@login_obrigatorio("fiscal")
def nota(nid):
    n = achar(NotaFiscal, nid)
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "consultar":
            ok, msg = svc.consultar(n)
        elif acao == "cancelar":
            ok, msg = svc.cancelar(n, request.form.get("texto"), autor())
        elif acao == "correcao":
            ok, msg = svc.carta_correcao(n, request.form.get("texto"), autor())
        else:
            ok, msg = False, "Ação desconhecida."
        flash(msg, "ok" if ok else "erro")
        return redirect(request.url)
    return render_template("fiscal/nota.html", n=n, svc=svc)


def _arquivo(conteudo, nome, mime):
    return Response(conteudo, mimetype=mime, headers={"Content-Disposition": f"attachment; filename={nome}"})


@bp.get("/fiscal/notas/<int:nid>/xml")
@login_obrigatorio("fiscal")
def nota_xml(nid):
    n = achar(NotaFiscal, nid)
    if not n.xml:
        flash("Esta nota não tem XML.", "erro")
        return redirect(url_for("fiscal.nota", nid=nid))
    return _arquivo(n.xml, f"{n.chave or n.numero}-nfe.xml", "application/xml")


@bp.get("/fiscal/notas/<int:nid>/danfe")
@login_obrigatorio("fiscal")
def nota_danfe(nid):
    n = achar(NotaFiscal, nid)
    if n.status not in ("autorizada", "cancelada", "contingencia") or not n.xml:
        flash("O DANFE é só de nota autorizada.", "erro")
        return redirect(url_for("fiscal.nota", nid=nid))
    try:
        pdf = svc.danfe_pdf(n.xml, n.modelo)
    except Exception as e:
        flash(f"Não foi possível gerar o DANFE ({e.__class__.__name__}). O XML continua valendo.", "erro")
        return redirect(url_for("fiscal.nota", nid=nid))
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=DANFE-{n.numero}.pdf"})


@bp.get("/fiscal/eventos/<int:eid>/xml")
@login_obrigatorio("fiscal")
def evento_xml(eid):
    ev = achar(NotaEvento, eid)
    if not ev.xml:
        flash("Este evento não tem XML.", "erro")
        return redirect(url_for("fiscal.notas"))
    return _arquivo(ev.xml, f"{ev.tipo}-{ev.id}.xml", "application/xml")
