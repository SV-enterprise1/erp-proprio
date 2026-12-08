"""Tabelas do ERP. Tudo o que pertence a uma empresa herda de DaEmpresa: as consultas só enxergam os dados da
empresa do usuário logado (filtro automático em erp/tenant.py)."""
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import MetaData, String, event
from werkzeug.security import check_password_hash, generate_password_hash

# Nomes das restrições iguais aos que o PostgreSQL dava sozinho (bancos criados antes das migrações): assim uma
# migração futura consegue apagar ou trocar uma restrição pelo nome, no banco novo e no antigo.
CONVENCAO_NOMES = {
    "ix": "ix_%(column_0_label)s",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "fk": "%(table_name)s_%(column_0_N_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}
db = SQLAlchemy(metadata=MetaData(naming_convention=CONVENCAO_NOMES))


def agora_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@event.listens_for(db.Model, "before_insert", propagate=True)
@event.listens_for(db.Model, "before_update", propagate=True)
def _cortar_textos(mapper, conexao, obj):
    """Texto maior que o campo é cortado (o PostgreSQL recusaria a gravação; o SQLite aceitava calado). Protege os
    dados que vêm de fora: nome do fornecedor na nota, histórico do banco, parcela da duplicata."""
    for prop in mapper.column_attrs:
        tipo = prop.columns[0].type
        if isinstance(tipo, String) and tipo.length:
            v = getattr(obj, prop.key, None)
            if isinstance(v, str) and len(v) > tipo.length:
                setattr(obj, prop.key, v[:tipo.length])


class Empresa(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(160), nullable=False)
    documento = db.Column(db.String(14), default="")  # CNPJ/CPF, só dígitos
    uf = db.Column(db.String(2), default="")
    telefone = db.Column(db.String(30), default="")
    endereco = db.Column(db.String(300), default="")
    markup_padrao = db.Column(db.Numeric(6, 2), default=60, nullable=False)  # % sobre o custo
    imposto_venda = db.Column(db.Numeric(5, 2), default=6, nullable=False)  # % estimado sobre a venda (lucro)
    desconto_max = db.Column(db.Numeric(5, 2), default=10, nullable=False, server_default="10")  # % sem gerente
    ativa = db.Column(db.Boolean, default=True, nullable=False)
    # módulos opcionais ligados (o resto, OS/almoxarifado, estoque, compras e financeiro, está sempre ligado)
    modulos = db.Column(db.String(200), default="", nullable=False)
    # custo-hora real da oficina (folha + encargos + despesas fixas ÷ horas apontadas), calculado e aplicado na tela
    custo_hora = db.Column(db.Numeric(10, 2))
    custo_hora_em = db.Column(db.DateTime)
    custo_hora_config = db.Column(db.Text, default="")  # escolhas da tela (JSON): categorias, extras, meses
    # cobrança: PIX próprio (QR "copia e cola" com a chave da empresa) e, opcional, boleto/PIX pelo Asaas
    pix_chave = db.Column(db.String(77), default="")
    pix_nome = db.Column(db.String(25), default="")  # nome do recebedor como aparece no app do banco
    pix_cidade = db.Column(db.String(15), default="")
    asaas_chave = db.Column(db.Text, default="")  # chave da API, cifrada com a SECRET_KEY
    asaas_ambiente = db.Column(db.String(10), default="producao")  # producao | sandbox
    regua_ligada = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())  # lembretes de cobrança automáticos
    regua_dias = db.Column(db.String(40), default="-3,0,3,10")  # dias em relação ao vencimento
    inspecao_modelo = db.Column(db.Text, default="")  # checklist de qualidade ("Etapa: item" por linha)
    caixa_minimo = db.Column(db.Numeric(14, 2))  # previsão de caixa: avisa abaixo deste saldo (vazio = abaixo de zero)
    caixa_saldo = db.Column(db.Numeric(14, 2))  # saldo informado à mão (quando não há conta bancária com saldo)
    caixa_saldo_em = db.Column(db.Date)
    backup_em = db.Column(db.DateTime)  # última cópia de segurança automática
    meta_faturamento = db.Column(db.Numeric(14, 2))  # meta mensal (painel do dono)
    meta_margem = db.Column(db.Numeric(5, 2))  # margem de contribuição desejada, em %
    google_avaliacao_url = db.Column(db.String(300), default="")  # link "avalie no Google" (perfil da empresa)
    garantia_meses = db.Column(db.Integer, default=12)  # garantia padrão das obras
    horas_pessoa_semana = db.Column(db.Numeric(5, 1))
    contador_email = db.Column(db.String(160), default="")  # recebe o pacote do mês no dia 1
    contador_enviar = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())
    treino_de = db.Column(db.Integer, db.ForeignKey("empresa.id", ondelete="CASCADE"), index=True)  # empresa de treino  # horas produtivas por pessoa na semana (vazio = 40)
    tv_token = db.Column(db.String(48), unique=True)  # link do painel da oficina (TV), sem login
    criada_em = db.Column(db.DateTime, default=agora_utc)

    def tem(self, modulo):
        return modulo in (self.modulos or "").split(",")

    def ligar(self, modulo, sim=True):
        atuais = {m for m in (self.modulos or "").split(",") if m}
        (atuais.add if sim else atuais.discard)(modulo)
        self.modulos = ",".join(sorted(atuais))

    @property
    def usa_pdv(self):
        return self.tem("pdv")

    @usa_pdv.setter
    def usa_pdv(self, sim):
        self.ligar("pdv", sim)


class DaEmpresa:
    """Mixin: a linha pertence a uma empresa."""
    empresa_id = db.Column(db.Integer, db.ForeignKey("empresa.id"), nullable=False, index=True)


PAPEIS = {"dono": "Dono (tudo)", "gerente": "Gerente", "supervisor": "Supervisor de produção",
          "almoxarife": "Almoxarife", "estoquista": "Compras", "vendedor": "Vendedor / caixa",
          "financeiro": "Financeiro"}
# o que cada papel acessa ("x_ver" = só consulta). Saída de material ("almoxarifado") e ajuste de estoque
# ("estoque") ficam só com almoxarife, supervisor, gerente e dono: toda retirada tem um responsável.
ACESSOS = {"dono": {"*"},
           "gerente": {"produtos", "clientes", "fornecedores", "estoque", "compras", "vendas", "pdv", "financeiro",
                       "relatorios", "fiscal", "os", "almoxarifado", "rh"},
           "supervisor": {"os", "almoxarifado", "estoque", "produtos_ver", "compras_ver", "fornecedores_ver"},
           "almoxarife": {"almoxarifado", "estoque", "produtos", "os_ver", "compras_ver", "fornecedores_ver"},
           "estoquista": {"produtos", "fornecedores", "compras", "estoque_ver", "os_ver"},
           "vendedor": {"pdv", "vendas", "clientes", "produtos_ver"},
           "financeiro": {"financeiro", "relatorios", "clientes", "fornecedores", "vendas_ver", "fiscal",
                          "compras_ver", "os_ver", "rh"}}
# módulos que a empresa pode desligar (fica só o que usa) e as áreas que dependem de cada um
MODULOS = {"vendas": "Vendas e orçamentos", "pdv": "PDV de loja (frente de caixa e cupom NFC-e)",
           "nfe": "Emissão de NF-e de venda", "relatorios": "Relatórios de lucro, curva ABC e DRE"}
AREA_MODULO = {"vendas": "vendas", "pdv": "pdv", "fiscal": "nfe", "relatorios": "relatorios"}
# o que dá para liberar pessoa a pessoa (na ordem da tela de usuários)
AREAS = {"os": "Abrir, encerrar e cancelar OS", "os_ver": "Ver OS e o diário",
         "almoxarifado": "Saída e devolução de material", "estoque": "Ajuste de estoque, inventário e retalhos",
         "estoque_ver": "Ver saldos e movimentações", "produtos": "Cadastrar produtos e materiais",
         "produtos_ver": "Ver produtos", "compras": "Cotações, pedidos e notas de fornecedor",
         "compras_ver": "Ver compras", "fornecedores": "Cadastrar fornecedores", "fornecedores_ver": "Ver fornecedores",
         "clientes": "Clientes", "financeiro": "Financeiro: contas, banco, saneamento e alertas",
         "relatorios": "Relatórios", "vendas": "Vendas e orçamentos", "vendas_ver": "Ver vendas", "pdv": "PDV",
         "fiscal": "Emitir NF-e", "rh": "Pessoas: férias, exames, holerites e documentos da empresa",
         "config": "Configurações, usuários e agenda"}


class Usuario(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    senha_hash = db.Column(db.String(255), nullable=False)
    papel = db.Column(db.String(12), default="vendedor", nullable=False)
    acessos = db.Column(db.String(400), default="", nullable=False)  # vazio = o padrão do papel
    avisos_desligados = db.Column(db.Text, default="")  # notificações que a pessoa não quer (tipos)
    pin_hash = db.Column(db.String(255), default="")  # código rápido (4 a 6 números) para entrar num aparelho lembrado
    pin_erros = db.Column(db.Integer, default=0, nullable=False, server_default="0")
    pin_bloqueado_ate = db.Column(db.DateTime)
    senha_erros = db.Column(db.Integer, default=0, nullable=False, server_default="0")  # seguidos, de qualquer IP
    senha_bloqueado_ate = db.Column(db.DateTime)
    sessao_versao = db.Column(db.Integer, default=0, nullable=False, server_default="0")  # muda: derruba as sessões
    totp_segredo = db.Column(db.String(200), default="")  # verificação em duas etapas (cifrado com a SECRET_KEY)
    totp_ativo = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())
    totp_ultimo = db.Column(db.Integer, default=0, nullable=False, server_default="0")  # último passo usado
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_utc)
    empresa = db.relationship("Empresa")

    def definir_senha(self, senha):
        self.senha_hash = generate_password_hash(senha)
        self.sessao_versao = (self.sessao_versao or 0) + 1  # as sessões abertas em outros aparelhos caem

    def confere(self, senha):
        return check_password_hash(self.senha_hash, senha)

    def definir_pin(self, pin):
        self.pin_hash = generate_password_hash(pin) if pin else ""
        self.pin_erros, self.pin_bloqueado_ate = 0, None

    def confere_pin(self, pin):
        return bool(self.pin_hash) and check_password_hash(self.pin_hash, pin or "")

    def areas(self):
        """O que o usuário pode: o padrão do papel, ou a lista escolhida para ele (o dono pode tudo)."""
        if self.papel == "dono":
            return {"*"}
        if self.acessos:
            return {a for a in self.acessos.split(",") if a in AREAS}
        return ACESSOS.get(self.papel, set())

    def pode(self, area):
        ok = self.areas()
        if area == "certificado":  # certificado A1 e SEFAZ: usados também na busca de notas de fornecedor
            return "*" in ok or bool(ok & {"fiscal", "compras", "financeiro", "config"})
        base = area[:-4] if area.endswith("_ver") else area
        modulo = AREA_MODULO.get(base)
        if modulo and not (self.empresa and self.empresa.tem(modulo)):
            return False
        return "*" in ok or area in ok or base in ok


class Categoria(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(80), nullable=False)
    markup = db.Column(db.Numeric(6, 2))  # vazio = o padrão da empresa
    __table_args__ = (db.UniqueConstraint("empresa_id", "nome"),)


