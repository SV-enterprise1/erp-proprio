"""Cotações de compra: orçamento da OS → matriz de preços → pedidos de compra."""
from decimal import Decimal

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for

from erp.models import (Cotacao, CotacaoItem, CotacaoLinha, CotacaoPreco, CotacaoReferencia, Empresa, Fornecedor,
                        OrdemServico, Produto, db)
from erp.seguranca import login_obrigatorio
from erp.services import almox, anexos, cotacao as svc, cotacao_ia as ia_svc, lojas as svc_lojas
from erp.services import pedido_preco
from erp.services.correspondencia import ErroIA, analisar_cotacao, candidatos, ia_ligada
from erp.util import MILESIMO, numero
from erp.views import achar, autor
from erp.views.almox import buscar_produtos

bp = Blueprint("cot", __name__, url_prefix="/compras/cotacoes")


@bp.get("/")
@login_obrigatorio("compras")
def lista():
    oid = request.args.get("os", type=int)
    q = Cotacao.query
    if oid:
        q = q.filter_by(os_id=oid)
    return render_template("cotacoes/lista.html", lista=q.order_by(Cotacao.id.desc()).limit(200).all(),
                           abertas=almox.abertas(), oid=oid, nomes=svc.STATUS, ia=ia_ligada())


@bp.post("/nova")
@login_obrigatorio("compras")
def nova():
    o = OrdemServico.query.filter_by(id=request.form.get("os_id", type=int) or 0).first()
    try:
        c = svc.nova(o, autor())
    except almox.ErroAlmox as e:
        flash(str(e), "erro")
        return redirect(url_for("cot.lista"))
    texto = request.form.get("lista") or ""
    arquivo = request.files.get("arquivo")
    conteudo = arquivo.read() if arquivo and arquivo.filename else b""
    if conteudo or (texto.strip() and request.form.get("com_ia") and ia_ligada()):
        try:
            ia_svc.importar(o, arquivo.filename if conteudo else "", conteudo, texto, autor(),
                            descontar_estoque=bool(request.form.get("descontar")), c=c)
        except (ErroIA, ia_svc.ErroLista, anexos.ErroAnexo, svc.ErroCotacao) as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(url_for("cot.lista", os=o.id))
        db.session.commit()
        return redirect(url_for("cot.ver", cid=c.id))
    if texto.strip():
        n, faltando = svc.ler_lista(c, texto)
        if faltando:
            flash(f"{n} item(ns) incluído(s). Não achei o produto destas linhas (inclua à mão ou cadastre): "
                  + " | ".join(faltando[:10]), "erro")
    db.session.commit()
    return redirect(url_for("cot.ver", cid=c.id))


