"""Apontamento de horas na OS, pensado para o celular no chão de fábrica.

Cada apontamento é um custo realizado de mão de obra na OS (OSCusto, grupo "mao_de_obra"): colaborador, horas,
o que foi feito e o valor da hora. O valor vem do cadastro do colaborador; quem cuida de custos (área "os") pode
informar outro no apontamento e editar o valor de cada colaborador. Quem só aponta (almoxarife) não vê valores."""
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from erp.models import Colaborador, OrdemServico, OSCusto, db
from erp.services import almox
from erp.util import CENTAVO, MILESIMO, data_br, dinheiro, hoje, qtd

GRUPO = "mao_de_obra"
DIAS_PARA_TRAS = 7  # quem não cuida de custos aponta até uma semana para trás


class ErroApontamento(Exception):
    pass


def ler_horas(texto):
    """'2,5', '2.5', '2:30', '2h30', '2h' ou '45min' em horas (Decimal com 3 casas)."""
    t = (texto or "").strip().lower().replace(" ", "")
    m = re.fullmatch(r"(\d{1,2})(?:[:h](\d{1,2})?)?(?:min)?", t)
    if m and (":" in t or "h" in t):
        horas, minutos = int(m.group(1)), int(m.group(2) or 0)
        if minutos >= 60:
            raise ErroApontamento("Minutos vão de 0 a 59 (ex.: 2:30).")
        valor = Decimal(horas) + Decimal(minutos) / 60
    elif re.fullmatch(r"\d{1,3}min", t):
        valor = Decimal(t[:-3]) / 60
    else:
        try:
            valor = Decimal(t.replace(",", "."))
        except Exception:
            raise ErroApontamento("Horas como 2,5 ou 2:30.")
    valor = valor.quantize(MILESIMO, ROUND_HALF_UP)
    if not 0 < valor <= 24:
        raise ErroApontamento("As horas ficam entre 0 e 24 por apontamento.")
    return valor


def cuida_de_custos(usuario):
    return usuario.pode("os")


def apontar(f, usuario):
    o = OrdemServico.query.filter_by(id=f.get("os", type=int)).first() if f.get("os", type=int) else None
    if o is None:
        raise ErroApontamento("Escolha a OS.")
    if o.status != "aberta":
        raise ErroApontamento(f"A OS {o.numero} não está aberta.")
    try:
        colab = almox.colaborador(f.get("colaborador"))
    except almox.ErroAlmox:
        raise ErroApontamento("Informe quem trabalhou.")
    horas = ler_horas(f.get("horas"))
    try:
        quando = date.fromisoformat(f.get("data")) if f.get("data") else hoje()
    except ValueError:
        raise ErroApontamento("Data inválida.")
    if quando > hoje():
        raise ErroApontamento("Não dá para apontar horas de um dia que ainda não chegou.")
    if not cuida_de_custos(usuario) and quando < hoje() - timedelta(days=DIAS_PARA_TRAS):
        raise ErroApontamento(f"Apontamento de até {DIAS_PARA_TRAS} dias atrás; mais antigo, peça ao supervisor.")
    valor = None
    if cuida_de_custos(usuario) and (f.get("valor") or "").strip():
        try:
            valor = dinheiro(f.get("valor"), CENTAVO)
        except (ValueError, ArithmeticError):
            raise ErroApontamento("Valor da hora como 45,00.")
        if valor < 0:
            raise ErroApontamento("O valor da hora não pode ser negativo.")
    if valor is None and colab.valor_hora is None:
        from erp.services.custo_hora import da_empresa
        valor = da_empresa(o.empresa_id)  # sem valor próprio: o custo-hora da oficina
    if valor is None:
        if colab.valor_hora is None:
            raise ErroApontamento(f"{colab.nome} ainda não tem valor da hora cadastrado. "
                                  + ("Informe o valor no apontamento ou no cadastro abaixo."
                                     if cuida_de_custos(usuario) else "Peça ao supervisor para cadastrar."))
        valor = Decimal(colab.valor_hora)
    descricao = " ".join((f.get("descricao") or "").split())[:200] or "Horas trabalhadas"
    c = OSCusto(os_id=o.id, grupo=GRUPO, data=quando, descricao=descricao, colaborador=colab.nome,
                quantidade=horas, valor_unitario=valor, autor=(usuario.nome or "")[:120])
    o.custos.append(c)
    almox.registrar(o, "apontamento", f"Apontamento: {colab.nome} · {qtd(horas)} h · {descricao}", usuario.nome)
    return c


def do_dia(usuario, dia=None):
    """Apontamentos lançados pelo usuário no dia (pela data de lançamento), para conferir e corrigir."""
    dia = dia or hoje()
    inicio = datetime.combine(dia, datetime.min.time()) + timedelta(hours=3)
    return (OSCusto.query.filter(OSCusto.grupo == GRUPO, OSCusto.autor == usuario.nome,
                                 OSCusto.criado_em >= inicio, OSCusto.criado_em < inicio + timedelta(days=1))
            .order_by(OSCusto.id.desc()).all())


def pode_excluir(c, usuario):
    if cuida_de_custos(usuario):
        return True
    return c.autor == usuario.nome and c.criado_em and data_br(c.criado_em) == hoje()


def excluir(c, usuario):
    if c.grupo != GRUPO or not pode_excluir(c, usuario):
        raise ErroApontamento("Só dá para apagar o próprio apontamento, no mesmo dia.")
    o = db.session.get(OrdemServico, c.os_id)
    almox.registrar(o, "apontamento", f"Apontamento apagado: {c.colaborador} · {qtd(c.quantidade)} h", usuario.nome)
    db.session.delete(c)


def salvar_valores(f):
    """Valor da hora de cada colaborador (campo valor_<id>; vazio = sem valor)."""
    erros = []
    for c in Colaborador.query.filter_by(ativo=True).all():
        chave = f"valor_{c.id}"
        if chave not in f:
            continue
        texto = (f.get(chave) or "").strip()
        try:
            v = dinheiro(texto, CENTAVO) if texto else None
        except (ValueError, ArithmeticError):
            erros.append(c.nome)
            continue
        if v is not None and v < 0:
            erros.append(c.nome)
            continue
        c.valor_hora = v
    if erros:
        raise ErroApontamento("Confira o valor da hora de: " + ", ".join(erros) + " (como 45,00).")


def novo_colaborador(nome, setor="", valor=""):
    c = almox.colaborador(nome)
    c.setor = " ".join((setor or "").split())[:60] or c.setor
    if (valor or "").strip():
        c.valor_hora = dinheiro(valor, CENTAVO)
    return c