class Produto(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(40), default="")
    ean = db.Column(db.String(14), default="")  # código de barras
    nome = db.Column(db.String(160), nullable=False)
    unidade = db.Column(db.String(6), default="UN", nullable=False)
    categoria_id = db.Column(db.Integer, db.ForeignKey("categoria.id"))
    preco = db.Column(db.Numeric(12, 2), default=0, nullable=False)
    preco_auto = db.Column(db.Boolean, default=False, nullable=False)  # preço = custo × (1 + markup)
    markup = db.Column(db.Numeric(6, 2))  # vazio = o da categoria ou o padrão
    custo_medio = db.Column(db.Numeric(14, 4))
    estoque = db.Column(db.Numeric(14, 3), default=0, nullable=False)
    estoque_minimo = db.Column(db.Numeric(14, 3), default=0, nullable=False)
    ncm = db.Column(db.String(8), default="")
    cest = db.Column(db.String(7), default="")
    origem = db.Column(db.Integer, default=0, nullable=False)  # origem da mercadoria (0 = nacional)
    perfil_fiscal_id = db.Column(db.Integer, db.ForeignKey("perfil_fiscal.id"))  # vazio = a regra padrão
    # almoxarifado: matéria-prima, consumível ou mercadoria; aço longo (perfil, cantoneira, barra: estoque em metros)
    # ou plano (chapa: em m² ou kg), com as medidas da barra/chapa inteira para converter o que vem na nota
    tipo = db.Column(db.String(14), default="mercadoria", nullable=False)
    formato = db.Column(db.String(6), default="", nullable=False)  # longo | plano | ""
    descricao_tecnica = db.Column(db.String(200), default="")  # nomenclatura padrão da empresa
    norma = db.Column(db.String(60), default="")  # ABNT / SAE / ASTM
    comprimento_padrao = db.Column(db.Numeric(10, 3))  # m (barra de 6 m; comprimento da chapa)
    largura_padrao = db.Column(db.Numeric(10, 3))  # m (chapa)
    peso_unitario = db.Column(db.Numeric(12, 4))  # kg por m (longo) ou por m² (plano)
    exige_troca = db.Column(db.Boolean, default=False, nullable=False)  # só entrega com o gasto devolvido
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_utc)
    categoria = db.relationship("Categoria")
    custos = db.relationship("ProdutoFornecedor", cascade="all, delete-orphan", back_populates="produto")
    apelidos = db.relationship("ProdutoApelido", cascade="all, delete-orphan", back_populates="produto")

    @property
    def nome_tecnico(self):
        return self.descricao_tecnica or self.nome


class Cliente(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(160), nullable=False)
    asaas_id = db.Column(db.String(40), default="")  # cadastro do cliente no Asaas (cobranças)
    regua_pausada = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())  # não manda lembrete de cobrança
    documento = db.Column(db.String(14), default="")
    telefone = db.Column(db.String(30), default="")
    email = db.Column(db.String(120), default="")
    endereco = db.Column(db.String(300), default="")  # rua (logradouro)
    numero = db.Column(db.String(20), default="")
    complemento = db.Column(db.String(60), default="")
    bairro = db.Column(db.String(60), default="")
    municipio = db.Column(db.String(60), default="")
    cod_municipio = db.Column(db.String(7), default="")  # código IBGE (para a NF-e)
    cep = db.Column(db.String(8), default="")
    uf = db.Column(db.String(2), default="")
    ie = db.Column(db.String(14), default="")  # inscrição estadual (vazio = não contribuinte)
    limite_credito = db.Column(db.Numeric(12, 2))  # teto de contas a receber em aberto (vazio = sem limite)
    observacoes = db.Column(db.Text, default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_utc)


class Fornecedor(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(160), nullable=False)
    documento = db.Column(db.String(14), default="")
    contato = db.Column(db.String(120), default="")
    telefone = db.Column(db.String(30), default="")
    email = db.Column(db.String(120), default="")
    uf = db.Column(db.String(2), default="")
    endereco = db.Column(db.String(300), default="")
    cidade = db.Column(db.String(60), default="")
    site = db.Column(db.String(200), default="")
    frete_pct = db.Column(db.Numeric(5, 2), default=0, nullable=False)  # % de frete sobre as compras
    observacoes = db.Column(db.Text, default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_utc)


class ProdutoFornecedor(DaEmpresa, db.Model):
    """Preço de compra do produto em cada fornecedor."""
    id = db.Column(db.Integer, primary_key=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False, index=True)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"), nullable=False, index=True)
    codigo = db.Column(db.String(60), default="")
    preco_compra = db.Column(db.Numeric(14, 4), nullable=False)
    ipi_pct = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    st_pct = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    principal = db.Column(db.Boolean, default=False, nullable=False)
    atualizado_em = db.Column(db.DateTime, default=agora_utc, onupdate=agora_utc)
    produto = db.relationship("Produto", back_populates="custos")
    fornecedor = db.relationship("Fornecedor")


class MovimentoEstoque(DaEmpresa, db.Model):
    """Kardex: cada entrada e saída do estoque."""
    id = db.Column(db.Integer, primary_key=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False, index=True)
    quando = db.Column(db.DateTime, default=agora_utc, nullable=False, index=True)
    tipo = db.Column(db.String(15), nullable=False)  # venda | cancelamento | compra | ajuste | inventario | cadastro
    quantidade = db.Column(db.Numeric(14, 3), nullable=False)  # + entrou, - saiu
    saldo = db.Column(db.Numeric(14, 3))
    custo_unitario = db.Column(db.Numeric(14, 4))
    venda_id = db.Column(db.Integer, index=True)
    compra_id = db.Column(db.Integer, index=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), index=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), index=True)  # quem retirou
    gasto_devolvido = db.Column(db.Numeric(14, 3))  # troca: itens gastos devolvidos na retirada
    certificado_id = db.Column(db.Integer, db.ForeignKey("certificado_material.id", ondelete="SET NULL"), index=True)
    autor = db.Column(db.String(120), default="")  # quem lançou / autorizou
    observacao = db.Column(db.String(200), default="")
    produto = db.relationship("Produto")
    os = db.relationship("OrdemServico")
    colaborador = db.relationship("Colaborador")


class Caixa(DaEmpresa, db.Model):
    """Turno do PDV: abre com um troco, recebe as vendas e fecha com a conferência."""
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuario.id"), nullable=False)
    aberto_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    fechado_em = db.Column(db.DateTime)
    abertura = db.Column(db.Numeric(12, 2), default=0, nullable=False)  # troco inicial
    contado = db.Column(db.Numeric(12, 2))  # dinheiro contado no fechamento
    usuario = db.relationship("Usuario")
    movimentos = db.relationship("CaixaMovimento", cascade="all, delete-orphan", order_by="CaixaMovimento.id")


class CaixaMovimento(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    caixa_id = db.Column(db.Integer, db.ForeignKey("caixa.id"), nullable=False, index=True)
    tipo = db.Column(db.String(12), nullable=False)  # sangria | suprimento
    valor = db.Column(db.Numeric(12, 2), nullable=False)
    motivo = db.Column(db.String(160), default="")
    quando = db.Column(db.DateTime, default=agora_utc)


class Venda(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.Integer, nullable=False)  # sequencial por empresa
    origem = db.Column(db.String(6), default="pedido", nullable=False)  # pdv | pedido
    status = db.Column(db.String(10), default="orcamento", nullable=False)  # orcamento | confirmada | cancelada
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"))
    cliente_nome = db.Column(db.String(160), default="")
    vendedor_id = db.Column(db.Integer, db.ForeignKey("usuario.id"))
    caixa_id = db.Column(db.Integer, db.ForeignKey("caixa.id"))
    forma = db.Column(db.String(15), default="")
    prazo = db.Column(db.String(60), default="")  # a prazo: "30/60/90"
    desconto = db.Column(db.Numeric(12, 2), default=0, nullable=False)
    acrescimo = db.Column(db.Numeric(12, 2), default=0, nullable=False)  # frete/outros
    total = db.Column(db.Numeric(12, 2), default=0, nullable=False)
    recebido = db.Column(db.Numeric(12, 2))  # PDV dinheiro: valor entregue (troco)
    observacoes = db.Column(db.Text, default="")
    criada_em = db.Column(db.DateTime, default=agora_utc, index=True)
    confirmada_em = db.Column(db.DateTime)
    cancelada_em = db.Column(db.DateTime)
    cliente = db.relationship("Cliente")
    vendedor = db.relationship("Usuario")
    itens = db.relationship("VendaItem", cascade="all, delete-orphan", order_by="VendaItem.id", back_populates="venda")
    lancamentos = db.relationship("Lancamento", back_populates="venda", order_by="Lancamento.vencimento")
    notas = db.relationship("NotaFiscal", back_populates="venda", order_by="NotaFiscal.id")
    __table_args__ = (db.UniqueConstraint("empresa_id", "numero"),)

    @property
    def subtotal(self):
        from decimal import Decimal
        return sum((Decimal(i.preco) * Decimal(i.quantidade) for i in self.itens), Decimal(0))


class VendaItem(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    venda_id = db.Column(db.Integer, db.ForeignKey("venda.id"), nullable=False, index=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False)
    quantidade = db.Column(db.Numeric(14, 3), nullable=False)
    preco = db.Column(db.Numeric(12, 2), nullable=False)
    custo_unitario = db.Column(db.Numeric(14, 4))  # custo médio na hora da venda (lucro)
    venda = db.relationship("Venda", back_populates="itens")
    produto = db.relationship("Produto")


class Compra(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.Integer, nullable=False)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"), nullable=False, index=True)
    status = db.Column(db.String(10), default="rascunho", nullable=False)  # rascunho | enviada | recebida | cancelada
    criada_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    recebida_em = db.Column(db.DateTime)
    previsao = db.Column(db.Date)
    condicao = db.Column(db.String(60), default="")  # "28" ou "30/60/90" (vazio = à vista)
    frete = db.Column(db.Numeric(12, 2), default=0, nullable=False)
    nota = db.Column(db.String(60), default="")
    chave_nfe = db.Column(db.String(44), default="")
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), index=True)  # toda compra é de uma OS
    observacoes = db.Column(db.Text, default="")
    autor = db.Column(db.String(120), default="")
    # portal do fornecedor: link sem login para confirmar o prazo e mandar nota e certificados
    token = db.Column(db.String(48), unique=True)
    aberto_em = db.Column(db.DateTime)  # primeira vez que o fornecedor abriu o link
    prazo_confirmado = db.Column(db.Date)  # data de entrega que o fornecedor confirmou
    confirmado_em = db.Column(db.DateTime)
    fornecedor_obs = db.Column(db.String(500), default="")
    fornecedor = db.relationship("Fornecedor")
    os = db.relationship("OrdemServico")
    itens = db.relationship("CompraItem", cascade="all, delete-orphan", order_by="CompraItem.id", back_populates="compra")
    __table_args__ = (db.UniqueConstraint("empresa_id", "numero"),)


class CompraItem(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    compra_id = db.Column(db.Integer, db.ForeignKey("compra.id"), nullable=False, index=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False)
    quantidade = db.Column(db.Numeric(14, 3), nullable=False)
    preco = db.Column(db.Numeric(14, 4), nullable=False)
    ipi_pct = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    st_pct = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    recebido = db.Column(db.Numeric(14, 3))
    compra = db.relationship("Compra", back_populates="itens")
    produto = db.relationship("Produto")


class Lancamento(DaEmpresa, db.Model):
    """Conta a pagar ou a receber."""
    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(7), nullable=False)  # receber | pagar
    descricao = db.Column(db.String(160), default="")
    categoria = db.Column(db.String(40), default="")
    valor = db.Column(db.Numeric(12, 2), nullable=False)
    vencimento = db.Column(db.Date, nullable=False, index=True)
    pago_em = db.Column(db.Date, index=True)
    valor_pago = db.Column(db.Numeric(12, 2))
    forma = db.Column(db.String(15), default="")
    parcela = db.Column(db.String(10), default="")
    venda_id = db.Column(db.Integer, db.ForeignKey("venda.id"), index=True)
    compra_id = db.Column(db.Integer, db.ForeignKey("compra.id"), index=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), index=True)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"), index=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), index=True)  # faturamento da OS
    observacao = db.Column(db.String(300), default="")
    documento = db.Column(db.String(60), default="")  # nº da nota ou do boleto
    data_emissao = db.Column(db.Date)  # emissão da nota fiscal
    # cobrança pelo Asaas (boleto/PIX com baixa automática)
    cobranca_id = db.Column(db.String(40), default="")
    cobranca_url = db.Column(db.String(300), default="")  # página de pagamento (boleto ou PIX)
    boleto_url = db.Column(db.String(300), default="")
    cobranca_status = db.Column(db.String(30), default="")
    documento_conta_id = db.Column(db.Integer, db.ForeignKey("documento_conta.id", ondelete="SET NULL"), index=True)
    criado_em = db.Column(db.DateTime, default=agora_utc)
    venda = db.relationship("Venda", back_populates="lancamentos")
    compra = db.relationship("Compra")
    cliente = db.relationship("Cliente")
    fornecedor = db.relationship("Fornecedor")
    os = db.relationship("OrdemServico", back_populates="faturas")