@bp.route("/<int:cid>", methods=["GET", "POST"])
@login_obrigatorio("compras")
def ver(cid):
    c = achar(Cotacao, cid)
    if request.method == "POST":
        f = request.form
        acao = f.get("acao") or ""
        if c.status != "aberta":
            flash("Cotação fechada.", "erro")
            return redirect(url_for("cot.ver", cid=c.id))
        if ia_svc.ocupada(c):
            flash(f"A IA está {c.ia_situacao}; aguarde terminar para mexer na cotação.", "erro")
            return redirect(url_for("cot.ver", cid=c.id))
        if acao == "limpar-aviso":
            c.ia_situacao = ""
            db.session.commit()
            return redirect(url_for("cot.ver", cid=c.id))
        if acao in ("salvar", "gerar", "ia", "precos-web"):
            for i in c.itens:
                if f"etapa_{i.id}" in f:
                    i.etapa = f.get(f"etapa_{i.id}") if f.get(f"etapa_{i.id}") in ia_svc.ETAPAS else ""
                    i.urgente = bool(f.get(f"urgente_{i.id}"))
            erro = svc.salvar(c, f)
            if erro:
                db.session.rollback()
                flash(erro, "erro")
                return redirect(url_for("cot.ver", cid=c.id))
        if acao == "incluir":
            p = achar(Produto, f.get("produto_id", type=int) or 0)
            try:
                q = numero(f.get("quantidade"), MILESIMO, Decimal(1))
            except ValueError:
                q = Decimal(1)
            if q > 0:
                svc.incluir(c, p, q)
                svc_link_precos(c)
        elif acao == "colar":
            n, faltando = svc.ler_lista(c, f.get("lista"))
            svc_link_precos(c)
            flash(f"{n} item(ns) incluído(s)." + (" Sem produto: " + " | ".join(faltando[:10]) if faltando else ""),
                  "erro" if faltando else "ok")
        elif acao == "fornecedor":
            forn = achar(Fornecedor, f.get("fornecedor_id", type=int) or 0)
            svc.adicionar_fornecedor(c, forn)
        elif acao and acao.startswith("tirar-item-"):
            item = achar(CotacaoItem, int(acao.rsplit("-", 1)[1]))
            if item.cotacao_id == c.id:
                db.session.delete(item)
        elif acao and acao.startswith("tirar-forn-"):
            fid = int(acao.rsplit("-", 1)[1])
            for x in list(c.fornecedores):
                if x.fornecedor_id == fid:
                    c.fornecedores.remove(x)
            for i in c.itens:
                for pr in list(i.precos):
                    if pr.fornecedor_id == fid:
                        i.precos.remove(pr)
                if i.escolhido_id == fid:
                    i.escolhido_id = None
        elif acao == "gerar":
            try:
                pedidos = svc.gerar_pedidos(c, autor())
            except (svc.ErroCotacao, almox.ErroAlmox) as e:
                db.session.rollback()
                flash(str(e), "erro")
                return redirect(url_for("cot.ver", cid=c.id))
            db.session.commit()
            flash(f"{len(pedidos)} pedido(s) de compra gerado(s) na OS {c.os.numero}: "
                  + ", ".join(f"#{p.numero} ({p.fornecedor.nome})" for p in pedidos)
                  + ". Confira e marque como enviado.", "ok")
            return redirect(url_for("cot.ver", cid=c.id))
        elif acao == "ia":
            db.session.commit()
            try:
                c.analise = analisar_cotacao(svc.texto_para_ia(c))
            except ErroIA as e:
                flash(str(e), "erro")
        elif acao == "lista-ia":
            arquivo = request.files.get("arquivo")
            conteudo = arquivo.read() if arquivo and arquivo.filename else b""
            try:
                ia_svc.importar(c.os, arquivo.filename if conteudo else "", conteudo, f.get("lista") or "", autor(),
                                descontar_estoque=bool(f.get("descontar")), c=c)
            except (ErroIA, ia_svc.ErroLista, anexos.ErroAnexo, svc.ErroCotacao) as e:
                db.session.rollback()
                flash(str(e), "erro")
                return redirect(url_for("cot.ver", cid=c.id))
        elif acao and acao.startswith("ligar-"):
            linha = _linha(c, acao)
            p = Produto.query.filter_by(id=f.get(f"produto_{linha.id}", type=int) or 0).first()
            try:
                q = numero(f.get(f"qtd_linha_{linha.id}"), MILESIMO)
            except ValueError:
                q = None
            if p is None:
                flash("Escolha o produto da linha (ou cadastre o material).", "erro")
            else:
                try:
                    ia_svc.ligar_linha(c, linha, p, q, autor())
                except svc.ErroCotacao as e:
                    db.session.rollback()
                    flash(str(e), "erro")
                    return redirect(url_for("cot.ver", cid=c.id, _anchor="lista"))
        elif acao and acao.startswith("ignorar-"):
            linha = _linha(c, acao)
            if linha.item_id:
                ia_svc.desfazer_linha(c, linha)
            linha.status = "ignorado"
        elif acao and acao.startswith("voltar-"):
            linha = _linha(c, acao)
            linha.status = "pendente"
        elif acao == "precos-web":
            ids = {int(x) for x in f.getlist("pesquisar") if x.isdigit()}
            try:
                ia_svc.pesquisar_precos(c, ids, autor())
            except (ErroIA, svc.ErroCotacao) as e:
                db.session.rollback()
                flash(str(e), "erro")
                return redirect(url_for("cot.ver", cid=c.id))
        elif acao and acao.startswith("usar-ref-"):
            r = achar(CotacaoReferencia, int(acao.rsplit("-", 1)[1]))
            try:
                forn = ia_svc.usar_referencia(c, r, autor())
            except svc.ErroCotacao as e:
                flash(str(e), "erro")
                return redirect(url_for("cot.ver", cid=c.id))
            flash(f"Preço de {forn.nome} levado para a matriz (confira IPI e frete).", "ok")
        elif acao == "email-todos" or acao.startswith("email-"):
            alvos = c.fornecedores if acao == "email-todos" else [_forn(c, acao)]
            enviados, erros = [], []
            for x in alvos:
                if acao == "email-todos" and (x.respondido_em or not x.fornecedor.email):
                    continue
                try:
                    pedido_preco.enviar_email(c, x, autor())
                    enviados.append(x.fornecedor.nome)
                except pedido_preco.ErroPedido as e:
                    erros.append(str(e))
            if enviados:
                flash("Pedido de preço enviado por e-mail: " + ", ".join(enviados) + ".", "ok")
            if erros or not enviados:
                flash(" ".join(erros) or "Nenhum fornecedor com e-mail cadastrado e sem resposta.", "erro")
        elif acao.startswith("resposta-") or acao.startswith("ler-"):
            x = _forn(c, acao)
            try:
                if acao.startswith("ler-"):
                    pedido_preco.ler_de_novo(c, x, autor())
                else:
                    arq = request.files.get(f"arquivo_{x.fornecedor_id}")
                    conteudo = arq.read() if arq and arq.filename else b""
                    if not pedido_preco.receber_orcamento(c, x, arq.filename if conteudo else "", conteudo,
                                                          f.get(f"texto_{x.fornecedor_id}") or "", autor()):
                        flash("Orçamento guardado. A IA está ocupada ou desligada: use \"Ler com IA\" depois.", "erro")
            except (pedido_preco.ErroPedido, ErroIA, anexos.ErroAnexo, ia_svc.ErroLista) as e:
                db.session.rollback()
                flash(str(e), "erro")
                return redirect(url_for("cot.ver", cid=c.id, _anchor="pedir"))
        elif acao == "cancelar":
            c.status = "cancelada"
        elif acao == "salvar":
            flash("Preços salvos.", "ok")
        db.session.commit()
        return redirect(url_for("cot.ver", cid=c.id))
    termo = request.args.get("q", "")
    usados = {x.fornecedor_id for x in c.fornecedores}
    pedidos = {}
    if c.status == "aberta":
        novos = [x for x in c.fornecedores if not x.token]
        for x in novos:
            pedido_preco.garantir_token(x)
        if novos:
            db.session.commit()
        for x in c.fornecedores:
            url = pedido_preco.link(x)
            texto = pedido_preco.mensagem(c, x, url)
            pedidos[x.fornecedor_id] = {"link": url, "texto": texto, "situacao": pedido_preco.situacao(x),
                                        "itens": svc.texto_pedido_de_preco(c, x),
                                        "tem_whatsapp": bool(pedido_preco.numero_whatsapp(x.fornecedor.telefone))}
    m = svc.matriz(c)
    from erp.services import historico_preco
    alertas_preco, refs_preco = historico_preco.alertas_cotacao(c, m)
    pendentes = [l for l in c.linhas if l.status == "pendente"]
    sugestoes = {}
    if pendentes:
        produtos = Produto.query.filter(Produto.ativo.is_(True)).all()
        for l in pendentes:
            cands = [p for p, _, _ in candidatos(l.descricao, limite=6, produtos=produtos)]
            if l.produto and l.produto not in cands:
                cands.insert(0, l.produto)
            sugestoes[l.id] = cands
    return render_template("cotacoes/ver.html", c=c, m=m, nomes=svc.STATUS, termo=termo,
                           situacao=ia_svc.situacao(c), ocupada=ia_svc.ocupada(c), etapas=ia_svc.ETAPAS,
                           prioridades=ia_svc.prioridades(c), baratos=ia_svc.mais_baratos(c, m),
                           pendentes=pendentes, sugestoes=sugestoes, limite_web=ia_svc.LIMITE_PESQUISA,
                           achados=buscar_produtos(termo) if termo else [], ia=ia_ligada(),
                           fornecedores=[f for f in Fornecedor.query.filter_by(ativo=True).order_by(Fornecedor.nome)
                                         if f.id not in usados],
                           pedidos=pedidos, email_ligado=pedido_preco.email_ligado(),
                           alertas_preco=alertas_preco, refs_preco=refs_preco)


