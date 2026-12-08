"""Produtos, categorias, clientes e fornecedores."""
from decimal import Decimal

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from erp.models import Categoria, Cliente, Fornecedor, Lancamento, Produto, ProdutoFornecedor, Venda, db
from erp.seguranca import login_obrigatorio
from erp.services import almox, estoque
from erp.util import CENTAVO, MILESIMO, numero, so_digitos
from erp.views import achar, autor

bp = Blueprint("cad", __name__)
UNIDADES = ["UN", "KG", "G", "L", "ML", "M", "M2", "CX", "PC", "PAR", "KIT", "JG", "RL"]


# ---------- produtos ----------
@bp.get("/produtos")
@login_obrigatorio("produtos_ver")
def produtos():
    termo = (request.args.get("q") or "").strip()
    cat = request.args.get("categoria", type=int)
    q = Produto.query
    if request.args.get("inativos") != "1":
        q = q.filter(Produto.ativo.is_(True))
    if termo:
        q = q.filter(db.or_(Produto.nome.ilike(f"%{termo}%"), Produto.descricao_tecnica.ilike(f"%{termo}%"),
                            Produto.codigo == termo, Produto.ean == termo))
    if request.args.get("tipo") in almox.TIPOS_PRODUTO:
        q = q.filter(Produto.tipo == request.args["tipo"])
    if cat:
        q = q.filter(Produto.categoria_id == cat)
    lista = q.order_by(Produto.nome).limit(500).all()
    return render_template("cad/produtos.html", produtos=lista, termo=termo, cat=cat, tipos=almox.TIPOS_PRODUTO,
                           categorias=Categoria.query.order_by(Categoria.nome).all())


def _ler_produto(p, f):
    try:
        nome = " ".join((f.get("nome") or "").split())[:160]
        if not nome:
            return "Informe o nome do produto."
        preco = numero(f.get("preco"), CENTAVO, Decimal(0))
        minimo = numero(f.get("estoque_minimo"), MILESIMO, Decimal(0))
        markup = numero(f.get("markup"), CENTAVO) if (f.get("markup") or "").strip() else None
    except (ValueError, ArithmeticError):
        return "Confira preço, estoque mínimo e markup (números como 12,50)."
    if preco < 0 or minimo < 0 or (markup is not None and not -100 < markup < 10000):
        return "Valores negativos não são aceitos."
    codigo = (f.get("codigo") or "").strip()[:40]
    if codigo and Produto.query.filter(Produto.codigo == codigo, Produto.id != (p.id or 0)).first():
        return f"Já existe um produto com o código {codigo}."
    cat_id = f.get("categoria_id", type=int) if hasattr(f, "get") else None
    if cat_id and not Categoria.query.filter_by(id=cat_id).first():
        cat_id = None
    from erp.services import fiscal
    erro = fiscal.ler_fiscal_produto(p, f)  # NCM, CEST, EAN, origem e regra fiscal
    if erro:
        return erro
    erro = _ler_almox(p, f)
    if erro:
        return erro
    p.nome, p.codigo, p.preco, p.estoque_minimo, p.markup = nome, codigo, preco, minimo, markup
    p.unidade = f.get("unidade") if f.get("unidade") in UNIDADES else "UN"
    p.categoria_id = cat_id
    p.preco_auto = bool(f.get("preco_auto"))
    p.ativo = bool(f.get("ativo")) if p.id else True
    return None


def _ler_almox(p, f):
    """Tipo (matéria-prima, consumível), formato do aço, descrição técnica, medidas e troca."""
    try:
        comp = numero(f.get("comprimento_padrao"), MILESIMO) if (f.get("comprimento_padrao") or "").strip() else None
        larg = numero(f.get("largura_padrao"), MILESIMO) if (f.get("largura_padrao") or "").strip() else None
        peso = numero(f.get("peso_unitario"), Decimal("0.0001")) if (f.get("peso_unitario") or "").strip() else None
        esp = numero(f.get("espessura"), Decimal("0.01")) if (f.get("espessura") or "").strip() else None
    except ValueError:
        return "Confira as medidas e o peso (números como 6 ou 2,98)."
    if any(x is not None and x <= 0 for x in (comp, larg, peso, esp)):
        return "Medidas e peso precisam ser maiores que zero."
    p.tipo = f.get("tipo") if f.get("tipo") in almox.TIPOS_PRODUTO else "mercadoria"
    p.formato = f.get("formato") if f.get("formato") in almox.FORMATOS else ""
    if p.formato and p.tipo != "materia_prima":
        return "Aço longo/plano é matéria-prima: mude o tipo."
    unidade = f.get("unidade")
    if p.formato == "longo" and unidade not in ("M", "KG"):
        return "Aço longo fica no estoque em metros (M) ou quilos (KG)."
    if p.formato == "plano" and unidade not in ("M2", "KG"):
        return "Chapa fica no estoque em m² (M2) ou quilos (KG)."
    if p.formato == "plano" and esp and not peso:
        peso = almox.peso_chapa(esp)  # 7,85 kg/m² por mm
    p.comprimento_padrao, p.largura_padrao, p.peso_unitario = comp, larg if p.formato == "plano" else None, peso
    p.descricao_tecnica = " ".join((f.get("descricao_tecnica") or "").split()).upper()[:200]
    p.norma = " ".join((f.get("norma") or "").split())[:60]
    p.exige_troca = bool(f.get("exige_troca"))
    return None