class ConfigFiscal(DaEmpresa, db.Model):
    """Dados do emitente, numeração e certificado A1 da empresa (uma linha por empresa)."""
    id = db.Column(db.Integer, primary_key=True)
    razao_social = db.Column(db.String(60), default="")
    nome_fantasia = db.Column(db.String(60), default="")
    cnpj = db.Column(db.String(14), default="")
    ie = db.Column(db.String(14), default="")
    crt = db.Column(db.String(1), default="1")  # 1 Simples | 2 Simples excesso de sublimite | 3 regime normal
    logradouro = db.Column(db.String(60), default="")
    numero = db.Column(db.String(60), default="")
    complemento = db.Column(db.String(60), default="")
    bairro = db.Column(db.String(60), default="")
    municipio = db.Column(db.String(60), default="")
    cod_municipio = db.Column(db.String(7), default="")
    uf = db.Column(db.String(2), default="")
    cep = db.Column(db.String(8), default="")
    telefone = db.Column(db.String(14), default="")
    ambiente = db.Column(db.Integer, default=2, nullable=False)  # 1 produção | 2 homologação
    serie = db.Column(db.Integer, default=1, nullable=False)
    proximo_1 = db.Column(db.Integer, default=1, nullable=False)  # próximo número em produção
    proximo_2 = db.Column(db.Integer, default=1, nullable=False)  # próximo número em homologação
    natureza = db.Column(db.String(60), default="Venda de mercadoria")
    icms_interno = db.Column(db.Numeric(5, 2))  # alíquota interna do estado (regime normal)
    info = db.Column(db.Text, default="")  # informações complementares de toda nota
    rt_cnpj = db.Column(db.String(14), default="")
    rt_contato = db.Column(db.String(60), default="")
    rt_email = db.Column(db.String(60), default="")
    rt_fone = db.Column(db.String(14), default="")
    certificado = db.Column(db.LargeBinary)  # arquivo .pfx
    certificado_senha = db.Column(db.Text, default="")  # cifrada com a SECRET_KEY
    certificado_titular = db.Column(db.String(300), default="")
    certificado_validade = db.Column(db.DateTime)
    # NFC-e (modelo 65, cupom do PDV): série e numeração próprias e o CSC de cada ambiente (pego no site da SEFAZ)
    nfce_serie = db.Column(db.Integer, default=1, nullable=False)
    nfce_proximo_1 = db.Column(db.Integer, default=1, nullable=False)
    nfce_proximo_2 = db.Column(db.Integer, default=1, nullable=False)
    csc_id_1 = db.Column(db.String(6), default="")  # identificador do CSC (ex.: 000001) em produção
    csc_1 = db.Column(db.Text, default="")  # o código, cifrado com a SECRET_KEY
    csc_id_2 = db.Column(db.String(6), default="")  # em homologação
    csc_2 = db.Column(db.Text, default="")
    # NFS-e (padrão nacional, Sefin Nacional): ambiente, série e numeração da DPS e o serviço padrão
    nfse_ambiente = db.Column(db.Integer, default=2, nullable=False, server_default="2")  # 1 produção | 2 produção restrita
    nfse_serie = db.Column(db.String(5), default="1")
    nfse_proximo_1 = db.Column(db.Integer, default=1, nullable=False, server_default="1")
    nfse_proximo_2 = db.Column(db.Integer, default=1, nullable=False, server_default="1")
    nfse_ctribnac = db.Column(db.String(6), default="")  # código de tributação nacional (item da LC 116, 6 dígitos)
    nfse_ctribmun = db.Column(db.String(3), default="")  # código de tributação municipal (opcional)
    nfse_aliquota = db.Column(db.Numeric(5, 2))  # alíquota do ISS (vazio = a do município)
    nfse_ptottrib_sn = db.Column(db.Numeric(5, 2))  # Simples: % aproximado de tributos (opcional)
    nfse_descricao = db.Column(db.Text, default="")  # texto padrão da descrição do serviço
    # contingência offline da NFC-e: automática quando a SEFAZ não responde, ou ligada à mão (SEFAZ fora do ar)
    nfce_contingencia_auto = db.Column(db.Boolean, default=True, nullable=False)
    nfce_offline = db.Column(db.Boolean, default=False, nullable=False)
    nfce_offline_desde = db.Column(db.DateTime)
    nfce_offline_motivo = db.Column(db.String(256), default="")
    # notas de fornecedores na SEFAZ (distribuição DF-e): último NSU lido e quando pode consultar de novo
    dfe_ult_nsu = db.Column(db.String(15), default="0", nullable=False)
    dfe_consulta_em = db.Column(db.DateTime)
    dfe_espera_ate = db.Column(db.DateTime)
    __table_args__ = (db.UniqueConstraint("empresa_id"),)


class PerfilFiscal(DaEmpresa, db.Model):
    """Regra fiscal: CFOP e tributação dos produtos que a usam."""
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(60), nullable=False)
    padrao = db.Column(db.Boolean, default=False, nullable=False)
    cfop_estadual = db.Column(db.String(4), default="5102", nullable=False)
    cfop_interestadual = db.Column(db.String(4), default="6102", nullable=False)
    icms_situacao = db.Column(db.String(3), default="102", nullable=False)  # CSOSN (Simples) ou CST
    icms_aliquota = db.Column(db.Numeric(5, 2))  # vazio = a interna da empresa ou a interestadual
    credito_sn = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    ipi_cst = db.Column(db.String(2), default="", nullable=False)
    ipi_aliquota = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    ipi_enquadramento = db.Column(db.String(3), default="999", nullable=False)
    pis_cst = db.Column(db.String(2), default="99", nullable=False)
    pis_aliquota = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    cofins_cst = db.Column(db.String(2), default="99", nullable=False)
    cofins_aliquota = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    info_adicional = db.Column(db.String(500), default="")


class NotaFiscal(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    venda_id = db.Column(db.Integer, db.ForeignKey("venda.id"), index=True)
    modelo = db.Column(db.Integer, default=55, nullable=False)  # 55 NF-e | 65 NFC-e
    contingencia = db.Column(db.Boolean, default=False, nullable=False)  # NFC-e emitida offline (tpEmis 9)
    justificativa = db.Column(db.String(256), default="")  # da contingência
    # a nota que ficou sem resposta e foi trocada por uma em contingência: depois ela é cancelada (se a SEFAZ a
    # recebeu) ou o número é inutilizado (se não recebeu)
    substituida_por_id = db.Column(db.Integer, db.ForeignKey("nota_fiscal.id"))
    ambiente = db.Column(db.Integer, nullable=False)
    serie = db.Column(db.Integer, nullable=False)
    numero = db.Column(db.Integer, nullable=False)
    chave = db.Column(db.String(44), default="", index=True)
    status = db.Column(db.String(12), default="processando", nullable=False)
    cstat = db.Column(db.String(4), default="")
    motivo = db.Column(db.String(500), default="")
    protocolo = db.Column(db.String(20), default="")
    xml = db.Column(db.Text, default="")
    valor = db.Column(db.Numeric(12, 2), default=0, nullable=False)
    destinatario = db.Column(db.String(160), default="")
    provedor = db.Column(db.String(20), default="")
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc, nullable=False, index=True)
    autorizada_em = db.Column(db.DateTime)
    cancelada_em = db.Column(db.DateTime)
    venda = db.relationship("Venda", back_populates="notas")
    substituta = db.relationship("NotaFiscal", remote_side=[id], foreign_keys=[substituida_por_id])
    eventos = db.relationship("NotaEvento", cascade="all, delete-orphan", order_by="NotaEvento.id",
                              back_populates="nota")
    __table_args__ = (db.UniqueConstraint("empresa_id", "modelo", "ambiente", "serie", "numero"),)

    @property
    def nome(self):
        return "NFC-e" if self.modelo == 65 else "NF-e"


class NotaEvento(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nota_id = db.Column(db.Integer, db.ForeignKey("nota_fiscal.id"), index=True)  # vazio = inutilização
    tipo = db.Column(db.String(15), nullable=False)  # cancelamento | correcao | inutilizacao
    modelo = db.Column(db.Integer, default=55, nullable=False)  # da inutilização (55 ou 65)
    sequencia = db.Column(db.Integer, default=1, nullable=False)
    texto = db.Column(db.String(1000), default="")
    ok = db.Column(db.Boolean, default=False, nullable=False)
    cstat = db.Column(db.String(4), default="")
    motivo = db.Column(db.String(500), default="")
    protocolo = db.Column(db.String(20), default="")
    xml = db.Column(db.Text, default="")
    quando = db.Column(db.DateTime, default=agora_utc, nullable=False)
    autor = db.Column(db.String(120), default="")
    nota = db.relationship("NotaFiscal", back_populates="eventos")


# ---------- produção e almoxarifado ----------
class OrdemServico(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.Integer, nullable=False)
    descricao = db.Column(db.String(300), nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"))
    responsavel = db.Column(db.String(120), default="")
    status = db.Column(db.String(10), default="aberta", nullable=False)  # aberta | encerrada | cancelada
    interna = db.Column(db.Boolean, default=False, nullable=False)  # manutenção / reposição do almoxarifado
    previsao = db.Column(db.Date)
    observacoes = db.Column(db.Text, default="")
    aberta_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    encerrada_em = db.Column(db.DateTime)
    autor = db.Column(db.String(120), default="")
    # orçamento: o preço combinado com o cliente e a margem desejada (vazios = ainda não definidos)
    valor_venda = db.Column(db.Numeric(14, 2))
    margem_desejada = db.Column(db.Numeric(6, 2))  # % sobre a venda, só para o preço sugerido
    # proposta para o cliente (PDF): textos livres, todos editáveis
    proposta_escopo = db.Column(db.Text, default="")
    proposta_prazo = db.Column(db.String(120), default="")
    proposta_pagamento = db.Column(db.String(200), default="")
    proposta_validade = db.Column(db.Integer)  # dias
    proposta_garantia = db.Column(db.String(200), default="")
    proposta_obs = db.Column(db.Text, default="")
    proposta_emitida_em = db.Column(db.DateTime)
    # aceite pelo link: o cliente abre, baixa o PDF e aprova ou recusa (fica registrado quem, quando e de onde)
    proposta_token = db.Column(db.String(48), unique=True)
    proposta_enviada_em = db.Column(db.DateTime)
    proposta_aberta_em = db.Column(db.DateTime)
    proposta_valor = db.Column(db.Numeric(14, 2))  # o valor que foi no link (o cliente aprova este)
    proposta_resposta = db.Column(db.String(10), default="")  # "" | aceita | recusada
    proposta_resposta_em = db.Column(db.DateTime)
    proposta_resposta_nome = db.Column(db.String(120), default="")
    proposta_resposta_doc = db.Column(db.String(40), default="")  # CPF ou cargo de quem aprovou
    proposta_resposta_obs = db.Column(db.Text, default="")
    proposta_resposta_ip = db.Column(db.String(45), default="")
    local_obra = db.Column(db.String(300), default="")  # endereço da obra (vazio = o do cliente)
    # acompanhamento pelo cliente (link sem login) e entrega assinada na tela
    acomp_token = db.Column(db.String(48), unique=True)
    databook_cliente = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())  # data book no portal do cliente
    importada = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())  # veio do histórico
    peso_historico = db.Column(db.Numeric(12, 1))  # kg de aço da OS importada (sem saídas de material no sistema)
    garantia_meses = db.Column(db.Integer)  # vazio = a garantia padrão da empresa
    acomp_etapa = db.Column(db.String(20), default="")  # etapa mostrada ao cliente (ver services/portal.py)
    acomp_aberto_em = db.Column(db.DateTime)  # última vez que o cliente abriu o link
    entrega_em = db.Column(db.DateTime)
    entrega_nome = db.Column(db.String(120), default="")
    entrega_doc = db.Column(db.String(40), default="")
    entrega_obs = db.Column(db.Text, default="")
    entrega_ip = db.Column(db.String(45), default="")
    entrega_assinatura = db.deferred(db.Column(db.LargeBinary))  # PNG da assinatura
    cliente = db.relationship("Cliente")
    eventos = db.relationship("OSEvento", cascade="all, delete-orphan", order_by="OSEvento.id")
    orcamento = db.relationship("OSOrcamentoItem", cascade="all, delete-orphan",
                                order_by="(OSOrcamentoItem.grupo, OSOrcamentoItem.id)")
    taxas = db.relationship("OSTaxa", cascade="all, delete-orphan", order_by="OSTaxa.id")
    anexos = db.relationship("OSAnexo", cascade="all, delete-orphan", order_by="OSAnexo.id.desc()")
    custos = db.relationship("OSCusto", cascade="all, delete-orphan", order_by="(OSCusto.data, OSCusto.id)")
    faturas = db.relationship("Lancamento", back_populates="os",
                              order_by="(Lancamento.vencimento, Lancamento.id)")
    __table_args__ = (db.UniqueConstraint("empresa_id", "numero"),)

    @property
    def rotulo(self):
        return f"OS {self.numero} · {self.descricao}"


