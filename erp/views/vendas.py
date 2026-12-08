"""Pedidos de venda, PDV (frente de caixa) e caixa."""
from decimal import Decimal

from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, url_for

from erp.models import Caixa, CaixaMovimento, Cliente, Produto, Venda, VendaItem, agora_utc, db
from erp.seguranca import login_obrigatorio
from erp.services import vendas as svc
from erp.util import CENTAVO, MILESIMO, numero
from erp.views import achar, autor

bp = Blueprint("vendas", __name__)


# ---------- pedidos ----------
@bp.get("/vendas")
@login_obrigatorio("vendas_ver")
def lista():
    status = request.args.get("status", "")
    origem = request.args.get("origem", "")
    q = Venda.query
    if status in svc.STATUS:
        q = q.filter_by(status=status)
    if origem in ("pdv", "pedido"):
        q = q.filter_by(origem=origem)
    termo = (request.args.get("q") or "").strip()
    if termo.isdigit():
        q = q.filter(Venda.numero == int(termo))
    elif termo:
        q = q.filter(Venda.cliente_nome.ilike(f"%{termo}%"))
    return render_template("vendas/lista.html", vendas=q.order_by(Venda.id.desc()).limit(300).all(),
                           status=status, origem=origem, termo=termo, nomes=svc.STATUS, formas=svc.FORMAS)


@bp.post("/vendas/nova")
@login_obrigatorio("vendas")
def nova():
    v = svc.nova("pedido", g.usuario)
    db.session.commit()
    return redirect(url_for("vendas.ver", vid=v.id))


@bp.route("/vendas/<int:vid>", methods=["GET", "POST"])
@login_obrigatorio("vendas_ver")
def ver(vid):
    v = achar(Venda, vid)
    if request.method == "POST":
        if not g.usuario.pode("vendas"):
            flash("Seu usuário só pode consultar vendas.", "erro")
            return redirect(request.url)
        f = request.form
        acao = f.get("acao")
        try:
            if acao == "cancelar":
                svc.cancelar(v, autor(), (f.get("motivo") or "").strip()[:200])
                db.session.commit()
                flash(f"Venda #{v.numero} cancelada: estoque devolvido e contas apagadas.", "ok")
                return redirect(request.url)
            if v.status != "orcamento":
                raise svc.ErroVenda("Venda já confirmada: para mudar, cancele e faça outra.")
            if acao == "incluir":
                termo = (f.get("produto") or "").strip()
                achados = svc.buscar_produto(termo)
                if not achados:
                    raise svc.ErroVenda("Produto não encontrado.")
                q = numero(f.get("quantidade"), MILESIMO, Decimal(1))
                svc.incluir(v, achados[0], q)
            elif (acao or "").startswith("remover-") and acao[8:].isdigit():
                item = achar(VendaItem, int(acao[8:]))
                if item.venda_id == v.id:
                    v.itens.remove(item)
                    svc.recalcular(v)
            elif acao in ("salvar", "confirmar"):
                cid = f.get("cliente_id", type=int)
                svc.definir_cliente(v, achar(Cliente, cid) if cid else None)
                if not v.cliente and (f.get("cliente_nome") or "").strip():
                    v.cliente_nome = f["cliente_nome"].strip()[:160]
                for i in v.itens:
                    i.quantidade = numero(f.get(f"qtd_{i.id}"), MILESIMO, Decimal(i.quantidade))
                    i.preco = numero(f.get(f"preco_{i.id}"), CENTAVO, Decimal(i.preco))
                    if i.quantidade <= 0 or i.preco < 0:
                        raise svc.ErroVenda("Quantidade e preço precisam ser positivos.")
                v.desconto = numero(f.get("desconto"), CENTAVO, Decimal(0))
                v.acrescimo = numero(f.get("acrescimo"), CENTAVO, Decimal(0))
                v.observacoes = (f.get("observacoes") or "").strip()[:2000]
                v.forma = f.get("forma") if f.get("forma") in svc.FORMAS else ""
                v.prazo = (f.get("prazo") or "").strip()[:60]
                svc.recalcular(v)
                svc.validar_desconto(v, g.usuario)
                if acao == "confirmar":
                    svc.confirmar(v, f.get("forma"), f.get("prazo"), autor())
                    flash(f"Venda #{v.numero} confirmada.", "ok")
            db.session.commit()
        except svc.ErroVenda as e:
            db.session.rollback()
            flash(str(e), "erro")
        except (ValueError, ArithmeticError):
            db.session.rollback()
            flash("Confira quantidades e valores (números como 12,50).", "erro")
        return redirect(request.url)
    return render_template("vendas/ver.html", v=v, nomes=svc.STATUS, formas=svc.FORMAS,
                           clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome).all())


