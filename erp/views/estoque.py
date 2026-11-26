from flask import Blueprint, flash, redirect, render_template, request, url_for

from erp.models import Categoria, MovimentoEstoque, Produto, db
from erp.seguranca import login_obrigatorio
from erp.services import estoque
from erp.util import MILESIMO, numero
from erp.views import achar, autor

bp = Blueprint("estoque", __name__, url_prefix="/estoque")


@bp.get("/")
@login_obrigatorio("estoque_ver")
def inicio():
    filtro = request.args.get("filtro", "todos")
    q = Produto.query.filter(Produto.ativo.is_(True))
    if filtro == "minimo":
        q = q.filter(Produto.estoque_minimo > 0, Produto.estoque <= Produto.estoque_minimo)
    elif filtro == "zerado":
        q = q.filter(Produto.estoque <= 0)
    produtos = q.order_by(Produto.nome).all()
    from erp.models import ReservaMaterial, db
    reservas = dict(db.session.query(ReservaMaterial.produto_id, db.func.sum(ReservaMaterial.quantidade))
                    .group_by(ReservaMaterial.produto_id).all())
    return render_template("estoque/inicio.html", produtos=produtos, filtro=filtro, reservas=reservas,
                           valor=estoque.valor_em_estoque(), custo=estoque.custo_atual)


@bp.get("/movimentos")
@login_obrigatorio("estoque_ver")
def movimentos():
    tipo = request.args.get("tipo", "")
    q = MovimentoEstoque.query
    if tipo in estoque.TIPOS:
        q = q.filter_by(tipo=tipo)
    return render_template("estoque/movimentos.html", tipo=tipo, tipos=estoque.TIPOS,
                           movimentos=q.order_by(MovimentoEstoque.id.desc()).limit(300).all())


@bp.route("/ajuste/<int:pid>", methods=["GET", "POST"])
@login_obrigatorio("estoque")
def ajuste(pid):
    p = achar(Produto, pid)
    if request.method == "POST":
        try:
            novo = numero(request.form.get("novo"), MILESIMO)
        except ValueError:
            flash("Informe o novo saldo (número).", "erro")
            return redirect(request.url)
        motivo = request.form.get("motivo") if request.form.get("motivo") in estoque.MOTIVOS_AJUSTE else "Outro"
        obs = (request.form.get("obs") or "").strip()
        estoque.ajustar(p, novo, "ajuste", autor(), f"{motivo}" + (f": {obs}" if obs else ""))
        db.session.commit()
        flash(f"Estoque de {p.nome} ajustado.", "ok")
        return redirect(url_for("cad.produto", pid=p.id))
    return render_template("estoque/ajuste.html", p=p, motivos=estoque.MOTIVOS_AJUSTE)


@bp.route("/inventario", methods=["GET", "POST"])
@login_obrigatorio("estoque")
def inventario():
    cat = request.values.get("categoria", type=int)
    q = Produto.query.filter(Produto.ativo.is_(True))
    if cat:
        q = q.filter(Produto.categoria_id == cat)
    produtos = q.order_by(Produto.nome).all()
    if request.method == "POST":
        contados = {}
        for p in produtos:
            texto = (request.form.get(f"contado_{p.id}") or "").strip()
            if not texto:
                continue
            try:
                v = numero(texto, MILESIMO)
            except ValueError:
                flash(f"{p.nome}: contagem inválida.", "erro")
                return redirect(request.url)
            if v < 0:
                flash(f"{p.nome}: contagem negativa.", "erro")
                return redirect(request.url)
            contados[p] = v
        mudou = sum(1 for p, v in contados.items() if estoque.ajustar(p, v, "inventario", autor(), "Inventário"))
        db.session.commit()
        flash(f"Inventário gravado: {mudou} produto(s) com diferença ajustados.", "ok")
        return redirect(url_for("estoque.movimentos", tipo="inventario"))
    return render_template("estoque/inventario.html", produtos=produtos, cat=cat,
                           categorias=Categoria.query.order_by(Categoria.nome).all())