@bp.post("/produtos/<int:pid>/apelido")
@login_obrigatorio("produtos")
def produto_apelido(pid):
    """Remove um nome de fornecedor ligado ao produto (a nota volta a pedir conferência)."""
    from erp.models import ProdutoApelido
    p = achar(Produto, pid)
    a = achar(ProdutoApelido, request.form.get("remover", type=int) or 0)
    if a.produto_id == p.id:
        db.session.delete(a)
        db.session.commit()
        flash("Correspondência removida.", "ok")
    return redirect(url_for("cad.produto", pid=pid))


@bp.route("/produtos/novo", methods=["GET", "POST"])
@bp.route("/produtos/<int:pid>", methods=["GET", "POST"])
@login_obrigatorio("produtos_ver")
def produto(pid=None):
    p = achar(Produto, pid) if pid else Produto(estoque=0, ativo=True, unidade="UN")
    if request.method == "POST":
        if not g.usuario.pode("produtos"):
            flash("Seu usuário só pode consultar produtos.", "erro")
            return redirect(request.url)
        novo = not p.id
        erro = _ler_produto(p, request.form)
        if not erro and novo:
            try:
                inicial = numero(request.form.get("estoque_inicial"), MILESIMO, Decimal(0))
            except ValueError:
                erro = "Estoque inicial inválido."
        if erro:
            db.session.rollback()
            flash(erro, "erro")
        else:
            if novo:
                db.session.add(p)
                if inicial:
                    estoque.movimentar(p, inicial, "cadastro", autor())
            if p.preco_auto:
                sugerido = estoque.preco_sugerido(p)
                if sugerido:
                    p.preco = sugerido
            db.session.commit()
            flash("Produto salvo.", "ok")
            return redirect(url_for("cad.produto", pid=p.id))
    from erp.models import PerfilFiscal
    from erp.services.fiscal import ORIGENS
    from erp.services import historico_preco
    return render_template("cad/produto.html", p=p, unidades=UNIDADES, origens=ORIGENS, almox=almox,
                           hist=historico_preco.resumo(p) if p.id else None,
                           frac=almox.situacao_fracionada(p) if p.id else None,
                           retalhos=almox.retalhos(p) if p.id else [],
                           regras=PerfilFiscal.query.order_by(PerfilFiscal.nome).all(),
                           categorias=Categoria.query.order_by(Categoria.nome).all(),
                           fornecedores=Fornecedor.query.filter_by(ativo=True).order_by(Fornecedor.nome).all(),
                           custo=estoque.custo_atual(p) if p.id else None,
                           sugerido=estoque.preco_sugerido(p) if p.id else None,
                           markup=estoque.markup_de(p) if p.id else None,
                           kardex=estoque.historico(p.id, 30) if p.id else [], tipos=estoque.TIPOS)


@bp.post("/produtos/<int:pid>/fornecedor")
@login_obrigatorio("produtos")
def produto_fornecedor(pid):
    p = achar(Produto, pid)
    f = request.form
    if f.get("remover"):
        link = achar(ProdutoFornecedor, int(f["remover"]))
        db.session.delete(link)
        db.session.commit()
        return redirect(url_for("cad.produto", pid=pid))
    forn = achar(Fornecedor, f.get("fornecedor_id", type=int) or 0)
    try:
        preco = numero(f.get("preco_compra"), Decimal("0.0001"))
        ipi = numero(f.get("ipi_pct"), CENTAVO, Decimal(0))
        st = numero(f.get("st_pct"), CENTAVO, Decimal(0))
    except ValueError:
        flash("Confira preço de compra, IPI e ST.", "erro")
        return redirect(url_for("cad.produto", pid=pid))
    link = next((x for x in p.custos if x.fornecedor_id == forn.id), None) or ProdutoFornecedor(fornecedor=forn)
    if not link.id:
        p.custos.append(link)
    link.preco_compra, link.ipi_pct, link.st_pct = preco, ipi, st
    link.codigo = (f.get("codigo") or "").strip()[:60]
    if f.get("principal") or len(p.custos) == 1:
        for x in p.custos:
            x.principal = x is link
    db.session.flush()
    if p.preco_auto:
        p.preco = estoque.preco_sugerido(p) or p.preco
    db.session.commit()
    flash("Preço do fornecedor salvo.", "ok")
    return redirect(url_for("cad.produto", pid=pid))