@bp.get("/vendas/<int:vid>/imprimir")
@login_obrigatorio("vendas_ver")
def imprimir(vid):
    return render_template("vendas/imprimir.html", v=achar(Venda, vid), formas=svc.FORMAS)


# ---------- PDV ----------
@bp.get("/pdv")
@login_obrigatorio("pdv")
def pdv():
    c = svc.caixa_aberto(g.usuario)
    if not c:
        return render_template("vendas/abrir_caixa.html")
    from erp.services import fiscal
    falta = fiscal.faltando_nfce()
    db.session.commit()  # a configuração fiscal vazia criada na primeira visita
    cfg = fiscal.config()
    return render_template("vendas/pdv.html", caixa=c, formas=svc.FORMAS, nfce_falta=falta, cfg=cfg,
                           pendentes=len(fiscal.pendentes()[0]), atrasadas=len(fiscal.atrasadas()))


@bp.post("/pdv/abrir")
@login_obrigatorio("pdv")
def abrir_caixa():
    if svc.caixa_aberto(g.usuario):
        return redirect(url_for("vendas.pdv"))
    try:
        abertura = numero(request.form.get("abertura"), CENTAVO, Decimal(0))
    except ValueError:
        abertura = Decimal(0)
    db.session.add(Caixa(usuario_id=g.usuario.id, abertura=max(abertura, Decimal(0))))
    db.session.commit()
    return redirect(url_for("vendas.pdv"))


@bp.get("/pdv/produtos")
@login_obrigatorio("pdv")
def pdv_produtos():
    return jsonify([{"id": p.id, "nome": p.nome, "codigo": p.codigo, "preco": str(p.preco), "unidade": p.unidade,
                     "estoque": str(p.estoque.normalize())} for p in svc.buscar_produto(request.args.get("q"))])


@bp.get("/pdv/clientes")
@login_obrigatorio("pdv")
def pdv_clientes():
    termo = (request.args.get("q") or "").strip()
    if len(termo) < 2:
        return jsonify([])
    lista = (Cliente.query.filter(Cliente.ativo.is_(True), db.or_(Cliente.nome.ilike(f"%{termo}%"),
                                                                    Cliente.documento == termo))
             .order_by(Cliente.nome).limit(10).all())
    return jsonify([{"id": c.id, "nome": c.nome, "documento": c.documento} for c in lista])