class OSEvento(DaEmpresa, db.Model):
    """Diário de bordo da OS."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    quando = db.Column(db.DateTime, default=agora_utc, nullable=False)
    tipo = db.Column(db.String(15), nullable=False)
    texto = db.Column(db.String(500), default="")
    visivel_cliente = db.Column(db.Boolean, default=False, nullable=False)  # aparece no acompanhamento do cliente
    autor = db.Column(db.String(120), default="")


class OSAnexo(DaEmpresa, db.Model):
    """Arquivo da OS (foto, desenho, PDF). Fica no banco: o disco do servidor é apagado a cada publicação."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    nome = db.Column(db.String(160), nullable=False)
    mime = db.Column(db.String(100), nullable=False)
    tamanho = db.Column(db.Integer, nullable=False)  # bytes
    descricao = db.Column(db.String(200), default="")
    conteudo = db.deferred(db.Column(db.LargeBinary, nullable=False))  # só carrega quando baixa
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    visivel_cliente = db.Column(db.Boolean, default=False, nullable=False)  # aparece no acompanhamento do cliente
    rdo_id = db.Column(db.Integer, db.ForeignKey("relatorio_obra.id", ondelete="SET NULL"), index=True)  # foto do RDO

    @property
    def imagem(self):
        return self.mime.startswith("image/") and self.mime != "image/heic"


class OSOrcamentoItem(DaEmpresa, db.Model):
    """Linha do orçamento da OS: quanto se espera gastar (material, mão de obra, terceiros, outros)."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    grupo = db.Column(db.String(12), nullable=False)  # material | mao_de_obra | terceiros | outros
    descricao = db.Column(db.String(200), nullable=False)
    unidade = db.Column(db.String(6), default="")
    quantidade = db.Column(db.Numeric(14, 3), nullable=False)  # horas, na mão de obra
    valor_unitario = db.Column(db.Numeric(14, 4), nullable=False)  # valor da hora, na mão de obra
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"))  # material do cadastro (opcional)
    produto = db.relationship("Produto")


class OSProjeto(DaEmpresa, db.Model):
    """Leitura do projeto do cliente (desenho em PDF ou foto) pela IA: a lista de materiais da obra."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    anexo_id = db.Column(db.Integer, db.ForeignKey("os_anexo.id"))  # o arquivo lido (fica nos anexos da OS)
    nome = db.Column(db.String(160), default="")
    resumo = db.Column(db.Text, default="")  # o que a IA entendeu da obra (tipo, dimensões, acabamento)
    duvidas = db.Column(db.Text, default="")  # o que não deu para ler com certeza (uma por linha)
    ia_situacao = db.Column(db.String(300), default="")
    ia_inicio = db.Column(db.DateTime)
    lido_em = db.Column(db.DateTime)
    autor = db.Column(db.String(120), default="")
    os = db.relationship("OrdemServico")
    anexo = db.relationship("OSAnexo")
    itens = db.relationship("OSProjetoItem", cascade="all, delete-orphan", order_by="OSProjetoItem.ordem")


class OSProjetoItem(DaEmpresa, db.Model):
    """Material do projeto: posição (marca do desenho), peças e medidas, ligado ou não a um produto do cadastro."""
    id = db.Column(db.Integer, primary_key=True)
    projeto_id = db.Column(db.Integer, db.ForeignKey("os_projeto.id"), nullable=False, index=True)
    ordem = db.Column(db.Integer, nullable=False)
    posicao = db.Column(db.String(30), default="")  # marca no desenho (P1, V2, CH-3)
    descricao = db.Column(db.String(300), nullable=False)
    especificacao = db.Column(db.String(200), default="")
    quantidade = db.Column(db.Numeric(14, 3))  # peças (com medida) ou quantidade na unidade
    unidade = db.Column(db.String(12), default="")
    comprimento_mm = db.Column(db.Numeric(10, 1))
    largura_mm = db.Column(db.Numeric(10, 1))
    peso_kg = db.Column(db.Numeric(12, 3))  # peso total da linha que o desenho informa (ou a IA estimou)
    etapa = db.Column(db.String(12), default="")
    observacao = db.Column(db.String(300), default="")
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"))
    status = db.Column(db.String(12), default="pendente", nullable=False)  # ligado | pendente | ignorado
    como = db.Column(db.String(20), default="")  # regra | ia | manual
    produto = db.relationship("Produto")


class OSTaxa(DaEmpresa, db.Model):
    """Taxa do orçamento, toda editável: nome, % e se incide sobre o custo ou sobre o valor de venda."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    nome = db.Column(db.String(80), nullable=False)
    percentual = db.Column(db.Numeric(7, 3), nullable=False)
    base = db.Column(db.String(5), default="venda", nullable=False)  # custo | venda


class OSCusto(DaEmpresa, db.Model):
    """Custo realizado lançado na OS: horas trabalhadas, serviço de terceiro, outros (o material vem do estoque)."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    grupo = db.Column(db.String(12), nullable=False)  # mao_de_obra | terceiros | outros | material (fora do estoque)
    data = db.Column(db.Date, nullable=False)
    descricao = db.Column(db.String(200), nullable=False)
    colaborador = db.Column(db.String(120), default="")
    quantidade = db.Column(db.Numeric(14, 3), nullable=False)  # horas, na mão de obra
    valor_unitario = db.Column(db.Numeric(14, 4), nullable=False)
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)


class Colaborador(DaEmpresa, db.Model):
    """Quem retira material no almoxarifado (não precisa ter usuário no sistema)."""
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(120), nullable=False)
    setor = db.Column(db.String(60), default="")
    valor_hora = db.Column(db.Numeric(10, 2))  # custo da hora, para o apontamento (vazio = ainda não definido)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuario.id", ondelete="SET NULL"))  # para avisar no celular dele
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    na_producao = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())  # conta na capacidade
    admitido_em = db.Column(db.Date)  # base das férias
    sinete = db.Column(db.String(20), default="")  # marca do soldador (identifica quem soldou a junta)
    __table_args__ = (db.UniqueConstraint("empresa_id", "nome"),)