@bp.route("/categorias", methods=["GET", "POST"])
@login_obrigatorio("produtos")
def categorias():
    if request.method == "POST":
        f = request.form
        try:
            markup = numero(f.get("markup"), CENTAVO) if (f.get("markup") or "").strip() else None
        except ValueError:
            markup = None
        nome = " ".join((f.get("nome") or "").split())[:80]
        if f.get("id"):
            c = achar(Categoria, int(f["id"]))
            if f.get("excluir"):
                if Produto.query.filter_by(categoria_id=c.id).first():
                    flash("Há produtos nesta categoria: mude-os antes de excluir.", "erro")
                else:
                    db.session.delete(c)
                    db.session.commit()
                return redirect(url_for("cad.categorias"))
            c.nome, c.markup = nome or c.nome, markup
        elif nome:
            if Categoria.query.filter_by(nome=nome).first():
                flash("Essa categoria já existe.", "erro")
                return redirect(url_for("cad.categorias"))
            db.session.add(Categoria(nome=nome, markup=markup))
        db.session.commit()
        return redirect(url_for("cad.categorias"))
    return render_template("cad/categorias.html", categorias=Categoria.query.order_by(Categoria.nome).all())


# ---------- clientes e fornecedores ----------
CAMPOS = {"cliente": (Cliente, ["nome", "documento", "ie", "telefone", "email", "cep", "endereco", "numero",
                                "complemento", "bairro", "municipio", "cod_municipio", "uf", "observacoes"]),
          "fornecedor": (Fornecedor, ["nome", "documento", "contato", "telefone", "email", "uf", "observacoes"])}


def _ler_pessoa(obj, tipo, f):
    for campo in CAMPOS[tipo][1]:
        valor = (f.get(campo) or "").strip()
        if campo in ("documento", "ie"):
            valor = so_digitos(valor)
        elif campo == "cep":
            valor = so_digitos(valor, 8)
        elif campo == "cod_municipio":
            valor = so_digitos(valor, 7)
        elif campo == "uf":
            valor = valor.upper()[:2]
        limite = {"observacoes": 4000, "endereco": 300, "numero": 20}.get(campo, 120 if campo == "email" else 60)
        setattr(obj, campo, valor[:max(limite, 160) if campo == "nome" else limite])
    if not obj.nome:
        return "Informe o nome."
    try:
        if tipo == "cliente":
            obj.limite_credito = numero(f.get("limite_credito"), CENTAVO) if (f.get("limite_credito") or "").strip() else None
        else:
            obj.frete_pct = numero(f.get("frete_pct"), CENTAVO, Decimal(0))
    except ValueError:
        return "Confira os valores numéricos."
    if not obj.id:
        obj.ativo = True  # desativar e reativar são botões próprios (não somem ao salvar o cadastro)
    return None


ROTULOS_USO = {"ordem_servico": "OS", "venda": "venda(s)", "lancamento": "conta(s) a pagar/receber",
               "nota_fiscal": "nota(s) fiscal(is)", "nota_servico": "nota(s) de serviço", "compra": "pedido(s) de compra",
               "nota_entrada": "nota(s) de fornecedor", "cotacao_fornecedor": "cotação(ões)",
               "produto_fornecedor": "produto(s) ligado(s)", "chamado_garantia": "chamado(s) de garantia",
               "visita": "visita(s)", "avaliacao_cliente": "avaliação(ões)"}


def usos(obj):
    """Onde o cadastro aparece no sistema: [(rótulo, quantidade)]. Com uso, não se exclui (só desativa)."""
    tabela = type(obj).__table__
    achados = []
    for t in db.metadata.sorted_tables:
        for fk in t.foreign_keys:
            if fk.column.table is tabela and fk.column.name == "id":
                n = db.session.execute(db.select(db.func.count()).select_from(t)
                                       .where(t.c[fk.parent.name] == obj.id)).scalar()
                if n:
                    achados.append((ROTULOS_USO.get(t.name, t.name.replace("_", " ")), n))
    return achados


