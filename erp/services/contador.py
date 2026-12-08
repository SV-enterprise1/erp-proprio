"""Pacote do mês para o contador: um ZIP com os XML das notas emitidas (NF-e, NFC-e, NFS-e) e recebidas, e uma
planilha com as contas pagas e recebidas, o extrato, as horas por colaborador, as férias e as admissões. No dia 1
(ou nos primeiros dias, se o sistema estava dormindo) vai sozinho por e-mail, se configurado."""
import io
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal

from erp.models import (AvisoEnviado, Colaborador, Empresa, ExtratoLinha, Ferias, Lancamento, NotaEntrada, NotaFiscal,
                        NotaServico, OSCusto, OrdemServico, agora_utc, db)
from erp.util import hoje, desarmar_planilha

MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
         "novembro", "dezembro"]
LIMITE_ANEXO = 15 * 1024 * 1024
DIAS_ENVIO = 5  # tenta enviar até o dia 5 (se as rotinas não rodaram no dia 1)


class ErroContador(Exception):
    pass


def mes_anterior(d=None):
    d = (d or hoje()).replace(day=1) - timedelta(days=1)
    return d.year, d.month


def _limites(ano, mes):
    ini = date(ano, mes, 1)
    fim = (ini + timedelta(days=32)).replace(day=1)
    return ini, fim, datetime.combine(ini, datetime.min.time()) + timedelta(hours=3), \
        datetime.combine(fim, datetime.min.time()) + timedelta(hours=3)


def _v(x):
    return float(x) if isinstance(x, Decimal) else x


def gerar(empresa_id, ano, mes):
    """Devolve (bytes do ZIP, nome do arquivo, resumo)."""
    from openpyxl import Workbook
    from erp.tenant import usar_empresa
    ini, fim, ini_utc, fim_utc = _limites(ano, mes)
    with usar_empresa(empresa_id):
        e = db.session.get(Empresa, empresa_id)
        saida = io.BytesIO()
        resumo = {}
        with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as z:
            n = 0
            for nf in NotaFiscal.query.filter(NotaFiscal.criado_em >= ini_utc, NotaFiscal.criado_em < fim_utc,
                                              NotaFiscal.xml != "").all():
                pasta = "nfce" if nf.modelo == 65 else "nfe"
                z.writestr(f"notas_emitidas/{pasta}/{nf.chave or nf.numero}_{nf.status}.xml", nf.xml)
                n += 1
            for ns in NotaServico.query.filter(NotaServico.criado_em >= ini_utc, NotaServico.criado_em < fim_utc).all():
                if ns.xml_nfse:
                    z.writestr(f"notas_emitidas/nfse/{ns.numero or ns.numero_dps}_{ns.status}.xml", ns.xml_nfse)
                    n += 1
            resumo["notas emitidas"] = n
            n = 0
            for ne in NotaEntrada.query.filter(NotaEntrada.emissao >= ini, NotaEntrada.emissao < fim,
                                               NotaEntrada.xml != "").all():
                z.writestr(f"notas_recebidas/{ne.chave}.xml", ne.xml)
                n += 1
            resumo["notas recebidas"] = n

            wb = Workbook()
            wb.remove(wb.active)

            def aba(titulo, cab, linhas):
                ws = wb.create_sheet(titulo)
                ws.append(cab)
                for l in linhas:
                    ws.append([_v(x) for x in l])
                resumo[titulo.lower()] = len(linhas)

            pagas = (Lancamento.query.filter(Lancamento.pago_em >= ini, Lancamento.pago_em < fim)
                     .options(db.selectinload(Lancamento.cliente), db.selectinload(Lancamento.fornecedor))
                     .order_by(Lancamento.pago_em).all())
            for tipo, titulo in (("pagar", "Pagas"), ("receber", "Recebidas")):
                aba(titulo, ["Pago em", "Vencimento", "Descrição", "Categoria", "Cliente/fornecedor", "Valor",
                             "Valor pago", "Forma", "Documento"],
                    [(l.pago_em, l.vencimento, l.descricao, l.categoria,
                      (l.cliente.nome if l.cliente else "") if tipo == "receber" else
                      (l.fornecedor.nome if l.fornecedor else ""), l.valor, l.valor_pago or l.valor, l.forma,
                      l.documento) for l in pagas if l.tipo == tipo])
            aba("Extrato", ["Data", "Descrição", "Valor"],
                [(x.data, x.descricao, x.valor) for x in ExtratoLinha.query.filter(
                    ExtratoLinha.data >= ini, ExtratoLinha.data < fim).order_by(ExtratoLinha.data).all()])
            horas = (db.session.query(OSCusto.colaborador, OrdemServico.numero, db.func.sum(OSCusto.quantidade))
                     .join(OrdemServico, OrdemServico.id == OSCusto.os_id)
                     .filter(OSCusto.grupo == "mao_de_obra", OSCusto.data >= ini, OSCusto.data < fim)
                     .group_by(OSCusto.colaborador, OrdemServico.numero)
                     .order_by(OSCusto.colaborador, OrdemServico.numero).all())
            aba("Horas", ["Colaborador", "OS", "Horas apontadas"], [(c or "(sem nome)", o, h) for c, o, h in horas])
            aba("Férias", ["Colaborador", "Início", "Dias", "Dias vendidos", "Período aquisitivo"],
                [(f.colaborador.nome, f.inicio, f.dias, f.abono_dias, f.aquisitivo_inicio) for f in Ferias.query.filter(
                    Ferias.inicio >= ini, Ferias.inicio < fim).order_by(Ferias.inicio).all()])
            aba("Admissões", ["Colaborador", "Setor", "Admitido em"],
                [(c.nome, c.setor, c.admitido_em) for c in Colaborador.query.filter(
                    Colaborador.admitido_em >= ini, Colaborador.admitido_em < fim).all()])
            b = io.BytesIO()
            desarmar_planilha(wb).save(b)
            z.writestr(f"movimento_{ano}-{mes:02d}.xlsx", b.getvalue())
            z.writestr("LEIAME.txt", f"{e.nome} - movimento de {MESES[mes - 1]}/{ano}\n\n"
                       + "\n".join(f"{k}: {v}" for k, v in resumo.items())
                       + f"\n\nGerado em {agora_utc() - timedelta(hours=3):%d/%m/%Y %H:%M}.\n")
        nome = f"contador_{(e.nome or 'empresa').split()[0].lower()}_{ano}-{mes:02d}.zip"
    return saida.getvalue(), nome, resumo