class ReservaMaterial(DaEmpresa, db.Model):
    """Saldo de um produto separado para uma OS: as outras OS não conseguem retirar. Uma linha por OS e produto,
    com o que ainda está reservado (a retirada para a própria OS vai consumindo)."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False, index=True)
    quantidade = db.Column(db.Numeric(14, 3), nullable=False)
    criada_em = db.Column(db.DateTime, default=agora_utc)
    autor = db.Column(db.String(120), default="")
    produto = db.relationship("Produto")
    os = db.relationship("OrdemServico")
    __table_args__ = (db.UniqueConstraint("empresa_id", "os_id", "produto_id"),)


class Retalho(DaEmpresa, db.Model):
    """Sobra de barra ou chapa que voltou para a prateleira (já faz parte do saldo do produto)."""
    id = db.Column(db.Integer, primary_key=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False, index=True)
    comprimento = db.Column(db.Numeric(10, 3), nullable=False)  # m
    largura = db.Column(db.Numeric(10, 3))  # m (chapa)
    quantidade = db.Column(db.Numeric(14, 3), nullable=False)  # na unidade do estoque (m, m² ou kg)
    localizacao = db.Column(db.String(60), default="")
    status = db.Column(db.String(10), default="disponivel", nullable=False)  # disponivel | usado
    os_origem_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"))
    usado_os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"))
    criado_em = db.Column(db.DateTime, default=agora_utc)
    usado_em = db.Column(db.DateTime)
    autor = db.Column(db.String(120), default="")
    produto = db.relationship("Produto")

    @property
    def medida(self):
        from erp.util import qtd
        return f"{qtd(self.comprimento)} m" + (f" × {qtd(self.largura)} m" if self.largura else "")


class ProdutoApelido(DaEmpresa, db.Model):
    """Como o fornecedor chama o produto (código e descrição da nota) e quanto 1 unidade dele vale na nossa."""
    id = db.Column(db.Integer, primary_key=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False, index=True)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"), index=True)
    codigo = db.Column(db.String(60), default="")  # cProd do fornecedor
    descricao = db.Column(db.String(200), default="")  # xProd como veio
    texto = db.Column(db.String(200), default="", index=True)  # xProd normalizado (para achar)
    unidade = db.Column(db.String(6), default="")  # unidade do fornecedor
    fator = db.Column(db.Numeric(16, 6), default=1, nullable=False)  # 1 unidade dele = fator unidades nossas
    origem = db.Column(db.String(8), default="manual")  # manual | xml | ia
    criado_em = db.Column(db.DateTime, default=agora_utc)
    produto = db.relationship("Produto", back_populates="apelidos")
    fornecedor = db.relationship("Fornecedor")


# ---------- cotação de compra ----------
class Cotacao(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.Integer, nullable=False)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    status = db.Column(db.String(10), default="aberta", nullable=False)  # aberta | fechada | cancelada
    observacoes = db.Column(db.Text, default="")
    analise = db.Column(db.Text, default="")  # comentário da IA sobre os preços
    lista_nome = db.Column(db.String(160), default="")  # arquivo da lista do cliente lido pela IA
    lista_obs = db.Column(db.Text, default="")  # observações gerais que a IA tirou da lista
    precos_web_em = db.Column(db.DateTime)  # última pesquisa de preços na internet
    ia_situacao = db.Column(db.String(300), default="")  # "lendo a lista" / "pesquisando preços" / "erro: ..."
    ia_inicio = db.Column(db.DateTime)  # quando a IA começou o trabalho em andamento
    criada_em = db.Column(db.DateTime, default=agora_utc)
    autor = db.Column(db.String(120), default="")
    os = db.relationship("OrdemServico")
    itens = db.relationship("CotacaoItem", cascade="all, delete-orphan", order_by="CotacaoItem.id")
    fornecedores = db.relationship("CotacaoFornecedor", cascade="all, delete-orphan",
                                   order_by="CotacaoFornecedor.id")
    linhas = db.relationship("CotacaoLinha", cascade="all, delete-orphan", order_by="CotacaoLinha.ordem")
    __table_args__ = (db.UniqueConstraint("empresa_id", "numero"),)


class CotacaoItem(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("cotacao.id"), nullable=False, index=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False)
    quantidade = db.Column(db.Numeric(14, 3), nullable=False)
    escolhido_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"))  # vazio = o menor preço
    etapa = db.Column(db.String(12), default="", nullable=False)  # estrutura | fixacao | acabamento | consumivel | outro
    urgente = db.Column(db.Boolean, default=False, nullable=False)  # a lista do cliente marca como urgente
    produto = db.relationship("Produto")
    precos = db.relationship("CotacaoPreco", cascade="all, delete-orphan")
    referencias = db.relationship("CotacaoReferencia", cascade="all, delete-orphan",
                                  order_by="CotacaoReferencia.preco")


class CotacaoLinha(DaEmpresa, db.Model):
    """Linha da lista do cliente como a IA leu (PDF, foto, planilha), ligada ou não a um produto do cadastro."""
    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("cotacao.id"), nullable=False, index=True)
    ordem = db.Column(db.Integer, nullable=False)
    descricao = db.Column(db.String(300), nullable=False)
    quantidade = db.Column(db.Numeric(14, 3))
    unidade = db.Column(db.String(12), default="")
    especificacao = db.Column(db.String(200), default="")
    etapa = db.Column(db.String(12), default="")
    urgente = db.Column(db.Boolean, default=False, nullable=False)
    observacao = db.Column(db.String(300), default="")
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"))
    item_id = db.Column(db.Integer, db.ForeignKey("cotacao_item.id"))
    status = db.Column(db.String(12), default="pendente", nullable=False)  # incluido | pendente | ignorado
    como = db.Column(db.String(20), default="")  # como foi ligado: regra | ia | manual
    produto = db.relationship("Produto")


class CotacaoReferencia(DaEmpresa, db.Model):
    """Preço achado na internet pela IA para um item da cotação: referência, não cotação oficial."""
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("cotacao_item.id"), nullable=False, index=True)
    loja = db.Column(db.String(120), nullable=False)
    url = db.Column(db.String(500), default="")
    preco = db.Column(db.Numeric(14, 4), nullable=False)  # por unidade do nosso estoque
    original = db.Column(db.String(200), default="")  # como a loja anuncia (ex.: R$ 89,90 a barra de 6 m)
    observacao = db.Column(db.String(300), default="")
    pesquisado_em = db.Column(db.DateTime, default=agora_utc)


class CotacaoFornecedor(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cotacao_id = db.Column(db.Integer, db.ForeignKey("cotacao.id"), nullable=False, index=True)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"), nullable=False)
    frete = db.Column(db.Numeric(12, 2), default=0, nullable=False)
    condicao = db.Column(db.String(60), default="")
    prazo_entrega = db.Column(db.Integer)  # dias
    compra_id = db.Column(db.Integer, db.ForeignKey("compra.id"))  # pedido gerado
    # pedido de preço pelo link: o fornecedor abre, digita os preços ou envia o orçamento dele (a IA lê)
    token = db.Column(db.String(48), unique=True)  # parte secreta do link (vazio = link ainda não gerado)
    pedido_em = db.Column(db.DateTime)  # quando o link foi enviado (WhatsApp/e-mail)
    aberto_em = db.Column(db.DateTime)  # primeira vez que o fornecedor abriu o link
    respondido_em = db.Column(db.DateTime)
    validade = db.Column(db.Integer)  # dias de validade da proposta do fornecedor
    resposta_obs = db.Column(db.Text, default="")  # observações do fornecedor
    resposta_anexo_id = db.Column(db.Integer, db.ForeignKey("os_anexo.id"))  # orçamento enviado pelo fornecedor
    fornecedor = db.relationship("Fornecedor")
    compra = db.relationship("Compra")
    resposta_anexo = db.relationship("OSAnexo")


class CotacaoPreco(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("cotacao_item.id"), nullable=False, index=True)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"), nullable=False)
    preco = db.Column(db.Numeric(14, 4), nullable=False)  # por unidade do nosso estoque
    ipi_pct = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    origem = db.Column(db.String(12), default="")  # "" digitado aqui | fornecedor (pelo link) | ia (lido do orçamento)
    obs = db.Column(db.String(300), default="")  # como o fornecedor cotou (ex.: R$ 90,00 a barra de 6 m)


# ---------- modo campo (sem internet) ----------
class LancamentoCampo(DaEmpresa, db.Model):
    """Lançamento feito no celular sem internet e enviado depois. A chave (gerada no aparelho) impede lançar duas
    vezes quando o envio é repetido."""
    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(40), nullable=False)
    tipo = db.Column(db.String(12), nullable=False)  # apontamento | retirada | devolucao
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuario.id"))
    feito_em = db.Column(db.DateTime)  # quando foi lançado no aparelho
    recebido_em = db.Column(db.DateTime, default=agora_utc)
    situacao = db.Column(db.String(10), nullable=False)  # ok | recusado
    mensagem = db.Column(db.String(300), default="")
    __table_args__ = (db.UniqueConstraint("empresa_id", "chave"),)


# ---------- notificações no celular (Web Push) ----------
class PushInscricao(DaEmpresa, db.Model):
    """Um aparelho (celular, computador) que aceitou receber notificações de um usuário."""
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuario.id"), nullable=False, index=True)
    endpoint = db.Column(db.String(600), nullable=False, unique=True)  # endereço do serviço de push do navegador
    p256dh = db.Column(db.String(120), nullable=False)  # chave pública do aparelho
    auth = db.Column(db.String(40), nullable=False)
    aparelho = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    ultimo_envio = db.Column(db.DateTime)
    falhas = db.Column(db.Integer, default=0, nullable=False)
    usuario = db.relationship("Usuario")


class AvisoEnviado(DaEmpresa, db.Model):
    """Aviso de rotina já mandado (ex.: OS atrasadas do dia), para não repetir a cada hora."""
    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(120), nullable=False)
    enviado_em = db.Column(db.DateTime, default=agora_utc)
    __table_args__ = (db.UniqueConstraint("empresa_id", "chave"),)


# ---------- notas de fornecedores (XML) ----------
class NotaEntrada(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(44), nullable=False)
    numero = db.Column(db.Integer)
    serie = db.Column(db.Integer)
    emissao = db.Column(db.Date)
    emitente_cnpj = db.Column(db.String(14), default="")
    emitente_nome = db.Column(db.String(160), default="")
    valor = db.Column(db.Numeric(14, 2), default=0, nullable=False)
    xml = db.Column(db.Text, default="")  # nfeProc completo (vazio enquanto só há o resumo da SEFAZ)
    status = db.Column(db.String(10), default="pendente", nullable=False)  # resumo|pendente|lancada|ignorada|cancelada
    origem = db.Column(db.String(8), default="upload")  # upload | sefaz
    nsu = db.Column(db.String(15), default="")
    manifestada = db.Column(db.Boolean, default=False, nullable=False)  # ciência da operação enviada
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"))
    compra_id = db.Column(db.Integer, db.ForeignKey("compra.id"))
    criada_em = db.Column(db.DateTime, default=agora_utc)
    lancada_em = db.Column(db.DateTime)
    autor = db.Column(db.String(120), default="")
    fornecedor = db.relationship("Fornecedor")
    compra = db.relationship("Compra")
    __table_args__ = (db.UniqueConstraint("empresa_id", "chave"),)


# ---------- banco e saneamento ----------
class ContaBancaria(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(80), nullable=False)
    banco = db.Column(db.String(40), default="")
    agencia = db.Column(db.String(10), default="")
    conta = db.Column(db.String(20), default="")
    saldo = db.Column(db.Numeric(14, 2))  # do último extrato
    saldo_em = db.Column(db.Date)
    ativa = db.Column(db.Boolean, default=True, nullable=False)
    # banco conectado pela Pluggy (Open Finance): o extrato entra sozinho
    pluggy_item_id = db.Column(db.String(64), default="")
    pluggy_conta_id = db.Column(db.String(64), default="", index=True)
    pluggy_status = db.Column(db.String(40), default="")
    ultima_sync = db.Column(db.DateTime)


class PluggyConfig(DaEmpresa, db.Model):
    """Chaves da Pluggy (dashboard.pluggy.ai) desta empresa."""
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.String(64), default="")
    client_secret = db.Column(db.Text, default="")  # cifrado com a SECRET_KEY
    sandbox = db.Column(db.Boolean, default=False, nullable=False)  # mostrar o banco de teste "Pluggy Bank"
    ultimo_erro = db.Column(db.String(500), default="")
    __table_args__ = (db.UniqueConstraint("empresa_id"),)


class ExtratoLinha(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    conta_id = db.Column(db.Integer, db.ForeignKey("conta_bancaria.id"), nullable=False, index=True)
    fitid = db.Column(db.String(80), nullable=False)  # identificador do banco (não importa duas vezes)
    data = db.Column(db.Date, nullable=False, index=True)
    valor = db.Column(db.Numeric(14, 2), nullable=False)  # + entrou, - saiu
    descricao = db.Column(db.String(300), default="")
    documento = db.Column(db.String(60), default="")
    status = db.Column(db.String(10), default="pendente", nullable=False)  # pendente | conciliada | ignorada
    lancamento_id = db.Column(db.Integer, db.ForeignKey("lancamento.id"), index=True)
    outros_ids = db.Column(db.String(200), default="")  # outros títulos pagos pelo mesmo movimento
    automatica = db.Column(db.Boolean, default=False, nullable=False)
    importada_em = db.Column(db.DateTime, default=agora_utc)
    conta = db.relationship("ContaBancaria")
    lancamento = db.relationship("Lancamento")
    __table_args__ = (db.UniqueConstraint("empresa_id", "conta_id", "fitid"),)


class LancamentoHistorico(DaEmpresa, db.Model):
    """Trilha de auditoria das correções do contas a pagar/receber (o título pode ter sido excluído)."""
    id = db.Column(db.Integer, primary_key=True)
    lancamento_id = db.Column(db.Integer, index=True)
    quando = db.Column(db.DateTime, default=agora_utc, nullable=False)
    autor = db.Column(db.String(120), default="")
    acao = db.Column(db.String(20), nullable=False)
    resumo = db.Column(db.String(300), default="")  # o título na hora (descrição, cliente, vencimento)
    antes = db.Column(db.String(120), default="")
    depois = db.Column(db.String(120), default="")
    motivo = db.Column(db.String(300), default="")


class AgendaConfig(DaEmpresa, db.Model):
    """Ligação com uma agenda do Google: as contas a pagar/receber viram eventos com aviso no celular."""
    id = db.Column(db.Integer, primary_key=True)
    ligada = db.Column(db.Boolean, default=False, nullable=False)
    credencial = db.Column(db.Text, default="")  # JSON da conta de serviço, cifrado com a SECRET_KEY
    conta_servico = db.Column(db.String(200), default="")  # e-mail da conta de serviço (para compartilhar a agenda)
    calendario_id = db.Column(db.String(200), default="")
    dias_antes = db.Column(db.Integer, default=3, nullable=False)
    pagar = db.Column(db.Boolean, default=True, nullable=False)
    receber = db.Column(db.Boolean, default=True, nullable=False)
    ultima_sync = db.Column(db.DateTime)
    ultimo_erro = db.Column(db.String(500), default="")
    __table_args__ = (db.UniqueConstraint("empresa_id"),)


class AgendaEvento(DaEmpresa, db.Model):
    """Evento criado na agenda para um título (sem chave estrangeira: o título pode ser excluído)."""
    id = db.Column(db.Integer, primary_key=True)
    lancamento_id = db.Column(db.Integer, nullable=False, index=True)
    evento_id = db.Column(db.String(200), nullable=False)
    assinatura = db.Column(db.String(64), default="")  # muda quando valor, data ou descrição mudam


class Sequencia(DaEmpresa, db.Model):
    """Próximo número de venda/compra de cada empresa."""
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(20), nullable=False)
    ultimo = db.Column(db.Integer, default=0, nullable=False)
    __table_args__ = (db.UniqueConstraint("empresa_id", "nome"),)


def proximo_numero(nome):
    from erp.tenant import empresa_atual_id
    s = Sequencia.query.filter_by(nome=nome).with_for_update().first()
    if not s:
        s = Sequencia(nome=nome, ultimo=0, empresa_id=empresa_atual_id())
        db.session.add(s)
    s.ultimo += 1
    db.session.flush()
    return s.ultimo


class CobrancaLembrete(DaEmpresa, db.Model):
    """Lembrete da régua de cobrança enviado (um por parcela e por dia da régua)."""
    id = db.Column(db.Integer, primary_key=True)
    lancamento_id = db.Column(db.Integer, db.ForeignKey("lancamento.id"), nullable=False, index=True)
    dias = db.Column(db.Integer, nullable=False)  # -3 = três dias antes do vencimento; 5 = cinco dias depois
    canal = db.Column(db.String(10), nullable=False)  # email | whatsapp
    para = db.Column(db.String(160), default="")
    autor = db.Column(db.String(120), default="")
    enviado_em = db.Column(db.DateTime, default=agora_utc)
    lancamento = db.relationship("Lancamento")
    __table_args__ = (db.UniqueConstraint("empresa_id", "lancamento_id", "dias"),)


class InspecaoItem(DaEmpresa, db.Model):
    """Item do checklist de qualidade da OS (corte, solda, dimensional, pintura, montagem...)."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    etapa = db.Column(db.String(40), nullable=False)
    item = db.Column(db.String(200), nullable=False)
    ordem = db.Column(db.Integer, default=0)
    resultado = db.Column(db.String(3), default="")  # ok | nc (não conforme) | na (não se aplica) | "" pendente
    medida = db.Column(db.String(60), default="")
    obs = db.Column(db.Text, default="")
    inspetor = db.Column(db.String(120), default="")
    quando = db.Column(db.DateTime)
    anexo_id = db.Column(db.Integer, db.ForeignKey("os_anexo.id", ondelete="SET NULL"))
    anexo = db.relationship("OSAnexo")