def svc_link_precos(c):
    """Itens novos recebem o último preço conhecido dos fornecedores que já estão na cotação."""
    db.session.flush()
    for x in c.fornecedores:
        for i in c.itens:
            if any(pr.fornecedor_id == x.fornecedor_id for pr in i.precos):
                continue
            link = next((l for l in i.produto.custos if l.fornecedor_id == x.fornecedor_id), None)
            if link:
                i.precos.append(CotacaoPreco(fornecedor_id=x.fornecedor_id, preco=link.preco_compra,
                                             ipi_pct=link.ipi_pct))


def _linha(c, acao):
    linha = achar(CotacaoLinha, int(acao.rsplit("-", 1)[1]))
    if linha.cotacao_id != c.id:
        abort(404)
    return linha


# ---------- lojas perto da empresa ou da obra ----------
@bp.get("/<int:cid>/lojas")
@login_obrigatorio("compras")
def lojas(cid):
    c = achar(Cotacao, cid)
    e = db.session.get(Empresa, c.empresa_id)
    end_empresa, end_obra = svc_lojas.endereco_empresa(e), svc_lojas.endereco_obra(c.os)
    origem = request.args.get("origem", "")
    tipo = request.args.get("tipo", "aco")
    raio = request.args.get("raio", type=int) or 10
    endereco = (request.args.get("endereco") or "").strip()
    if not endereco:
        endereco = end_obra if origem == "obra" else (end_empresa if origem == "empresa" else "")
    res, erro = None, None
    if origem and endereco:
        try:
            res = svc_lojas.procurar(endereco, tipo, raio)
        except svc_lojas.ErroLojas as ex:
            erro = str(ex)
    elif origem:
        erro = ("Cadastre o endereço da empresa (Configurações)." if origem == "empresa"
                else "Informe o endereço da obra (ou cadastre o endereço do cliente da OS).")
    nomes_forn = {f.nome.lower() for f in Fornecedor.query.all()}
    return render_template("cotacoes/lojas.html", c=c, res=res, erro=erro, origem=origem, tipo=tipo, raio=raio,
                           endereco=endereco, end_empresa=end_empresa, end_obra=end_obra, tipos=svc_lojas.TIPOS,
                           raios=svc_lojas.RAIOS, nomes_forn=nomes_forn,
                           google=bool(current_app.config.get("GOOGLE_MAPS_API_KEY")))


