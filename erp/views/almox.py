"""Ordens de serviço, saída/devolução de material no almoxarifado, retalhos e auditoria do estoque."""
from decimal import Decimal

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from erp.models import Cliente, Colaborador, OrdemServico, Produto, Retalho, db
from erp.seguranca import login_obrigatorio
from erp.services import almox
from erp.util import MILESIMO, data, hoje, numero
from erp.views import achar, autor

bp = Blueprint("almox", __name__)


def buscar_produtos(termo, limite=30):
    termo = (termo or "").strip()
    if not termo:
        return []
    q = Produto.query.filter(Produto.ativo.is_(True))
    for parte in termo.split()[:5]:
        q = q.filter(db.or_(Produto.nome.ilike(f"%{parte}%"), Produto.descricao_tecnica.ilike(f"%{parte}%"),
                            Produto.codigo == parte, Produto.ean == parte))
    return q.order_by(Produto.nome).limit(limite).all()


# ---------- OS ----------
@bp.get("/os")
@login_obrigatorio("os_ver")
def lista():
    status = request.args.get("status", "aberta")
    q = OrdemServico.query
    if status in almox.STATUS_OS:
        q = q.filter_by(status=status)
    return render_template("os/lista.html", lista=q.order_by(OrdemServico.numero.desc()).limit(300).all(),
                           status=status, nomes=almox.STATUS_OS,
                           clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome).all())


@bp.post("/os/nova")
@login_obrigatorio("os")
def nova():
    f = request.form
    cliente_id = f.get("cliente_id", type=int)
    if cliente_id:
        achar(Cliente, cliente_id)
    try:
        o = almox.nova_os(f.get("descricao"), autor(), cliente_id, f.get("responsavel"), bool(f.get("interna")),
                          data(f.get("previsao")), f.get("observacoes"))
    except (almox.ErroAlmox, ValueError) as e:
        flash(str(e) if isinstance(e, almox.ErroAlmox) else "Data de previsão inválida.", "erro")
        return redirect(url_for("almox.lista"))
    db.session.commit()
    flash(f"OS {o.numero} aberta.", "ok")
    return redirect(url_for("almox.ver", oid=o.id))


def _svc_producao():
    from erp.services import producao
    return producao


