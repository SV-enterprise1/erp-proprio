"""NFS-e (padrão nacional): configuração, emissão (da OS ou avulsa), notas emitidas, DANFSe e cancelamento."""
from decimal import Decimal

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from erp.models import Cliente, NotaServico, OrdemServico, db
from erp.seguranca import login_obrigatorio
from erp.services import fiscal
from erp.services import nfse as svc
from erp.util import data, hoje, numero
from erp.views import achar, autor

bp = Blueprint("nfse", __name__, url_prefix="/fiscal/nfse")


def _pode():
    if not (g.usuario.pode("fiscal") or g.usuario.pode("financeiro") or g.usuario.pode("config")):
        abort(403)


@bp.get("/")
@login_obrigatorio()
def lista():
    _pode()
    notas = NotaServico.query.order_by(NotaServico.id.desc()).limit(300).all()
    c = fiscal.config()
    return render_template("nfse/lista.html", notas=notas, c=c, falta=svc.faltando(c), ambientes=svc.AMBIENTES)


@bp.route("/config", methods=["GET", "POST"])
@login_obrigatorio()
def config():
    _pode()
    c = fiscal.config()
    if request.method == "POST":
        f = request.form
        try:
            amb = int(f.get("ambiente") or 2)
            c.nfse_ambiente = amb if amb in svc.AMBIENTES else 2
            serie = svc._so_digitos(f.get("serie"))
            if not serie or len(serie) > 5:
                raise svc.ErroNFSe("Série da DPS: de 1 a 5 números.")
            c.nfse_serie = serie
            for k in ("proximo_1", "proximo_2"):
                if f.get(k):
                    v = int(f.get(k))
                    if v < 1:
                        raise ValueError
                    setattr(c, f"nfse_{k}", v)
            cod = svc._so_digitos(f.get("ctribnac"))
            if cod and len(cod) != 6:
                raise svc.ErroNFSe("Código de tributação nacional: 6 dígitos (ex.: 070201).")
            c.nfse_ctribnac = cod
            mun = svc._so_digitos(f.get("ctribmun"))
            c.nfse_ctribmun = mun[:3]
            c.nfse_aliquota = numero(f.get("aliquota"), padrao=None) if (f.get("aliquota") or "").strip() else None
            c.nfse_ptottrib_sn = (numero(f.get("ptottrib_sn"), padrao=None)
                                  if (f.get("ptottrib_sn") or "").strip() else None)
            for v in (c.nfse_aliquota, c.nfse_ptottrib_sn):
                if v is not None and not (0 <= v <= 100):
                    raise svc.ErroNFSe("Percentual entre 0 e 100.")
            c.nfse_descricao = (f.get("descricao") or "").strip()[:2000]
            db.session.commit()
            flash("Configuração da NFS-e salva.", "ok")
        except svc.ErroNFSe as e:
            db.session.rollback()
            flash(str(e), "erro")
        except ValueError:
            db.session.rollback()
            flash("Número inválido.", "erro")
        return redirect(url_for("nfse.config"))
    return render_template("nfse/config.html", c=c, falta=svc.faltando(c), ambientes=svc.AMBIENTES,
                           servicos=svc.SERVICOS)


@bp.route("/nova", methods=["GET", "POST"])
@login_obrigatorio()
def nova():
    _pode()
    c = fiscal.config()
    o = achar(OrdemServico, request.values.get("os", type=int)) if request.values.get("os") else None
    if request.method == "POST":
        f = request.form
        cliente = achar(Cliente, f.get("cliente_id", type=int)) if f.get("cliente_id") else (o.cliente if o else None)
        try:
            n = svc.emitir(c, o, cliente, numero(f.get("valor"), padrao=Decimal(0)), f.get("descricao"),
                           f.get("ctribnac"),
                           numero(f.get("aliquota"), padrao=None) if (f.get("aliquota") or "").strip() else None,
                           bool(f.get("retido")), f.get("local"), data(f.get("competencia")) or hoje(), autor())
            db.session.commit()
        except svc.ErroNFSe as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(url_for("nfse.nova", os=o.id) if o else url_for("nfse.nova"))
        except ValueError:
            db.session.rollback()
            flash("Valor ou data inválidos.", "erro")
            return redirect(url_for("nfse.nova", os=o.id) if o else url_for("nfse.nova"))
        if n.status == "autorizada":
            flash(f"NFS-e {n.numero or ''} autorizada.", "ok")
        else:
            flash(f"NFS-e rejeitada: {n.mensagem}", "erro")
        return redirect(url_for("nfse.ver", nid=n.id))
    valor = None
    descricao = c.nfse_descricao or ""
    if o:
        from erp.services import orcamento
        r = orcamento.calcular(o)
        valor = r["faturado"] or r["venda"]
        descricao = (f"{o.descricao} - OS {o.numero}" + (f". {c.nfse_descricao}" if c.nfse_descricao else ""))
    clientes = Cliente.query.filter_by(ativo=True).order_by(Cliente.nome).limit(2000).all() if not o else []
    return render_template("nfse/nova.html", c=c, o=o, valor=valor, descricao=descricao, clientes=clientes,
                           falta=svc.faltando(c), servicos=svc.SERVICOS, ambientes=svc.AMBIENTES, hoje=hoje())


@bp.route("/<int:nid>", methods=["GET", "POST"])
@login_obrigatorio()
def ver(nid):
    _pode()
    n = achar(NotaServico, nid)
    if request.method == "POST":
        try:
            svc.cancelar(fiscal.config(), n, request.form.get("codigo"), request.form.get("motivo"), autor())
            db.session.commit()
            flash("NFS-e cancelada.", "ok")
        except svc.ErroNFSe as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("nfse.ver", nid=n.id))
    return render_template("nfse/ver.html", n=n, ambientes=svc.AMBIENTES, motivos=svc.MOTIVOS_CANCELAMENTO,
                           servicos=svc.SERVICOS)


@bp.get("/<int:nid>/danfse")
@login_obrigatorio()
def danfse(nid):
    _pode()
    n = achar(NotaServico, nid)
    try:
        pdf = svc.danfse(fiscal.config(), n)
    except svc.ErroNFSe as e:
        flash(str(e), "erro")
        return redirect(url_for("nfse.ver", nid=n.id))
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="nfse_{n.numero or n.id}.pdf"'})


@bp.get("/<int:nid>/xml")
@login_obrigatorio()
def xml(nid):
    _pode()
    n = achar(NotaServico, nid)
    conteudo = n.xml_nfse or n.xml_dps
    if not conteudo:
        abort(404)
    nome = f"nfse_{n.chave}.xml" if n.xml_nfse else f"dps_{n.serie}_{n.numero_dps}.xml"
    return Response(conteudo, mimetype="application/xml", headers={"Content-Disposition": f'attachment; filename="{nome}"'})