@bp.post("/<int:cid>/local-obra")
@login_obrigatorio("compras")
def local_obra(cid):
    c = achar(Cotacao, cid)
    c.os.local_obra = " ".join((request.form.get("local_obra") or "").split())[:300]
    almox.registrar(c.os, "obra", f"Local da obra: {c.os.local_obra or 'o endereço do cliente'}", autor())
    db.session.commit()
    return redirect(url_for("cot.lojas", cid=c.id, origem="obra", tipo=request.form.get("tipo") or "aco"))


@bp.post("/<int:cid>/lojas/fornecedor")
@login_obrigatorio("compras")
def loja_fornecedor(cid):
    """Cadastra a loja do mapa como fornecedor (se ainda não for) e a põe na cotação."""
    c = achar(Cotacao, cid)
    f = request.form
    nome = " ".join((f.get("nome") or "").split())[:160]
    if not nome:
        abort(400)
    forn = Fornecedor.query.filter(db.func.lower(Fornecedor.nome) == nome.lower()).first()
    novo = forn is None
    if novo:
        forn = Fornecedor(nome=nome, telefone=(f.get("telefone") or "")[:30], endereco=(f.get("endereco") or "")[:300],
                          cidade=(f.get("cidade") or "")[:60], uf=(f.get("uf") or "")[:2].upper(),
                          site=(f.get("site") or "")[:200],
                          observacoes=f"Achado no mapa ({f.get('fonte') or 'OpenStreetMap'}), "
                                      f"a {f.get('km') or '?'} km da {f.get('origem') or 'origem'}.")
        db.session.add(forn)
        db.session.flush()
    if c.status == "aberta" and not ia_svc.ocupada(c):
        svc.adicionar_fornecedor(c, forn)
    db.session.commit()
    flash(f"{forn.nome} {'cadastrado como fornecedor e ' if novo else ''}incluído na cotação #{c.numero}. "
          "Use \"Pedir preço aos fornecedores\" para mandar a lista.", "ok")
    return redirect(url_for("cot.lojas", cid=c.id, origem=f.get("v_origem") or "", tipo=f.get("v_tipo") or "aco",
                            raio=f.get("v_raio", type=int) or 10, endereco=f.get("v_endereco") or ""))


def _forn(c, acao):
    fid = int(acao.rsplit("-", 1)[1])
    x = next((y for y in c.fornecedores if y.fornecedor_id == fid), None)
    if x is None:
        abort(404)
    return x


@bp.get("/<int:cid>/pedir/<int:fid>/<canal>")
@login_obrigatorio("compras")
def pedir(cid, fid, canal):
    """Abre o WhatsApp (ou o e-mail do computador) com a mensagem pronta e marca o pedido como enviado."""
    c = achar(Cotacao, cid)
    x = _forn(c, f"x-{fid}")
    if c.status != "aberta" or canal not in ("whatsapp", "email"):
        abort(404)
    texto = pedido_preco.mensagem(c, x, pedido_preco.link(x))
    destino = pedido_preco.whatsapp_url(x, texto) if canal == "whatsapp" else pedido_preco.mailto_url(c, x, texto)
    pedido_preco.marcar_enviado(c, x, "WhatsApp" if canal == "whatsapp" else "e-mail", autor())
    db.session.commit()
    return redirect(destino)