class EpiEntrega(DaEmpresa, db.Model):
    """EPI entregue ao colaborador (ficha de EPI, NR-6), com o CA e a assinatura de quem recebeu."""
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    item = db.Column(db.String(120), nullable=False)
    ca = db.Column(db.String(20), default="")  # Certificado de Aprovação do EPI
    quantidade = db.Column(db.Integer, default=1, nullable=False)
    entregue_em = db.Column(db.Date, nullable=False)
    troca_dias = db.Column(db.Integer)  # prazo para trocar (vazio = sem prazo)
    motivo = db.Column(db.String(30), default="entrega")  # entrega | troca | perda | dano
    entregue_por = db.Column(db.String(120), default="")
    assinatura = db.deferred(db.Column(db.LargeBinary))  # PNG
    devolvido_em = db.Column(db.Date)
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")


class Treinamento(DaEmpresa, db.Model):
    """Treinamento do colaborador (NR-12, NR-35, NR-10...), com validade e o certificado."""
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    nome = db.Column(db.String(120), nullable=False)
    realizado_em = db.Column(db.Date, nullable=False)
    validade_meses = db.Column(db.Integer)  # vazio = não vence
    carga_horaria = db.Column(db.Integer)
    instituicao = db.Column(db.String(120), default="")
    arquivo_nome = db.Column(db.String(160), default="")
    arquivo_mime = db.Column(db.String(100), default="")
    arquivo = db.deferred(db.Column(db.LargeBinary))
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")


class ProcedimentoSolda(DaEmpresa, db.Model):
    """EPS (especificação do procedimento de soldagem / WPS): processo, norma, material, posições e consumível."""
    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(40), nullable=False)
    processo = db.Column(db.String(10), nullable=False)  # SMAW | GMAW | FCAW | GTAW | SAW
    norma = db.Column(db.String(60), default="")
    material = db.Column(db.String(120), default="")
    posicoes = db.Column(db.String(60), default="")
    espessura = db.Column(db.String(60), default="")
    consumivel = db.Column(db.String(120), default="")
    arquivo_nome = db.Column(db.String(160), default="")
    arquivo_mime = db.Column(db.String(100), default="")
    arquivo = db.deferred(db.Column(db.LargeBinary))
    ativo = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())
    criado_em = db.Column(db.DateTime, default=agora_utc)
    __table_args__ = (db.UniqueConstraint("empresa_id", "codigo"),)


class QualificacaoSoldador(DaEmpresa, db.Model):
    """RQS (registro de qualificação do soldador / WPQ). Vale enquanto o soldador usa o processo (continuidade:
    sem soldar no processo por `continuidade_meses`, perde) e, se houver, até a data limite do certificado."""
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    procedimento_id = db.Column(db.Integer, db.ForeignKey("procedimento_solda.id", ondelete="SET NULL"))
    numero = db.Column(db.String(40), default="")
    processo = db.Column(db.String(10), nullable=False)
    norma = db.Column(db.String(60), default="")
    posicoes = db.Column(db.String(60), default="")
    espessura = db.Column(db.String(60), default="")
    realizado_em = db.Column(db.Date, nullable=False)
    continuidade_meses = db.Column(db.Integer, default=6)  # vazio = não exige continuidade
    valido_ate = db.Column(db.Date)  # data limite do certificado (vazio = só a continuidade)
    entidade = db.Column(db.String(120), default="")  # inspetor / entidade que qualificou
    arquivo_nome = db.Column(db.String(160), default="")
    arquivo_mime = db.Column(db.String(100), default="")
    arquivo = db.deferred(db.Column(db.LargeBinary))
    ativa = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")
    procedimento = db.relationship("ProcedimentoSolda")


class ConsumivelSolda(DaEmpresa, db.Model):
    """Material do estoque que é consumível de solda (eletrodo, arame, vareta, fluxo), com a secagem exigida na estufa
    (eletrodo básico e fluxo): faixa de temperatura, tempo mínimo e por quantos dias a secagem vale."""
    id = db.Column(db.Integer, primary_key=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False, index=True)
    tipo = db.Column(db.String(10), nullable=False)  # eletrodo | arame | vareta | fluxo
    classe = db.Column(db.String(40), default="")  # ex.: AWS E7018, ER70S-6
    processo = db.Column(db.String(10), default="")  # SMAW, GMAW... (vazio = qualquer)
    secagem = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())
    secagem_min = db.Column(db.Integer)  # °C
    secagem_max = db.Column(db.Integer)  # °C
    secagem_horas = db.Column(db.Numeric(4, 1))
    validade_dias = db.Column(db.Integer, default=7)  # depois da secagem, vale por quantos dias (na estufa de manutenção)
    ativo = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())
    produto = db.relationship("Produto")
    __table_args__ = (db.UniqueConstraint("empresa_id", "produto_id"),)


class RegistroEstufa(DaEmpresa, db.Model):
    """Secagem ou conferência da estufa de manutenção de um consumível (por lote, quando houver)."""
    id = db.Column(db.Integer, primary_key=True)
    quando = db.Column(db.DateTime, nullable=False, index=True)  # UTC
    tipo = db.Column(db.String(10), nullable=False)  # secagem | manutencao
    consumivel_id = db.Column(db.Integer, db.ForeignKey("consumivel_solda.id"), nullable=False, index=True)
    lote_id = db.Column(db.Integer, db.ForeignKey("certificado_material.id", ondelete="SET NULL"), index=True)
    estufa = db.Column(db.String(60), default="")
    temperatura = db.Column(db.Integer, nullable=False)  # °C
    horas = db.Column(db.Numeric(4, 1))
    dentro_faixa = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())
    responsavel = db.Column(db.String(120), default="")
    obs = db.Column(db.String(300), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    consumivel = db.relationship("ConsumivelSolda")
    lote = db.relationship("CertificadoMaterial")


class SoldaOS(DaEmpresa, db.Model):
    """Quem soldou o quê na OS: junta ou peça, soldador (qualificação válida na data), processo e EPS."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    qualificacao_id = db.Column(db.Integer, db.ForeignKey("qualificacao_soldador.id", ondelete="SET NULL"))
    procedimento_id = db.Column(db.Integer, db.ForeignKey("procedimento_solda.id", ondelete="SET NULL"))
    processo = db.Column(db.String(10), nullable=False)
    data = db.Column(db.Date, nullable=False)
    junta = db.Column(db.String(200), nullable=False)
    consumivel_id = db.Column(db.Integer, db.ForeignKey("consumivel_solda.id", ondelete="SET NULL"))
    lote_id = db.Column(db.Integer, db.ForeignKey("certificado_material.id", ondelete="SET NULL"))
    secagem_id = db.Column(db.Integer, db.ForeignKey("registro_estufa.id", ondelete="SET NULL"))  # a que liberou o lote
    obs = db.Column(db.String(300), default="")
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")
    qualificacao = db.relationship("QualificacaoSoldador")
    procedimento = db.relationship("ProcedimentoSolda")
    consumivel = db.relationship("ConsumivelSolda")
    lote = db.relationship("CertificadoMaterial")
    secagem = db.relationship("RegistroEstufa")


class NotaServico(DaEmpresa, db.Model):
    """NFS-e no padrão nacional: a DPS enviada e a nota devolvida pela Sefin Nacional."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), index=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), index=True)
    ambiente = db.Column(db.Integer, nullable=False)
    serie = db.Column(db.String(5), nullable=False)
    numero_dps = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(12), default="rejeitada")  # autorizada | rejeitada | cancelada | erro
    chave = db.Column(db.String(50), default="")
    numero = db.Column(db.String(20), default="")  # número da NFS-e
    valor = db.Column(db.Numeric(12, 2), nullable=False)
    aliquota = db.Column(db.Numeric(5, 2))
    iss_retido = db.Column(db.Boolean, default=False, nullable=False)
    ctribnac = db.Column(db.String(6), default="")
    local_prestacao = db.Column(db.String(7), default="")
    descricao = db.Column(db.Text, default="")
    competencia = db.Column(db.Date)
    xml_dps = db.Column(db.Text, default="")
    xml_nfse = db.Column(db.Text, default="")
    mensagem = db.Column(db.Text, default="")
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    cancelada_em = db.Column(db.DateTime)
    os = db.relationship("OrdemServico")
    cliente = db.relationship("Cliente")
    __table_args__ = (db.UniqueConstraint("empresa_id", "ambiente", "serie", "numero_dps"),)


class CertificadoMaterial(DaEmpresa, db.Model):
    """Certificado de qualidade da usina (corrida/lote) de um material: liga a nota de entrada às OS que o usaram."""
    id = db.Column(db.Integer, primary_key=True)
    produto_id = db.Column(db.Integer, db.ForeignKey("produto.id"), nullable=False, index=True)
    compra_id = db.Column(db.Integer, db.ForeignKey("compra.id", ondelete="SET NULL"), index=True)  # veio pelo portal
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id"), index=True)
    nota = db.Column(db.String(60), default="")  # nº da nota fiscal de entrada
    corrida = db.Column(db.String(60), nullable=False)  # corrida / lote / heat number
    norma = db.Column(db.String(120), default="")  # ex.: ASTM A36, SAE 1020, NBR 7007 MR250
    usina = db.Column(db.String(120), default="")
    data = db.Column(db.Date)
    obs = db.Column(db.String(300), default="")
    arquivo_nome = db.Column(db.String(160), default="")
    arquivo_mime = db.Column(db.String(100), default="")
    arquivo = db.deferred(db.Column(db.LargeBinary))
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    produto = db.relationship("Produto")
    fornecedor = db.relationship("Fornecedor")