@bp.route("/os/<int:oid>", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def ver(oid):
    o = achar(OrdemServico, oid)
    if request.method == "POST":
        acao = request.form.get("acao")
        if acao == "anotar":
            texto = " ".join((request.form.get("texto") or "").split())
            if texto:
                ev = almox.registrar(o, "anotacao", texto, autor())
                ev.visivel_cliente = bool(request.form.get("cliente")) and g.usuario.pode("os")
                db.session.commit()
            return redirect(url_for("almox.ver", oid=o.id) + "#diario")
        if acao == "garantia":
            if not g.usuario.pode("os"):
                abort(403)
            n = request.form.get("meses", type=int)
            o.garantia_meses = n if n is not None and 0 <= n <= 120 else None
            db.session.commit()
            flash("Garantia desta OS salva.", "ok")
            return redirect(url_for("almox.ver", oid=o.id))
        if acao == "pedir_avaliacao":
            from erp.services import avaliacao, portal
            if not g.usuario.pode("os"):
                abort(403)
            try:
                portal.gerar_link(o, autor())
            except portal.ErroPortal as ex:
                flash(str(ex), "erro")
                return redirect(url_for("almox.ver", oid=o.id))
            db.session.commit()
            return redirect(avaliacao.whatsapp(o, url_for("cliente.acompanhar", token=o.acomp_token, _external=True)))
        if acao in ("acomp_link", "acomp_etapa", "acomp_ocultar"):
            from erp.services import portal
            if not g.usuario.pode("os"):
                abort(403)
            try:
                if acao == "acomp_link":
                    portal.gerar_link(o, autor())
                    flash("Link de acompanhamento pronto: mande ao cliente.", "ok")
                elif acao == "acomp_etapa":
                    portal.mudar_etapa(o, request.form.get("etapa"), autor())
                    flash("Etapa atualizada (o cliente vê no link).", "ok")
                else:
                    from erp.models import OSEvento
                    ev = OSEvento.query.filter_by(id=request.form.get("evento", type=int) or 0, os_id=o.id).first()
                    if ev:
                        ev.visivel_cliente = False
                db.session.commit()
            except portal.ErroPortal as e:
                db.session.rollback()
                flash(str(e), "erro")
            return redirect(url_for("almox.ver", oid=o.id) + "#acompanhamento")
        if not g.usuario.pode("os"):
            flash("Só o supervisor ou o gerente encerram e reabrem a OS.", "erro")
        elif acao == "encerrar":
            try:
                almox.encerrar(o, autor())
                db.session.commit()
                flash(f"OS {o.numero} encerrada. O resumo de materiais está abaixo e pode ser impresso."
                      + (" Falta faturar: veja o bloco Faturamento." if not o.interna and o.cliente_id
                         and not o.faturas else ""), "ok")
            except almox.ErroAlmox as e:
                flash(str(e), "erro")
        elif acao == "reabrir":
            almox.reabrir(o, autor())
            db.session.commit()
            flash("OS reaberta.", "ok")
        elif acao == "cancelar" and o.status == "aberta":
            if almox.resumo_os(o)["itens"]:
                flash("A OS já tem material lançado: encerre em vez de cancelar.", "erro")
            else:
                o.status = "cancelada"
                almox.liberar_reservas(o, autor())
                almox.registrar(o, "cancelamento", "OS cancelada", autor())
                db.session.commit()
        return redirect(url_for("almox.ver", oid=o.id))
    fat = None
    if g.usuario.pode("financeiro"):
        from erp.services import faturamento
        from erp.services.financeiro import FORMAS
        fat = {**faturamento.resumo(o), "formas": FORMAS, "hoje": hoje()}
    from erp.services import anexos
    from erp.services import qualidade
    return render_template("os/ver.html", o=o, r=almox.resumo_os(o), diario=almox.diario(o), nomes=almox.STATUS_OS,
                           qual=qualidade.resumo(o), notas_servico=_notas_servico(o), fat_hoje=hoje(),
                           avaliacao_os=__import__("erp.models", fromlist=["x"]).AvaliacaoCliente.query.filter_by(os_id=o.id).first(),
                           escala=_escala_os(o), garantia_os=__import__("erp.services.garantia", fromlist=["x"]).situacao(o),
                           fat=fat, tamanho=anexos.tamanho_legivel, pode_excluir_anexo=anexos.pode_excluir,
                           reservas=almox.reservas_da_os(o), rotulo_produto=_rotulo,
                           produtos=Produto.query.filter(Produto.ativo.is_(True)).order_by(Produto.nome).limit(2000).all()
                           if o.status == "aberta" and (g.usuario.pode("os") or g.usuario.pode("almoxarifado")) else [],
                           tem_material_orcado=any(i.grupo == "material" and i.produto_id for i in o.orcamento),
                           acomp=_acompanhamento(o), pecas=_svc_producao().situacao(o),
                           n_desenhos=__import__("erp.models", fromlist=["x"]).DesenhoOS.query.filter_by(
                               os_id=o.id, vigente=True).count())


def _acompanhamento(o):
    """Link do cliente e mensagem pronta (WhatsApp), se o acompanhamento já foi criado."""
    from urllib.parse import quote

    from erp.services import pedido_preco, portal
    if not o.acomp_token or not o.cliente:
        return {"etapas": portal.ETAPAS, "nomes": portal.NOMES}
    url = url_for("cliente.acompanhar", token=o.acomp_token, _external=True)
    texto = (f"Olá! Acompanhe a sua obra \"{o.descricao}\" (OS {o.numero}) por este link: fotos, etapa e previsão. "
             f"Na entrega, a assinatura também é por ele:\n{url}")
    tel = pedido_preco.numero_whatsapp(o.cliente.telefone)
    return {"etapas": portal.ETAPAS, "nomes": portal.NOMES, "url": url,
            "whatsapp": f"https://wa.me/{tel}?text={quote(texto)}" if tel else f"https://wa.me/?text={quote(texto)}"}


@bp.post("/os/<int:oid>/reservas")
@login_obrigatorio("os_ver")
def reservas(oid):
    from erp.services import orcamento
    o = achar(OrdemServico, oid)
    if not (g.usuario.pode("os") or g.usuario.pode("almoxarifado")):
        flash("Seu usuário só consulta a OS.", "erro")
        return redirect(url_for("almox.ver", oid=o.id))
    acao = request.form.get("acao")
    try:
        if acao == "orcamento":
            feitos, avisos = almox.reservar_do_orcamento(o, autor())
            flash(f"{feitos} produto(s) reservado(s) do orçamento." + (" " + " ".join(avisos) if avisos else ""),
                  "ok")
        else:
            p = orcamento.achar_produto(request.form.get("produto"))
            if p is None:
                raise almox.ErroAlmox("Escolha o produto da lista.")
            q = Decimal(0) if acao == "liberar" else numero(request.form.get("quantidade"), MILESIMO)
            almox.reservar(o, p, q, autor())
            flash("Reserva liberada." if not q else "Material reservado.", "ok")
        db.session.commit()
    except almox.ErroAlmox as e:
        db.session.rollback()
        flash(str(e), "erro")
    except ValueError:
        db.session.rollback()
        flash("Quantidade inválida.", "erro")
    return redirect(url_for("almox.ver", oid=o.id) + "#reservas")


@bp.post("/os/<int:oid>/anexos")
@login_obrigatorio("os_ver")
def anexos(oid):
    from erp.models import OSAnexo
    from erp.services import anexos as svc
    o = achar(OrdemServico, oid)
    try:
        if request.form.get("acao") == "excluir":
            svc.excluir(o, achar(OSAnexo, request.form.get("anexo", type=int) or 0), g.usuario)
            flash("Anexo apagado.", "ok")
        elif request.form.get("acao") == "cliente":
            if not g.usuario.pode("os"):
                raise svc.ErroAnexo("Só quem cuida das OS escolhe o que o cliente vê.")
            a = achar(OSAnexo, request.form.get("anexo", type=int) or 0)
            if a.os_id != o.id:
                abort(404)
            a.visivel_cliente = not a.visivel_cliente
            flash(f"{a.nome}: {'aparece' if a.visivel_cliente else 'não aparece mais'} para o cliente.", "ok")
        else:
            if not (g.usuario.pode("os") or g.usuario.pode("almoxarifado")):
                raise svc.ErroAnexo("Seu usuário só consulta a OS.")
            arquivos = [a for a in request.files.getlist("arquivos") if a and a.filename]
            if not arquivos:
                raise svc.ErroAnexo("Escolha uma foto ou um arquivo.")
            for arq in arquivos:
                svc.anexar(o, arq.filename, arq.read(), request.form.get("descricao"), autor())
            flash(f"{len(arquivos)} anexo(s) enviado(s).", "ok")
        db.session.commit()
    except svc.ErroAnexo as e:
        db.session.rollback()
        flash(str(e), "erro")
    return redirect(url_for("almox.ver", oid=o.id) + "#anexos")


@bp.get("/os/anexo/<int:aid>")
@login_obrigatorio("os_ver")
def anexo(aid):
    from flask import Response

    from erp.models import OSAnexo
    from erp.services.anexos import EXIBIR
    a = achar(OSAnexo, aid)
    modo = "inline" if a.mime in EXIBIR and request.args.get("baixar") != "1" else "attachment"
    from urllib.parse import quote
    resp = Response(a.conteudo, mimetype=a.mime if a.mime in EXIBIR else "application/octet-stream")
    resp.headers["Content-Disposition"] = f"{modo}; filename*=UTF-8''{quote(a.nome)}"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


def _rotulo(p):
    from erp.services.orcamento import rotulo_produto
    return rotulo_produto(p)


@bp.get("/os/<int:oid>/imprimir")
@login_obrigatorio("os_ver")
def imprimir(oid):
    o = achar(OrdemServico, oid)
    return render_template("os/imprimir.html", o=o, r=almox.resumo_os(o), diario=almox.diario(o),
                           nomes=almox.STATUS_OS)


# ---------- saída e devolução ----------
@bp.route("/almoxarifado/saida", methods=["GET", "POST"])
@login_obrigatorio("almoxarifado")
def saida():
    pid = request.values.get("produto", type=int)
    oid = request.values.get("os", type=int)
    p = achar(Produto, pid) if pid else None
    if request.method == "POST" and p:
        f = request.form
        o = OrdemServico.query.filter_by(id=f.get("os", type=int) or 0).first()
        tipo = f.get("tipo", "retirada")
        try:
            sobra = None
            if (f.get("sobra_comprimento") or "").strip():
                sobra = {"comprimento": numero(f.get("sobra_comprimento"), MILESIMO),
                         "largura": numero(f.get("sobra_largura"), MILESIMO, Decimal(0)) or None,
                         "localizacao": (f.get("sobra_local") or "").strip()}
            qtd = numero(f.get("quantidade"), MILESIMO, Decimal(0))
            gasto = numero(f.get("gasto_devolvido"), MILESIMO, Decimal(0))
        except ValueError:
            flash("Confira os números (quantidade e medidas em metros, como 2,5).", "erro")
            return redirect(url_for("almox.saida", produto=p.id, os=oid))
        try:
            almox.exigir_aberta(o)
            if tipo == "devolucao":
                almox.devolver(o, p, qtd, f.get("quem"), autor(), sobra, f.get("obs"))
                msg = f"Devolução de {p.nome} registrada na OS {o.numero}."
            else:
                ret = None
                if f.get("retalho_id", type=int):
                    ret = achar(Retalho, f.get("retalho_id", type=int))
                m = almox.retirar(o, p, qtd, f.get("quem"), autor(), gasto, ret, sobra, f.get("obs"))
                cid = f.get("certificado_id", type=int)
                if cid:
                    from erp.models import CertificadoMaterial
                    cert = achar(CertificadoMaterial, cid)
                    if cert.produto_id == p.id:
                        m.certificado_id = cert.id
                msg = f"Saída de {p.nome} registrada na OS {o.numero}. Saldo agora: {p.estoque.normalize():f} {p.unidade}."
        except almox.ErroAlmox as e:
            db.session.rollback()
            flash(str(e), "erro")
            return redirect(url_for("almox.saida", produto=p.id, os=o.id if o else None))
        db.session.commit()
        flash(msg, "ok")
        return redirect(url_for("almox.saida", os=o.id))
    termo = request.args.get("q", "")
    if termo.strip() and request.args.get("lido"):  # veio do leitor: código exato abre o material direto
        exato = Produto.query.filter(Produto.ativo.is_(True),
                                     db.or_(Produto.ean == termo.strip(), Produto.codigo == termo.strip())).all()
        if len(exato) == 1:
            return redirect(url_for("almox.saida", produto=exato[0].id, os=oid))
    return render_template("almox/saida.html", p=p, oid=oid, termo=termo, achados=buscar_produtos(termo),
                           abertas=almox.abertas(), retalhos=almox.retalhos(p) if p else [],
                           frac=almox.situacao_fracionada(p) if p else None,
                           certificados=__import__("erp.services.rastreio", fromlist=["x"]).do_produto(p)[:30] if p else [],
                           colaboradores=Colaborador.query.filter_by(ativo=True).order_by(Colaborador.nome).all())


@bp.route("/os/cronograma", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def cronograma():
    from erp.services import cronograma as svc
    if request.method == "POST":
        if not g.usuario.pode("os"):
            flash("Só o supervisor ou o gerente mudam a previsão.", "erro")
        else:
            o = achar(OrdemServico, request.form.get("os", type=int) or 0)
            try:
                svc.mudar_previsao(o, data(request.form.get("previsao")), autor())
                db.session.commit()
                flash(f"Previsão da OS {o.numero} atualizada.", "ok")
            except (almox.ErroAlmox, ValueError) as e:
                db.session.rollback()
                flash(str(e) if isinstance(e, almox.ErroAlmox) else "Data inválida.", "erro")
        return redirect(url_for("almox.cronograma", **{k: v for k, v in request.args.items()}))
    semanas = min(max(request.args.get("semanas", 8, type=int), 1), 26)
    capacidade = None
    if (request.args.get("capacidade") or "").strip():
        try:
            capacidade = numero(request.args.get("capacidade"), MILESIMO)
            capacidade = capacidade if capacidade > 0 else None
        except ValueError:
            capacidade = None
    if capacidade is None:  # sem informar: a da equipe da produção (Capacidade da oficina)
        from erp.models import Empresa
        from erp.services import capacidade as svc_cap
        n = len(svc_cap.equipe())
        capacidade = svc_cap.horas_pessoa(db.session.get(Empresa, g.usuario.empresa_id)) * n if n else None
    r = svc.montar(semanas, capacidade, (request.args.get("responsavel") or "").strip())
    return render_template("os/cronograma.html", r=r, semanas=semanas, args=request.args,
                           edita=g.usuario.pode("os"))


@bp.get("/almoxarifado/corte")
@login_obrigatorio()
def corte():
    from erp.services import corte as svc
    from erp.services.orcamento import achar_produto
    if not (g.usuario.pode("almoxarifado") or g.usuario.pode("os_ver")):
        flash("Seu usuário não tem acesso a esta área.", "erro")
        return redirect(url_for("painel.inicio"))
    longos = (Produto.query.filter(Produto.ativo.is_(True), Produto.formato == "longo")
              .order_by(Produto.nome).all())
    a = request.args
    plano, erro, p = None, None, None
    serra = a.get("serra", "3")
    sobra = a.get("sobra", "300")
    if a.get("pecas"):
        p = achar_produto(a.get("produto"))
        try:
            if p is None:
                raise svc.ErroCorte("Escolha o material da lista (aço longo).")
            try:
                serra_mm, sobra_mm = int(Decimal(serra.replace(",", "."))), int(Decimal(sobra.replace(",", ".")))
            except Exception:
                raise svc.ErroCorte("Espessura do corte e sobra mínima em milímetros (ex.: 3 e 300).")
            plano = svc.planejar(p, svc.ler_pecas(a.get("pecas")), serra_mm, sobra_mm,
                                 usar_retalhos=a.get("retalhos", "1") == "1")
        except svc.ErroCorte as e:
            erro = str(e)
    o = OrdemServico.query.filter_by(id=a.get("os", type=int)).first() if a.get("os", type=int) else None
    return render_template("almox/corte.html", longos=longos, plano=plano, erro=erro, p=p, a=a, serra=serra,
                           sobra=sobra, o=o, rotulo_produto=_rotulo,
                           abertas=OrdemServico.query.filter_by(status="aberta").order_by(OrdemServico.numero.desc())
                           .all())


@bp.get("/almoxarifado/retalhos")
@login_obrigatorio("estoque_ver")
def retalhos():
    lista = (Retalho.query.filter_by(status="disponivel").join(Produto, Produto.id == Retalho.produto_id)
             .order_by(Produto.nome, Retalho.comprimento.desc()).all())
    return render_template("almox/retalhos.html", lista=lista)


@bp.post("/almoxarifado/retalhos/<int:rid>")
@login_obrigatorio("estoque")
def retalho_sucata(rid):
    """Retalho que virou sucata (sai do estoque com ajuste)."""
    from erp.services import estoque
    r = achar(Retalho, rid)
    if r.status == "disponivel":
        p = r.produto
        estoque.movimentar(p, -Decimal(r.quantidade), "ajuste", autor(), f"Retalho {r.medida} descartado (sucata)",
                           custo=estoque.custo_atual(p))
        r.status = "usado"
        db.session.commit()
        flash("Retalho baixado como sucata.", "ok")
    return redirect(url_for("almox.retalhos"))


# ---------- auditoria ----------
@bp.route("/estoque/auditoria", methods=["GET", "POST"])
@login_obrigatorio("estoque_ver")
def auditoria():
    if request.method == "POST":
        if not g.usuario.pode("estoque"):
            flash("Seu usuário só consulta o estoque.", "erro")
        else:
            p = achar(Produto, request.form.get("produto", type=int) or 0)
            antes, depois = almox.acertar_pelo_kardex(p, autor())
            db.session.commit()
            flash(f"{p.nome}: saldo acertado pelo kardex ({antes.normalize():f} → {depois.normalize():f}).", "ok")
        return redirect(url_for("almox.auditoria"))
    return render_template("estoque/auditoria.html", r=almox.auditoria(), tipos=almox.TIPOS_PRODUTO)


def _escala_os(o):
    from erp.models import AlocacaoEquipe
    return (AlocacaoEquipe.query.filter(AlocacaoEquipe.os_id == o.id, AlocacaoEquipe.data >= hoje())
            .order_by(AlocacaoEquipe.data).limit(30).all())


def _notas_servico(o):
    from erp.models import NotaServico
    return NotaServico.query.filter_by(os_id=o.id).order_by(NotaServico.id).all()


# ---------- qualidade ----------
@bp.route("/os/<int:oid>/qualidade", methods=["GET", "POST"])
@login_obrigatorio("os_ver")
def qualidade(oid):
    from erp.models import Empresa, InspecaoItem
    from erp.services import anexos as svc_anexos
    from erp.services import qualidade as svc
    o = achar(OrdemServico, oid)
    e = db.session.get(Empresa, o.empresa_id)
    if request.method == "POST":
        if not g.usuario.pode("os"):
            abort(403)
        acao, f = request.form.get("acao"), request.form
        ancora = ""
        try:
            if acao == "iniciar":
                flash(f"Checklist criado com {svc.iniciar(o, autor())} itens.", "ok")
            elif acao == "salvar":
                it = achar(InspecaoItem, f.get("item", type=int) or 0)
                if it.os_id != o.id:
                    abort(404)
                arq = request.files.get("foto")
                foto = (arq.filename, arq.read()) if arq and arq.filename else None
                svc.registrar(o, it, f.get("resultado", ""), f.get("medida"), f.get("obs"), autor(), foto)
                ancora = f"#i{it.id}"
            elif acao == "adicionar":
                it = svc.adicionar(o, f.get("etapa"), f.get("novo_item"))
                ancora = f"#i{it.id}"
            elif acao == "excluir":
                it = achar(InspecaoItem, f.get("item", type=int) or 0)
                if it.os_id != o.id:
                    abort(404)
                svc.excluir(it)
            elif acao == "modelo":
                e.inspecao_modelo = svc.normalizar_modelo(f.get("modelo"))
                flash("Modelo do checklist salvo (vale para as próximas OS).", "ok")
            elif acao == "ligar_certificado":
                from erp.models import CertificadoMaterial
                from erp.services import rastreio
                rastreio.ligar(o, achar(CertificadoMaterial, f.get("certificado", type=int) or 0), autor())
                ancora = "#certificados"
            elif acao == "desligar_certificado":
                from erp.models import OSCertificado
                v = achar(OSCertificado, f.get("vinculo", type=int) or 0)
                if v.os_id != o.id:
                    abort(404)
                db.session.delete(v)
                ancora = "#certificados"
            elif acao == "solda":
                from erp.services import soldagem
                try:
                    soldagem.registrar_solda(o, f.get("soldador", type=int), f.get("processo"), f.get("junta"),
                                             data(f.get("data_solda")), f.get("procedimento", type=int), f.get("obs"),
                                             autor(), f.get("consumivel", type=int), f.get("lote", type=int))
                except soldagem.ErroSoldagem as ex:
                    raise svc.ErroQualidade(str(ex))
                except ValueError:
                    raise svc.ErroQualidade("Data inválida.")
                ancora = "#soldas"
            elif acao == "ensaio":
                from erp.services import ensaios
                arq = request.files.get("laudo_arquivo")
                try:
                    e = ensaios.registrar(o, f, data(f.get("data_ensaio")),
                                          (arq.filename, arq.read()) if arq and arq.filename else None, autor())
                except ensaios.ErroEnsaio as ex:
                    raise svc.ErroQualidade(str(ex))
                except ValueError:
                    raise svc.ErroQualidade("Data inválida.")
                if e.resultado == "reprovado":
                    flash("Ensaio reprovado: a não conformidade foi aberta. Depois do reparo, registre o reensaio.",
                          "erro")
                ancora = "#ensaios"
            elif acao == "excluir_solda":
                from erp.models import SoldaOS
                s = achar(SoldaOS, f.get("solda", type=int) or 0)
                if s.os_id != o.id:
                    abort(404)
                almox.registrar(o, "qualidade", f"Registro de solda apagado: {s.junta} ({s.colaborador.nome})", autor())
                db.session.delete(s)
                ancora = "#soldas"
            elif acao == "portal":
                o.databook_cliente = not o.databook_cliente
                flash("Data book " + ("liberado no" if o.databook_cliente else "retirado do") + " portal do cliente.",
                      "ok")
            db.session.commit()
        except (svc.ErroQualidade, svc_anexos.ErroAnexo) as ex:
            db.session.rollback()
            flash(str(ex), "erro")
        return redirect(url_for("almox.qualidade", oid=o.id) + ancora)
    from erp.models import ProcedimentoSolda
    from erp.services import ensaios, manutencao, rastreio, soldagem
    from erp.services import nc as svc_nc
    faltam = rastreio.sem_certificado(o)
    opcoes = [c for p in faltam for c in rastreio.do_produto(p)[:10]]
    return render_template("os/qualidade.html", o=o, r=svc.resumo(o), nomes=svc.RESULTADOS,
                           certificados=rastreio.da_os(o), faltam=faltam, opcoes_cert=opcoes,
                           instrumentos=manutencao.instrumentos_validos(), soldas=soldagem.da_os(o),
                           soldadores=soldagem.opcoes_os(), processos=soldagem.PROCESSOS, hoje=hoje(),
                           consumiveis=soldagem.consumiveis(), metodos=ensaios.METODOS,
                           end=ensaios.da_os(o), rncs=svc_nc.da_os(o),
                           lotes_consumivel=[l for c in soldagem.consumiveis() for l in soldagem.lotes(c)],
                           eps=ProcedimentoSolda.query.filter_by(ativo=True).order_by(ProcedimentoSolda.codigo).all(),
                           modelo="\n".join(f"{a}: {b}" for a, b in svc.modelo(e)))


@bp.get("/os/<int:oid>/databook.pdf")
@login_obrigatorio("os_ver")
def databook(oid):
    from flask import Response

    from erp.services import qualidade as svc
    o = achar(OrdemServico, oid)
    return Response(svc.databook_pdf(o), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="databook_os_{o.numero}.pdf"'})


# ---------- avaliações dos clientes ----------
@bp.route("/os/avaliacoes", methods=["GET", "POST"])
@login_obrigatorio()
def avaliacoes():
    from erp.models import AvaliacaoCliente, Empresa
    from erp.services import avaliacao
    if not (g.usuario.pode("os_ver") or g.usuario.pode("vendas")):
        abort(403)
    if request.method == "POST":
        f = request.form
        if f.get("acao") == "google" and g.usuario.pode("config"):
            url = (f.get("url") or "").strip()[:300]
            if url and not url.startswith("https://"):
                flash("O link do Google começa com https://", "erro")
            else:
                db.session.get(Empresa, g.usuario.empresa_id).google_avaliacao_url = url
                db.session.commit()
                flash("Link do Google salvo.", "ok")
        elif f.get("acao") == "tratar" and g.usuario.pode("os"):
            a = achar(AvaliacaoCliente, f.get("avaliacao", type=int) or 0)
            a.tratada, a.tratativa = True, (f.get("tratativa") or "").strip()[:2000]
            db.session.commit()
            flash("Registrado.", "ok")
        return redirect(url_for("almox.avaliacoes"))
    e = db.session.get(Empresa, g.usuario.empresa_id)
    return render_template("os/avaliacoes.html", r=avaliacao.painel(), e=e, classe=avaliacao.classe)


# ---------- pós-obra e garantia ----------
@bp.route("/os/chamados", methods=["GET", "POST"])
@login_obrigatorio()
def chamados():
    from erp.models import ChamadoGarantia, Empresa
    from erp.services import garantia
    if not (g.usuario.pode("os_ver") or g.usuario.pode("vendas")):
        abort(403)
    if request.method == "POST":
        f, acao = request.form, request.form.get("acao")
        try:
            if acao == "padrao" and g.usuario.pode("config"):
                n = f.get("meses", type=int)
                if n is None or not 0 <= n <= 120:
                    raise garantia.ErroGarantia("Garantia: de 0 a 120 meses.")
                db.session.get(Empresa, g.usuario.empresa_id).garantia_meses = n
                flash("Garantia padrão salva.", "ok")
            elif acao in ("responder", "abrir_os"):
                if not g.usuario.pode("os"):
                    abort(403)
                c = achar(ChamadoGarantia, f.get("chamado", type=int) or 0)
                if acao == "responder":
                    garantia.responder(c, f.get("status"), f.get("resposta"), autor())
                    flash("Resposta salva: o cliente vê no portal.", "ok")
                else:
                    o = garantia.abrir_os(c, autor())
                    db.session.commit()
                    flash(f"OS {o.numero} aberta para o chamado.", "ok")
                    return redirect(url_for("almox.ver", oid=o.id))
            db.session.commit()
        except garantia.ErroGarantia as e:
            db.session.rollback()
            flash(str(e), "erro")
        return redirect(url_for("almox.chamados"))
    abertos = (ChamadoGarantia.query.filter(ChamadoGarantia.status.in_(("aberto", "agendado")))
               .order_by(ChamadoGarantia.criado_em).all())
    fechados = (ChamadoGarantia.query.filter(ChamadoGarantia.status.in_(("resolvido", "recusado")))
                .order_by(ChamadoGarantia.id.desc()).limit(50).all())
    return render_template("os/chamados.html", abertos=abertos, fechados=fechados, status=garantia.STATUS,
                           oportunidades=garantia.oportunidades(), whatsapp=garantia.whatsapp,
                           e=db.session.get(Empresa, g.usuario.empresa_id))