def enviar(empresa_id, ano, mes):
    from erp.services import correio
    from erp.tenant import usar_empresa
    with usar_empresa(empresa_id):
        e = db.session.get(Empresa, empresa_id)
        if not e.contador_email:
            raise ErroContador("Informe o e-mail do contador.")
        if not correio.ligado():
            raise ErroContador("O e-mail do sistema não está configurado (SMTP).")
    conteudo, nome, resumo = gerar(empresa_id, ano, mes)
    texto = (f"Olá! Segue o movimento de {MESES[mes - 1]}/{ano} da {e.nome}:\n\n"
             + "\n".join(f"- {k}: {v}" for k, v in resumo.items()) + "\n")
    anexos = [(nome, "application/zip", conteudo)]
    if len(conteudo) > LIMITE_ANEXO:
        anexos = []
        texto += "\nO arquivo ficou grande para o e-mail: peça o pacote à empresa (ele é baixado no sistema).\n"
    correio.enviar(e.contador_email, f"{e.nome}: movimento de {MESES[mes - 1]}/{ano}", texto, anexos)
    return resumo


def rotina(d=None):
    """Nos primeiros dias do mês: manda o mês anterior ao contador (uma vez por mês)."""
    from erp.services import correio
    from erp.tenant import empresa_atual_id
    d = d or hoje()
    if d.day > DIAS_ENVIO or not correio.ligado():
        return []
    e = db.session.get(Empresa, empresa_atual_id())
    if not (e and e.contador_enviar and e.contador_email):
        return []
    ano, mes = mes_anterior(d)
    chave = f"contador:{ano}-{mes:02d}"
    if AvisoEnviado.query.filter_by(chave=chave).first():
        return []
    try:
        enviar(e.id, ano, mes)
    except Exception as ex:  # tenta de novo no próximo dia
        return [f"contador: ERRO {type(ex).__name__}"]
    db.session.add(AvisoEnviado(chave=chave))
    return [f"contador: movimento de {mes:02d}/{ano} enviado para {e.contador_email}"]
