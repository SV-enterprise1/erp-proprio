"""Empresa de treino: uma cópia de mentira da empresa, com os dados de exemplo (aço, OS, compras, contas) e um
usuário por função, para a equipe praticar sem mexer nos dados reais. Fica ligada à empresa de verdade
(`treino_de`), que pode recriar as senhas ou apagar tudo.

No treino: uma faixa avisa em todas as telas, nota fiscal não é emitida, nenhum e-mail sai (régua, resumo, contador)
e a cópia de segurança não a inclui."""
import secrets
from datetime import timedelta

from erp.models import Colaborador, Empresa, Usuario, db
from erp.util import hoje

SEM_NOTA = "Empresa de treino: nota fiscal não é emitida aqui."
DOMINIO = "treino.erp"
FUNCOES = [("dono", "Dono (treino)"), ("supervisor", "Supervisor (treino)"), ("almoxarife", "Almoxarife (treino)"),
           ("estoquista", "Compras (treino)"), ("financeiro", "Financeiro (treino)")]


class ErroTreino(Exception):
    pass


def em_treino():
    from erp.tenant import empresa_atual_id
    eid = empresa_atual_id()
    if not eid:
        return False
    e = db.session.get(Empresa, eid)
    return bool(e and e.treino_de)


def da_empresa(empresa_id):
    return db.session.execute(db.select(Empresa).where(Empresa.treino_de == empresa_id),
                              execution_options={"todas_empresas": True}).scalar_one_or_none()


def _senha():
    # fácil de ditar para a equipe: 3 grupos de 4 letras e números, sem os que confundem (0/O, 1/l)
    letras = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(letras) for _ in range(4)) for _ in range(3))


def usuarios(t):
    return db.session.execute(db.select(Usuario).where(Usuario.empresa_id == t.id).order_by(Usuario.id),
                              execution_options={"todas_empresas": True}).scalars().all()


def criar(origem):
    """Cria a empresa de treino de `origem`. Devolve (empresa de treino, senha, [(função, e-mail)])."""
    if origem.treino_de:
        raise ErroTreino("Esta já é uma empresa de treino.")
    if da_empresa(origem.id):
        raise ErroTreino("Já existe uma empresa de treino. Apague a antiga para criar outra do zero.")
    _limpar_sobras(origem)
    marca, senha = secrets.token_hex(3), _senha()
    try:
        return _criar(origem, marca, senha)
    except Exception:
        db.session.rollback()  # tudo ou nada: nada de empresa de treino pela metade
        raise


def _nome(origem):
    return f"TREINO · {origem.nome}"[:160]


def _limpar_sobras(origem):
    """Empresas de treino que ficaram pela metade (criação que falhou antes de ser tudo-ou-nada): com o nome do treino
    desta empresa, sem a ligação e só com usuários do domínio do treino."""
    sobras = db.session.execute(db.select(Empresa).where(Empresa.nome == _nome(origem), Empresa.treino_de.is_(None)),
                                execution_options={"todas_empresas": True}).scalars().all()
    for t in sobras:
        us = usuarios(t)
        if us and all(u.email.endswith("@" + DOMINIO) for u in us):
            _apagar_empresa(t.id)
    if sobras:
        db.session.commit()


def _criar(origem, marca, senha):
    from erp.demo import povoar
    from erp.tenant import usar_empresa
    from erp.views.auth import nova_empresa
    dono, erro = nova_empresa(_nome(origem), FUNCOES[0][1], f"dono.{marca}@{DOMINIO}", senha, confirmar=False)
    if erro:
        raise ErroTreino(erro)
    t = db.session.get(Empresa, dono.empresa_id)
    t.treino_de, t.modulos = origem.id, origem.modulos
    acessos = [(FUNCOES[0][1], dono.email)]
    with usar_empresa(t.id):
        for papel, nome in FUNCOES[1:]:
            u = Usuario(nome=nome, email=f"{papel}.{marca}@{DOMINIO}", papel=papel)
            u.definir_senha(senha)
            db.session.add(u)
            acessos.append((nome, u.email))
        db.session.flush()
        sup = db.session.execute(db.select(Usuario).filter_by(papel="supervisor")).scalar_one()
        for nome, setor, dias in (("João (soldador)", "Solda", 700), ("Pedro (montador)", "Montagem", 400),
                                  ("Glauso (supervisor)", "Produção", 1100)):
            db.session.add(Colaborador(nome=nome, setor=setor, admitido_em=hoje() - timedelta(days=dias),
                                       usuario_id=sup.id if nome.startswith("Glauso") else None))
        povoar(dono)
        db.session.commit()
    return t, senha, acessos


def novas_senhas(origem):
    t = da_empresa(origem.id)
    if t is None:
        raise ErroTreino("Não há empresa de treino.")
    from erp.tenant import usar_empresa
    senha = _senha()
    lista = []
    with usar_empresa(t.id):  # os usuários são da empresa de treino
        for u in usuarios(t):
            u.definir_senha(senha)
            u.pin_hash = ""  # código rápido também cai
            lista.append((u.nome, u.email))
        db.session.commit()
    return senha, lista


def apagar(origem):
    """Apaga a empresa de treino e tudo dela (só a de treino desta empresa, nunca outra)."""
    t = da_empresa(origem.id)
    if t is None:
        raise ErroTreino("Não há empresa de treino.")
    if not t.treino_de or t.treino_de != origem.id or t.id == origem.id:
        raise ErroTreino("Empresa errada.")
    _apagar_empresa(t.id)
    db.session.commit()


def _apagar_empresa(tid):
    for tabela in reversed(db.metadata.sorted_tables):
        if tabela.name != "empresa" and "empresa_id" in tabela.c:
            db.session.execute(tabela.delete().where(tabela.c.empresa_id == tid),
                               execution_options={"todas_empresas": True})
    db.session.execute(Empresa.__table__.delete().where(Empresa.__table__.c.id == tid),
                       execution_options={"todas_empresas": True})