@bp.post("/pdv/finalizar")
@login_obrigatorio("pdv")
def pdv_finalizar():
    c = svc.caixa_aberto(g.usuario)
    if not c:
        return jsonify(erro="Abra o caixa antes de vender."), 400
    d = request.get_json(silent=True) or {}
    try:
        cliente = achar(Cliente, int(d["cliente_id"])) if d.get("cliente_id") else None
        v = svc.nova("pdv", g.usuario, cliente, c)
        for item in d.get("itens") or []:
            p = Produto.query.filter_by(id=int(item["id"]), ativo=True).first()
            if not p:
                raise svc.ErroVenda("Produto não encontrado.")
            svc.incluir(v, p, numero(str(item["qtd"]), MILESIMO))
        v.desconto = numero(str(d.get("desconto") or "0"), CENTAVO)
        if v.desconto < 0 or v.desconto > v.subtotal:
            raise svc.ErroVenda("Desconto inválido.")
        svc.recalcular(v)
        svc.validar_desconto(v, g.usuario)
        if d.get("forma") == "dinheiro":
            v.recebido = numero(str(d.get("recebido") or v.total), CENTAVO)
            if v.recebido < v.total:
                raise svc.ErroVenda("Valor recebido menor que o total.")
        svc.confirmar(v, d.get("forma"), d.get("prazo") or "", autor())
        db.session.commit()
    except svc.ErroVenda as e:
        db.session.rollback()
        return jsonify(erro=str(e)), 400
    except (ValueError, KeyError, TypeError, ArithmeticError):
        db.session.rollback()
        return jsonify(erro="Dados da venda inválidos."), 400
    troco = (Decimal(v.recebido) - Decimal(v.total)) if v.recebido is not None else Decimal(0)
    resposta = {"ok": True, "id": v.id, "numero": v.numero, "total": str(v.total), "troco": str(troco),
                "cupom": url_for("vendas.imprimir", vid=v.id)}
    if d.get("nfce"):  # a venda já está gravada; a nota pode falhar e ser emitida depois pela venda
        from erp.services import fiscal
        try:
            ok, msg, _ = fiscal.emitir_nfce(v, d.get("cpf") or "", autor())
        except Exception as e:  # nunca perder a venda por causa da nota
            db.session.rollback()
            ok, msg = False, f"NFC-e não emitida ({e.__class__.__name__}). Emita pela tela da venda."
        resposta.update(nfce_ok=ok, nfce_msg=msg, venda=url_for("vendas.ver", vid=v.id))
        if ok:
            resposta["cupom"] = url_for("fiscal.danfce_da_venda", vid=v.id)
            resposta["contingencia"] = any(n.status == "contingencia" for n in v.notas)
            if not resposta["contingencia"]:  # a SEFAZ respondeu: aproveita para mandar as que ficaram offline
                try:
                    if fiscal.pendentes()[0]:
                        fiscal.transmitir_pendentes(limite=5, autor=autor())
                except Exception:
                    db.session.rollback()
    return jsonify(**resposta)


@bp.route("/caixa", methods=["GET", "POST"])
@login_obrigatorio("pdv")
def caixa():
    c = svc.caixa_aberto(g.usuario)
    if request.method == "POST" and c:
        acao = request.form.get("acao")
        try:
            valor = numero(request.form.get("valor"), CENTAVO)
        except ValueError:
            flash("Informe um valor válido.", "erro")
            return redirect(url_for("vendas.caixa"))
        if acao in ("sangria", "suprimento"):
            if valor <= 0:
                flash("O valor precisa ser maior que zero.", "erro")
            else:
                c.movimentos.append(CaixaMovimento(tipo=acao, valor=valor,
                                                   motivo=(request.form.get("motivo") or "").strip()[:160]))
                db.session.commit()
                flash(f"{acao.capitalize()} registrada.", "ok")
        elif acao == "fechar":
            c.contado, c.fechado_em = valor, agora_utc()
            db.session.commit()
            flash("Caixa fechado.", "ok")
            return redirect(url_for("vendas.caixa_ver", cid=c.id))
        return redirect(url_for("vendas.caixa"))
    anteriores = Caixa.query.filter(Caixa.fechado_em.isnot(None)).order_by(Caixa.id.desc()).limit(30).all()
    return render_template("vendas/caixa.html", c=c, r=svc.resumo_caixa(c) if c else None, formas=svc.FORMAS,
                           anteriores=anteriores, resumo=svc.resumo_caixa)


@bp.get("/caixa/<int:cid>")
@login_obrigatorio("pdv")
def caixa_ver(cid):
    c = achar(Caixa, cid)
    return render_template("vendas/caixa_ver.html", c=c, r=svc.resumo_caixa(c), formas=svc.FORMAS,
                           vendas=Venda.query.filter_by(caixa_id=c.id).order_by(Venda.id).all())