class OSCertificado(DaEmpresa, db.Model):
    """Certificado ligado à OS à mão (quando a saída não registrou o lote)."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    certificado_id = db.Column(db.Integer, db.ForeignKey("certificado_material.id", ondelete="CASCADE"), nullable=False,
                               index=True)
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    certificado = db.relationship("CertificadoMaterial")
    __table_args__ = (db.UniqueConstraint("empresa_id", "os_id", "certificado_id"),)


class Equipamento(DaEmpresa, db.Model):
    """Máquina (manutenção preventiva) ou instrumento de medição (calibração)."""
    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(12), nullable=False)  # maquina | instrumento
    nome = db.Column(db.String(120), nullable=False)
    codigo = db.Column(db.String(40), default="")  # patrimônio / identificação na peça
    modelo = db.Column(db.String(120), default="")  # fabricante e modelo
    serie = db.Column(db.String(60), default="")
    local = db.Column(db.String(60), default="")
    faixa = db.Column(db.String(60), default="")  # instrumento: faixa de medição (ex.: 0-150 mm)
    periodicidade_dias = db.Column(db.Integer)  # a cada quantos dias (preventiva ou calibração)
    parado = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())
    parado_motivo = db.Column(db.String(200), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())
    obs = db.Column(db.Text, default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)


class Manutencao(DaEmpresa, db.Model):
    """Registro de manutenção (preventiva/corretiva) ou de calibração, com o próximo vencimento."""
    id = db.Column(db.Integer, primary_key=True)
    equipamento_id = db.Column(db.Integer, db.ForeignKey("equipamento.id"), nullable=False, index=True)
    tipo = db.Column(db.String(12), nullable=False)  # preventiva | corretiva | calibracao
    data = db.Column(db.Date, nullable=False)
    descricao = db.Column(db.Text, default="")
    responsavel = db.Column(db.String(120), default="")  # quem fez / laboratório
    custo = db.Column(db.Numeric(12, 2))
    resultado = db.Column(db.String(10), default="")  # calibração: aprovado | reprovado
    certificado_numero = db.Column(db.String(60), default="")
    proxima = db.Column(db.Date)  # próximo vencimento a partir deste registro
    lancamento_id = db.Column(db.Integer, db.ForeignKey("lancamento.id", ondelete="SET NULL"))
    arquivo_nome = db.Column(db.String(160), default="")
    arquivo_mime = db.Column(db.String(100), default="")
    arquivo = db.deferred(db.Column(db.LargeBinary))
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    equipamento = db.relationship("Equipamento")


class VisitaTecnica(DaEmpresa, db.Model):
    """Visita técnica na obra antes da proposta: medidas, fotos, croqui e o que o cliente quer (feita até sem
    internet; sobe quando a conexão volta)."""
    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(40), nullable=False)  # gerada no aparelho: o mesmo envio não duplica
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), index=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("cliente.id"), index=True)
    cliente_nome = db.Column(db.String(160), default="")
    contato = db.Column(db.String(120), default="")
    telefone = db.Column(db.String(30), default="")
    endereco = db.Column(db.String(300), default="")
    data = db.Column(db.Date, nullable=False)
    tecnico = db.Column(db.String(120), default="")
    servico = db.Column(db.String(300), default="")  # o que o cliente quer
    medidas = db.Column(db.Text, default="[]")  # JSON: [{"descricao", "valor", "unidade"}]
    observacoes = db.Column(db.Text, default="")
    croqui = db.deferred(db.Column(db.LargeBinary))  # PNG desenhado na tela
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    os = db.relationship("OrdemServico")
    cliente = db.relationship("Cliente")
    fotos = db.relationship("VisitaFoto", cascade="all, delete-orphan", order_by="VisitaFoto.id")
    __table_args__ = (db.UniqueConstraint("empresa_id", "chave"),)


class VisitaFoto(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    visita_id = db.Column(db.Integer, db.ForeignKey("visita_tecnica.id", ondelete="CASCADE"), nullable=False, index=True)
    legenda = db.Column(db.String(200), default="")
    mime = db.Column(db.String(40), default="image/jpeg")
    conteudo = db.deferred(db.Column(db.LargeBinary, nullable=False))
    criado_em = db.Column(db.DateTime, default=agora_utc)


class DocumentoConta(DaEmpresa, db.Model):
    """Boleto, nota ou recibo enviado por foto/PDF: a IA lê e, depois de conferido, vira conta a pagar."""
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(160), default="")
    mime = db.Column(db.String(60), default="")
    conteudo = db.deferred(db.Column(db.LargeBinary, nullable=False))
    dados = db.Column(db.Text, default="")  # JSON do que a IA leu
    status = db.Column(db.String(10), default="lido")  # lido | lancado | descartado | erro
    erro = db.Column(db.String(300), default="")
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)


class ErroSistema(db.Model):
    """Erro no servidor (tela quebrada, rotina com erro), agrupado: o mesmo erro só soma vezes."""
    id = db.Column(db.Integer, primary_key=True)
    empresa_id = db.Column(db.Integer, db.ForeignKey("empresa.id"), index=True)  # vazio = sem empresa (ex.: rotina geral)
    chave = db.Column(db.String(40), nullable=False, index=True)
    rota = db.Column(db.String(200), default="")
    metodo = db.Column(db.String(10), default="")
    tipo = db.Column(db.String(120), default="")
    mensagem = db.Column(db.String(500), default="")
    detalhe = db.Column(db.Text, default="")
    usuario = db.Column(db.String(120), default="")
    vezes = db.Column(db.Integer, default=1, nullable=False)
    primeiro_em = db.Column(db.DateTime, default=agora_utc)
    ultimo_em = db.Column(db.DateTime, default=agora_utc)
    resolvido = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())


class EstadoSistema(db.Model):
    """Últimas execuções (rotinas, checagem depois de publicar), para a tela Saúde do sistema."""
    chave = db.Column(db.String(60), primary_key=True)
    valor = db.Column(db.Text, default="")
    em = db.Column(db.DateTime, default=agora_utc)


class AparelhoConfiavel(DaEmpresa, db.Model):
    """Celular/computador lembrado: nele a pessoa entra só com o código rápido (o cookie guarda o token)."""
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey("usuario.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False)
    nome = db.Column(db.String(80), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    ultimo_uso = db.Column(db.DateTime)
    ativo = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())
    usuario = db.relationship("Usuario")


class Auditoria(DaEmpresa, db.Model):
    """Quem mudou o quê: valores, contas, OS, compras, notas, usuários, configurações e entradas no sistema."""
    id = db.Column(db.Integer, primary_key=True)
    quando = db.Column(db.DateTime, default=agora_utc, nullable=False, index=True)
    usuario = db.Column(db.String(120), default="")
    usuario_id = db.Column(db.Integer)
    acao = db.Column(db.String(12), nullable=False)  # criou | alterou | excluiu | entrou | falhou
    entidade = db.Column(db.String(40), nullable=False)
    entidade_id = db.Column(db.Integer)
    resumo = db.Column(db.String(300), default="")
    mudancas = db.Column(db.Text, default="")  # JSON {campo: [antes, depois]}
    ip = db.Column(db.String(45), default="")
    __table_args__ = (db.Index("ix_auditoria_entidade", "entidade", "entidade_id"),)


class AvaliacaoCliente(DaEmpresa, db.Model):
    """Pesquisa de satisfação depois da entrega: nota de 0 a 10 (NPS) e comentário, pelo portal do cliente."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    nota = db.Column(db.Integer, nullable=False)
    comentario = db.Column(db.Text, default="")
    nome = db.Column(db.String(120), default="")
    pode_publicar = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())
    tratada = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())  # nota baixa: já falamos com o cliente
    tratativa = db.Column(db.Text, default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    os = db.relationship("OrdemServico")
    __table_args__ = (db.UniqueConstraint("empresa_id", "os_id"),)


class AlocacaoEquipe(DaEmpresa, db.Model):
    """Escala: quem vai para qual obra (ou fica na oficina) em cada dia, com o carro e as ferramentas."""
    id = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.Date, nullable=False, index=True)
    turno = db.Column(db.String(6), default="dia", nullable=False)  # dia | manha | tarde
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id", ondelete="CASCADE"), nullable=False, index=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="SET NULL"), index=True)
    local = db.Column(db.String(200), default="")  # vazio com OS = o local da obra; sem OS: oficina, folga, curso...
    veiculo = db.Column(db.String(60), default="")
    saida = db.Column(db.String(5), default="")  # hora de saída (ex.: 07:00)
    ferramentas = db.Column(db.String(300), default="")
    obs = db.Column(db.String(300), default="")
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")
    os = db.relationship("OrdemServico")
    __table_args__ = (db.UniqueConstraint("empresa_id", "data", "turno", "colaborador_id"),)


class ChamadoGarantia(DaEmpresa, db.Model):
    """Chamado do cliente depois da entrega (pelo portal): o que aconteceu, fotos e a resposta da empresa."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    descricao = db.Column(db.Text, nullable=False)
    nome = db.Column(db.String(120), default="")
    telefone = db.Column(db.String(30), default="")
    dentro_garantia = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())
    status = db.Column(db.String(10), default="aberto", nullable=False)  # aberto | agendado | resolvido | recusado
    resposta = db.Column(db.Text, default="")  # aparece para o cliente no portal
    os_servico_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="SET NULL"))  # OS aberta para atender
    criado_em = db.Column(db.DateTime, default=agora_utc)
    respondido_em = db.Column(db.DateTime)
    os = db.relationship("OrdemServico", foreign_keys=[os_id])
    os_servico = db.relationship("OrdemServico", foreign_keys=[os_servico_id])


class Ferias(DaEmpresa, db.Model):
    """Férias gozadas (ou programadas) de um período aquisitivo. Período = o ano que começa em `aquisitivo_inicio`."""
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    aquisitivo_inicio = db.Column(db.Date, nullable=False)
    inicio = db.Column(db.Date, nullable=False)
    dias = db.Column(db.Integer, nullable=False)
    abono_dias = db.Column(db.Integer, default=0, nullable=False)  # dias vendidos (até 10)
    obs = db.Column(db.String(300), default="")
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")


class ExameOcupacional(DaEmpresa, db.Model):
    """ASO: admissional, periódico, retorno ao trabalho, mudança de função ou demissional."""
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    tipo = db.Column(db.String(12), nullable=False)
    data = db.Column(db.Date, nullable=False)
    validade_meses = db.Column(db.Integer)  # até o próximo periódico (vazio = não vence)
    apto = db.Column(db.Boolean, default=True, nullable=False)
    restricoes = db.Column(db.String(300), default="")
    clinica = db.Column(db.String(120), default="")
    arquivo_nome = db.Column(db.String(160), default="")
    arquivo_mime = db.Column(db.String(100), default="")
    arquivo = db.deferred(db.Column(db.LargeBinary))
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")


class DocumentoColaborador(DaEmpresa, db.Model):
    """Holerite, recibo de férias, informe de rendimentos... que o colaborador vê no Meu espaço."""
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    tipo = db.Column(db.String(12), nullable=False)
    competencia = db.Column(db.String(7), default="")  # AAAA-MM
    descricao = db.Column(db.String(160), default="")
    arquivo_nome = db.Column(db.String(160), nullable=False)
    arquivo_mime = db.Column(db.String(100), nullable=False)
    arquivo = db.deferred(db.Column(db.LargeBinary, nullable=False))
    visto_em = db.Column(db.DateTime)
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")


class DocumentoEmpresa(DaEmpresa, db.Model):
    """Documento da empresa com validade: alvará, AVCB, certidões negativas, seguros, licenças."""
    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(16), nullable=False)
    nome = db.Column(db.String(120), nullable=False)
    numero = db.Column(db.String(60), default="")
    orgao = db.Column(db.String(120), default="")
    emitido_em = db.Column(db.Date)
    vence_em = db.Column(db.Date)
    arquivo_nome = db.Column(db.String(160), default="")
    arquivo_mime = db.Column(db.String(100), default="")
    arquivo = db.deferred(db.Column(db.LargeBinary))
    obs = db.Column(db.String(300), default="")
    ativo = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())  # o renovado sai da lista
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)


class Ferramenta(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(120), nullable=False)
    codigo = db.Column(db.String(40), default="")  # patrimônio
    categoria = db.Column(db.String(60), default="")
    valor = db.Column(db.Numeric(12, 2))
    situacao = db.Column(db.String(12), default="disponivel", nullable=False)  # disponivel|emprestada|manutencao|baixada
    obs = db.Column(db.String(300), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)


class CautelaFerramenta(DaEmpresa, db.Model):
    """Ferramenta entregue a um colaborador, com a assinatura dele, e a devolução."""
    id = db.Column(db.Integer, primary_key=True)
    ferramenta_id = db.Column(db.Integer, db.ForeignKey("ferramenta.id"), nullable=False, index=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="SET NULL"))
    retirada_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    previsao = db.Column(db.Date)
    assinatura = db.Column(db.LargeBinary)
    devolvida_em = db.Column(db.DateTime)
    estado = db.Column(db.String(10), default="")  # ok | danificada | perdida
    obs = db.Column(db.String(300), default="")
    autor = db.Column(db.String(120), default="")
    recebido_por = db.Column(db.String(120), default="")
    ferramenta = db.relationship("Ferramenta")
    colaborador = db.relationship("Colaborador")
    os = db.relationship("OrdemServico")


class RelatorioObra(DaEmpresa, db.Model):
    """RDO: o dia na obra (clima, equipe, o que foi feito, ocorrências, fotos) com a assinatura do cliente."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    data = db.Column(db.Date, nullable=False)
    clima_manha = db.Column(db.String(12), default="")
    clima_tarde = db.Column(db.String(12), default="")
    equipe = db.Column(db.Text, default="")
    atividades = db.Column(db.Text, default="")
    ocorrencias = db.Column(db.Text, default="")
    cliente_nome = db.Column(db.String(120), default="")
    assinatura = db.Column(db.LargeBinary)
    assinado_em = db.Column(db.DateTime)
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    os = db.relationship("OrdemServico")
    __table_args__ = (db.UniqueConstraint("empresa_id", "os_id", "data"),)