def _situacao(obj, tipo, acao):
    """Desativar, reativar ou excluir. Devolve o redirecionamento."""
    nome = "Cliente" if tipo == "cliente" else "Fornecedor"
    if acao == "desativar":
        obj.ativo = False
        abertos = (Lancamento.query.filter(Lancamento.pago_em.is_(None),
                                           (Lancamento.cliente_id if tipo == "cliente" else Lancamento.fornecedor_id) == obj.id)
                   .count())
        db.session.commit()
        flash(f"{nome} desativado: some das listas de escolha (OS, vendas, contas), mas o histórico fica."
              + (f" Atenção: ainda tem {abertos} conta(s) em aberto." if abertos else ""), "ok")
    elif acao == "reativar":
        obj.ativo = True
        db.session.commit()
        flash(f"{nome} reativado.", "ok")
    elif acao == "excluir":
        u = usos(obj)
        if u:
            flash(f"Não dá para excluir: {obj.nome} tem " + ", ".join(f"{n} {r}" for r, n in u)
                  + ". Desative em vez de excluir (o histórico fica).", "erro")
            return redirect(url_for(f"cad.{tipo}", id_=obj.id))
        nome_obj = obj.nome
        db.session.delete(obj)
        db.session.commit()
        flash(f"{nome} {nome_obj} excluído.", "ok")
        return redirect(url_for("cad.clientes" if tipo == "cliente" else "cad.fornecedores"))
    return redirect(url_for(f"cad.{tipo}", id_=obj.id))


def _lista(tipo):
    modelo = CAMPOS[tipo][0]
    termo = (request.args.get("q") or "").strip()
    q = modelo.query
    if request.args.get("inativos") != "1" and not termo:  # buscando pelo nome, acha também os desativados
        q = q.filter(modelo.ativo.is_(True))
    if termo:
        q = q.filter(db.or_(modelo.nome.ilike(f"%{termo}%"), modelo.documento == (so_digitos(termo) or "-")))
    return q.order_by(modelo.ativo.desc(), modelo.nome).limit(500).all(), termo


def _form(tipo, id_, area):
    modelo = CAMPOS[tipo][0]
    obj = achar(modelo, id_) if id_ else modelo()
    if request.method == "POST":
        if not g.usuario.pode(area):
            flash("Seu usuário só pode consultar.", "erro")
            return redirect(request.url)
        if obj.id and request.form.get("acao") in ("desativar", "reativar", "excluir"):
            return _situacao(obj, tipo, request.form["acao"])
        erro = _ler_pessoa(obj, tipo, request.form)
        if erro:
            db.session.rollback()
            flash(erro, "erro")
        else:
            if not obj.id:
                db.session.add(obj)
            db.session.commit()
            flash("Cadastro salvo.", "ok")
            return redirect(url_for(f"cad.{tipo}", id_=obj.id))
    extra = {}
    if obj.id and tipo == "cliente":
        extra["vendas"] = Venda.query.filter_by(cliente_id=obj.id).order_by(Venda.id.desc()).limit(30).all()
        extra["abertos"] = (Lancamento.query.filter_by(cliente_id=obj.id, tipo="receber", pago_em=None)
                            .order_by(Lancamento.vencimento).all())
    if obj.id and tipo == "fornecedor":
        extra["abertos"] = (Lancamento.query.filter_by(fornecedor_id=obj.id, tipo="pagar", pago_em=None)
                            .order_by(Lancamento.vencimento).all())
        extra["produtos"] = ProdutoFornecedor.query.filter_by(fornecedor_id=obj.id).all()
    if obj.id:
        extra["usos"] = usos(obj)
    return render_template("cad/pessoa.html", obj=obj, tipo=tipo, **extra)


@bp.get("/clientes")
@login_obrigatorio("clientes")
def clientes():
    lista, termo = _lista("cliente")
    return render_template("cad/pessoas.html", lista=lista, termo=termo, tipo="cliente")


@bp.route("/clientes/novo", methods=["GET", "POST"])
@bp.route("/clientes/<int:id_>", methods=["GET", "POST"])
@login_obrigatorio("clientes")
def cliente(id_=None):
    return _form("cliente", id_, "clientes")


@bp.get("/fornecedores")
@login_obrigatorio("fornecedores")
def fornecedores():
    lista, termo = _lista("fornecedor")
    return render_template("cad/pessoas.html", lista=lista, termo=termo, tipo="fornecedor")


@bp.route("/fornecedores/novo", methods=["GET", "POST"])
@bp.route("/fornecedores/<int:id_>", methods=["GET", "POST"])
@login_obrigatorio("fornecedores")
def fornecedor(id_=None):
    return _form("fornecedor", id_, "fornecedores")