class Despesa(DaEmpresa, db.Model):
    """Despesa de campo de um técnico (recibo), para reembolso: pendente → aprovada (vira conta a pagar e custo da OS)
    ou recusada."""
    id = db.Column(db.Integer, primary_key=True)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id"), nullable=False, index=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="SET NULL"), index=True)
    data = db.Column(db.Date, nullable=False)
    categoria = db.Column(db.String(16), nullable=False)
    valor = db.Column(db.Numeric(12, 2), nullable=False)
    estabelecimento = db.Column(db.String(120), default="")
    descricao = db.Column(db.String(300), default="")
    arquivo_nome = db.Column(db.String(160), nullable=False)
    arquivo_mime = db.Column(db.String(100), nullable=False)
    arquivo = db.deferred(db.Column(db.LargeBinary, nullable=False))
    lido_ia = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())
    status = db.Column(db.String(10), default="pendente", nullable=False, index=True)  # pendente|aprovada|recusada
    motivo = db.Column(db.String(300), default="")
    decidido_por = db.Column(db.String(120), default="")
    decidido_em = db.Column(db.DateTime)
    lancamento_id = db.Column(db.Integer, db.ForeignKey("lancamento.id", ondelete="SET NULL"))
    custo_id = db.Column(db.Integer, db.ForeignKey("os_custo.id", ondelete="SET NULL"))
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    colaborador = db.relationship("Colaborador")
    os = db.relationship("OrdemServico")


class EnsaioSolda(DaEmpresa, db.Model):
    """Ensaio não destrutivo (END) de uma junta soldada: visual, líquido penetrante, partícula magnética, ultrassom,
    radiografia. Reprovado = reparo e reensaio (o novo ensaio aponta para o reprovado em `reensaio_de`)."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id"), nullable=False, index=True)
    solda_id = db.Column(db.Integer, db.ForeignKey("solda_os.id", ondelete="CASCADE"), nullable=False, index=True)
    metodo = db.Column(db.String(4), nullable=False)  # VT | LP | PM | US | RX
    data = db.Column(db.Date, nullable=False)
    extensao = db.Column(db.String(20), default="100%")
    criterio = db.Column(db.String(120), default="")  # norma / critério de aceitação
    resultado = db.Column(db.String(10), nullable=False)  # aprovado | reprovado
    defeito = db.Column(db.String(300), default="")
    inspetor = db.Column(db.String(120), nullable=False)
    qualificacao = db.Column(db.String(80), default="")  # ex.: SNQC N2 LP
    laudo = db.Column(db.String(40), default="")
    arquivo_nome = db.Column(db.String(160), default="")
    arquivo_mime = db.Column(db.String(100), default="")
    arquivo = db.deferred(db.Column(db.LargeBinary))
    reensaio_de = db.Column(db.Integer, db.ForeignKey("ensaio_solda.id", ondelete="SET NULL"))
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc)
    solda = db.relationship("SoldaOS")


class NaoConformidade(DaEmpresa, db.Model):
    """RNC: o problema, a correção imediata, a causa, a ação para não repetir (responsável e prazo), a verificação
    de eficácia e o fechamento. Abre à mão ou sozinha (item reprovado na inspeção, ensaio reprovado)."""
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.Integer, nullable=False)
    origem = db.Column(db.String(12), nullable=False)  # inspecao|ensaio|garantia|recebimento|processo|cliente|fornecedor
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="SET NULL"), index=True)
    fornecedor_id = db.Column(db.Integer, db.ForeignKey("fornecedor.id", ondelete="SET NULL"))
    inspecao_item_id = db.Column(db.Integer, db.ForeignKey("inspecao_item.id", ondelete="SET NULL"))
    ensaio_id = db.Column(db.Integer, db.ForeignKey("ensaio_solda.id", ondelete="SET NULL"))
    chamado_id = db.Column(db.Integer, db.ForeignKey("chamado_garantia.id", ondelete="SET NULL"))
    titulo = db.Column(db.String(160), nullable=False)
    descricao = db.Column(db.Text, default="")
    gravidade = db.Column(db.String(6), default="media", nullable=False)  # baixa | media | alta
    correcao = db.Column(db.Text, default="")  # o que foi feito na hora (retrabalho, reparo, troca)
    causa = db.Column(db.Text, default="")
    acao = db.Column(db.Text, default="")  # ação corretiva: para não acontecer de novo
    responsavel_id = db.Column(db.Integer, db.ForeignKey("usuario.id", ondelete="SET NULL"))
    prazo = db.Column(db.Date)
    custo = db.Column(db.Numeric(12, 2))  # custo do retrabalho, se souber
    status = db.Column(db.String(12), default="aberta", nullable=False, index=True)  # aberta|em_acao|verificacao|fechada|cancelada
    verificacao = db.Column(db.Text, default="")  # como se viu que a ação funcionou
    eficaz = db.Column(db.Boolean)
    aberta_por = db.Column(db.String(120), default="")
    aberta_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    fechada_por = db.Column(db.String(120), default="")
    fechada_em = db.Column(db.DateTime)
    os = db.relationship("OrdemServico")
    fornecedor = db.relationship("Fornecedor")
    responsavel = db.relationship("Usuario")
    ensaio = db.relationship("EnsaioSolda")
    __table_args__ = (db.UniqueConstraint("empresa_id", "numero"),)


@event.listens_for(Lancamento, "before_delete")
def _ao_apagar_lancamento(mapper, conn, alvo):
    """Conta apagada (venda cancelada, despesa desfeita...): some o histórico de lembretes da régua e a linha do
    extrato que estava conciliada com ela volta a pendente (senão o banco recusa apagar)."""
    conn.execute(CobrancaLembrete.__table__.delete().where(CobrancaLembrete.__table__.c.lancamento_id == alvo.id))
    t = ExtratoLinha.__table__
    conn.execute(t.update().where(t.c.lancamento_id == alvo.id).values(lancamento_id=None, status="pendente",
                                                                        automatica=False))


class DesenhoOS(DaEmpresa, db.Model):
    """Desenho da OS com revisão: subir uma revisão nova do mesmo código deixa a anterior obsoleta."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="CASCADE"), nullable=False, index=True)
    codigo = db.Column(db.String(40), nullable=False)  # ex.: DE-101
    titulo = db.Column(db.String(160), default="")
    revisao = db.Column(db.String(8), nullable=False)  # ex.: 0, 1, A, B
    motivo = db.Column(db.String(300), default="")  # o que mudou nesta revisão
    vigente = db.Column(db.Boolean, default=True, nullable=False, server_default=db.true())
    substituido_em = db.Column(db.DateTime)
    arquivo_nome = db.Column(db.String(160), nullable=False)
    arquivo_mime = db.Column(db.String(60), nullable=False)
    arquivo = db.deferred(db.Column(db.LargeBinary, nullable=False))
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    __table_args__ = (db.UniqueConstraint("empresa_id", "os_id", "codigo", "revisao"),)


class PecaOS(DaEmpresa, db.Model):
    """Peça (marca) da OS, acompanhada etapa a etapa na oficina."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="CASCADE"), nullable=False, index=True)
    marca = db.Column(db.String(40), nullable=False)  # ex.: V1, P3, ESC-01
    descricao = db.Column(db.String(200), default="")
    quantidade = db.Column(db.Integer, default=1, nullable=False)
    peso_kg = db.Column(db.Numeric(12, 2))  # peso unitário
    desenho = db.Column(db.String(40), default="")  # código do desenho (a revisão vigente é a que vale)
    etapas = db.Column(db.String(120), nullable=False)  # as etapas que a peça passa, em ordem (corte,solda,...)
    ordem = db.Column(db.Integer, default=0, nullable=False)
    criado_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    avancos = db.relationship("AvancoPeca", backref="peca", cascade="all, delete-orphan", order_by="AvancoPeca.id")
    __table_args__ = (db.UniqueConstraint("empresa_id", "os_id", "marca"),)


class AvancoPeca(DaEmpresa, db.Model):
    """Quantas peças passaram por uma etapa (lançado na oficina). Negativo = correção."""
    id = db.Column(db.Integer, primary_key=True)
    peca_id = db.Column(db.Integer, db.ForeignKey("peca_os.id", ondelete="CASCADE"), nullable=False, index=True)
    etapa = db.Column(db.String(15), nullable=False)
    quantidade = db.Column(db.Integer, nullable=False)
    colaborador_id = db.Column(db.Integer, db.ForeignKey("colaborador.id", ondelete="SET NULL"))
    autor = db.Column(db.String(120), default="")
    quando = db.Column(db.DateTime, default=agora_utc, nullable=False)
    colaborador = db.relationship("Colaborador")


class Romaneio(DaEmpresa, db.Model):
    """Romaneio de expedição: as peças que saíram numa carga, com o peso, e quem recebeu na obra."""
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.Integer, nullable=False)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="CASCADE"), nullable=False, index=True)
    data = db.Column(db.Date, nullable=False)
    motorista = db.Column(db.String(120), default="")
    veiculo = db.Column(db.String(60), default="")  # placa ou transportadora
    obs = db.Column(db.String(300), default="")
    status = db.Column(db.String(10), default="emitido", nullable=False)  # emitido | entregue | cancelado
    recebido_nome = db.Column(db.String(120), default="")
    recebido_em = db.Column(db.DateTime)
    assinatura = db.deferred(db.Column(db.LargeBinary))
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    os = db.relationship("OrdemServico")
    itens = db.relationship("RomaneioItem", backref="romaneio", cascade="all, delete-orphan", order_by="RomaneioItem.id")
    __table_args__ = (db.UniqueConstraint("empresa_id", "numero"),)


class RomaneioItem(DaEmpresa, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    romaneio_id = db.Column(db.Integer, db.ForeignKey("romaneio.id", ondelete="CASCADE"), nullable=False, index=True)
    peca_id = db.Column(db.Integer, db.ForeignKey("peca_os.id", ondelete="CASCADE"), nullable=False, index=True)
    quantidade = db.Column(db.Integer, nullable=False)
    peca = db.relationship("PecaOS")


class UsoIA(DaEmpresa, db.Model):
    """Chamadas à IA por dia e por usuário: limite diário (custo)."""
    id = db.Column(db.Integer, primary_key=True)
    dia = db.Column(db.Date, nullable=False)
    usuario_id = db.Column(db.Integer, default=0, nullable=False)  # 0 = rotina, sem usuário
    chamadas = db.Column(db.Integer, default=0, nullable=False)
    __table_args__ = (db.UniqueConstraint("empresa_id", "dia", "usuario_id"),)


class Medicao(DaEmpresa, db.Model):
    """Boletim de medição da OS (obra paga por etapa): o % acumulado executado e o valor do período sobre o valor
    fechado. Faturada, vira conta a receber (pelo faturamento da OS)."""
    id = db.Column(db.Integer, primary_key=True)
    os_id = db.Column(db.Integer, db.ForeignKey("ordem_servico.id", ondelete="CASCADE"), nullable=False, index=True)
    numero = db.Column(db.Integer, nullable=False)  # BM 1, 2, 3... da OS
    inicio = db.Column(db.Date, nullable=False)
    fim = db.Column(db.Date, nullable=False)
    base = db.Column(db.String(8), default="pecas", nullable=False)  # pecas | manual
    pct_anterior = db.Column(db.Numeric(6, 2), nullable=False)
    pct_acumulado = db.Column(db.Numeric(6, 2), nullable=False)
    valor_contrato = db.Column(db.Numeric(14, 2), nullable=False)
    valor_bruto = db.Column(db.Numeric(14, 2), nullable=False)  # do período
    retencao_pct = db.Column(db.Numeric(5, 2), default=0, nullable=False)
    valor = db.Column(db.Numeric(14, 2), nullable=False)  # a faturar (bruto - retenção)
    etapas = db.Column(db.Text, default="")  # JSON: % por etapa na data (quando a base são as peças)
    obs = db.Column(db.String(500), default="")
    status = db.Column(db.String(10), default="rascunho", nullable=False)  # rascunho | faturada | cancelada
    lancamentos = db.Column(db.String(200), default="")  # ids das contas a receber geradas
    autor = db.Column(db.String(120), default="")
    criado_em = db.Column(db.DateTime, default=agora_utc, nullable=False)
    os = db.relationship("OrdemServico")
    __table_args__ = (db.UniqueConstraint("empresa_id", "os_id", "numero"),)
