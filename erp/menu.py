"""Menu por seções: o menu lateral mostra só as seções; cada seção abre uma página com as opções em cartões.

Uma estrutura só alimenta o menu, as páginas de seção e o "onde estou" do topo. Cada opção diz quem pode vê-la
(pela permissão do usuário) e quais telas pertencem a ela (para destacar a seção certa). Seção com uma opção só
vai direto para ela."""
from flask import request, url_for


def _o(nome, desc, endpoint, icone, pode, telas=None, args=None, contador=None):
    return {"nome": nome, "desc": desc, "endpoint": endpoint, "icone": icone, "pode": pode,
            "telas": telas or (endpoint,), "args": args or {}, "contador": contador}


def _receber():
    return request.endpoint == "fin.inicio" and request.args.get("tipo", "receber") == "receber"


def _pagar():
    return request.endpoint == "fin.inicio" and request.args.get("tipo") == "pagar"


SECOES = [
    {"chave": "producao", "nome": "Produção", "icone": "🏭", "desc": "OS, propostas, horas, material e corte",
     "opcoes": [
         _o("Ordens de serviço", "Abrir e acompanhar as OS, orçamento, anexos e projeto", "almox.lista", "📋",
            lambda u: u.pode("os_ver"), ("almox.lista", "almox.ver", "almox.imprimir", "orc.ver", "projeto.ver", "almox.qualidade"),
            contador="os_abertas"),
         _o("Avaliações dos clientes", "Nota de 0 a 10 depois da entrega (NPS) e as notas baixas para tratar",
            "almox.avaliacoes", "⭐", lambda u: u.pode("os_ver") or u.pode("vendas")),
         _o("Pós-obra e garantia", "Chamados dos clientes e manutenção para oferecer", "almox.chamados", "🛡️",
            lambda u: u.pode("os_ver") or u.pode("vendas"), contador="chamados_abertos"),
         _o("Painel da oficina (TV)", "Agenda do dia, entregas e atrasos numa TV no galpão", "tv.config", "📺",
            lambda u: u.pode("os")),
         _o("Agenda da equipe", "Quem vai para qual obra, com carro e ferramentas", "agenda.semana", "👷",
            lambda u: u.pode("os_ver"), ("agenda.",)),
         _o("Visitas técnicas", "Medidas, fotos e croqui na obra (funciona sem internet)", "visita.lista", "📏",
            lambda u: u.pode("os") or u.pode("vendas") or u.pode("os_ver"), ("visita.",)),
         _o("Funil de propostas", "Propostas enviadas, aprovadas e recusadas", "orc.funil", "📈",
            lambda u: u.pode("os") or u.pode("vendas"), contador="propostas_aguardando"),
         _o("Orçamento rápido por kg", "Preço pelo peso, com base nas OS parecidas (IA estima o peso)",
            "orc.rapido", "⚖️", lambda u: u.pode("os") or u.pode("vendas")),
         _o("Cronograma", "Entregas por semana e carga da equipe", "almox.cronograma", "🗓️",
            lambda u: u.pode("os_ver"), contador="os_atrasadas"),
         _o("Capacidade da oficina", "Horas da equipe × horas das OS: o que vai atrasar e o prazo de uma obra nova",
            "solda.capacidade", "⚙️", lambda u: u.pode("os_ver")),
         _o("Margem por OS", "Orçado × realizado e resultado de cada OS", "orc.margem", "📊",
            lambda u: u.pode("os") or (u.pode("os_ver") and u.pode("financeiro"))),
         _o("Apontar horas", "Horas trabalhadas em cada OS", "apont.inicio", "⏱️",
            lambda u: u.pode("os") or u.pode("almoxarifado")),
         _o("Modo campo", "Horas e saída de material sem internet", "campo.tela", "📶",
            lambda u: u.pode("os") or u.pode("almoxarifado")),
         _o("Saída de material", "Retirada e devolução para a OS", "almox.saida", "📤",
            lambda u: u.pode("almoxarifado")),
         _o("Plano de corte", "Barras e retalhos com menos sobra", "almox.corte", "📐",
            lambda u: u.pode("almoxarifado") or u.pode("os_ver")),
         _o("Máquinas e calibração", "Manutenção preventiva e calibração dos instrumentos", "manut.inicio", "🔧",
            lambda u: u.pode("os") or u.pode("almoxarifado") or u.pode("os_ver"), ("manut.",),
            contador="manutencao_pendencias"),
         _o("Segurança do trabalho", "EPI com assinatura e treinamentos (NR) com validade", "sst.inicio", "🦺",
            lambda u: u.pode("os") or u.pode("almoxarifado"), ("sst.inicio", "sst.colaborador"),
            contador="sst_pendencias"),
         _o("Peças na oficina", "Cada peça da OS por etapa: corte, montagem, solda, pintura, expedição",
            "producao.oficina", "🔩", lambda u: u.pode("os_ver"), ("producao.",)),
         _o("Produtividade", "kg por pessoa e por etapa, e kg por hora", "producao.produtividade", "📈",
            lambda u: u.pode("os") or u.pode("rh")),
         _o("Não conformidades", "O que deu errado, a causa e a ação para não repetir (RNC)", "nc.lista", "⚠️",
            lambda u: u.pode("os_ver"), ("nc.",), contador="nc_abertas"),
         _o("Soldagem", "EPS e qualificação dos soldadores (RQS) com validade", "solda.inicio", "🔥",
            lambda u: u.pode("os") or u.pode("os_ver") or u.pode("almoxarifado"), ("solda.inicio",)),
     ]},
    {"chave": "vendas", "nome": "Vendas", "icone": "💼", "desc": "Vendas, orçamentos, caixa e clientes",
     "opcoes": [
         _o("Vendas e orçamentos", "Pedidos de venda e orçamentos de balcão", "vendas.lista", "🧾",
            lambda u: u.pode("vendas_ver") or u.pode("pdv"), ("vendas.lista", "vendas.ver")),
         _o("Caixa", "Abertura, sangria e fechamento do caixa", "vendas.caixa", "💵", lambda u: u.pode("pdv"),
            ("vendas.caixa",)),
         _o("Clientes", "Cadastro de clientes", "cad.clientes", "👥", lambda u: u.pode("clientes"),
            ("cad.clientes", "cad.cliente")),
     ]},
    {"chave": "pessoas", "nome": "Pessoas e adm.", "icone": "🧑‍💼",
     "desc": "Férias, exames, holerites, documentos da empresa, ferramentas e contador",
     "opcoes": [
         _o("Meu espaço", "Meus holerites, férias, agenda, exames e ferramentas", "pessoas.meu_espaco", "🙋",
            lambda u: True),
         _o("Colaboradores", "Férias, exames (ASO) e documentos de cada um", "pessoas.inicio", "🧑‍🔧",
            lambda u: u.pode("rh"), ("pessoas.inicio", "pessoas.colaborador")),
         _o("Documentos da empresa", "Alvará, AVCB, certidões, seguros e licenças com validade",
            "pessoas.documentos_empresa", "📑", lambda u: u.pode("rh") or u.pode("config") or u.pode("financeiro")),
         _o("Ferramentas", "Quem está com qual ferramenta, com assinatura", "pessoas.ferramentas", "🧰",
            lambda u: u.pode("almoxarifado") or u.pode("os")),
         _o("Despesas de campo", "Recibos dos técnicos para aprovar: reembolso e custo da OS", "pessoas.despesas_lista",
            "🧾", lambda u: u.pode("financeiro"), contador="despesas_pendentes"),
         _o("Pacote do contador", "Notas, contas, extrato e horas do mês num ZIP (e por e-mail)",
            "pessoas.contador_pacote", "🗂️", lambda u: u.pode("financeiro")),
     ]},
    {"chave": "estoque", "nome": "Estoque", "icone": "📦", "desc": "Materiais, saldos, retalhos e inventário",
     "opcoes": [
         _o("Produtos e materiais", "Cadastro, descrição técnica, preço e histórico", "cad.produtos", "🔩",
            lambda u: u.pode("produtos_ver"), ("cad.produtos", "cad.produto", "cad.produto_fornecedor",
                                               "cad.produto_apelido")),
         _o("Categorias", "Grupos de produtos e markup", "cad.categorias", "🏷️", lambda u: u.pode("produtos")),
         _o("Saldos", "Quanto tem de cada material", "estoque.inicio", "📦", lambda u: u.pode("estoque_ver"),
            ("estoque.inicio", "estoque.ajuste"), contador="abaixo_minimo"),
         _o("Movimentações", "Entradas e saídas (kardex)", "estoque.movimentos", "🔁", lambda u: u.pode("estoque_ver")),
         _o("Retalhos", "Sobras de barra e chapa guardadas", "almox.retalhos", "✂️", lambda u: u.pode("estoque_ver")),
         _o("Auditoria do estoque", "Diferenças entre saldo e movimentações", "almox.auditoria", "🔍",
            lambda u: u.pode("estoque_ver")),
         _o("Inventário", "Contagem e ajuste do estoque", "estoque.inventario", "🧮", lambda u: u.pode("estoque")),
         _o("Certificados de material", "Corrida/lote da usina e em quais OS o material foi usado", "rastreio.lista",
            "📜", lambda u: u.pode("estoque_ver") or u.pode("compras_ver") or u.pode("os_ver"), ("rastreio.",)),
     ]},
    {"chave": "compras", "nome": "Compras", "icone": "🛒", "desc": "Cotações, pedidos, notas e fornecedores",
     "opcoes": [
         _o("Cotações", "Preços de vários fornecedores, IA e pedido de preço", "cot.lista", "💬",
            lambda u: u.pode("compras"), ("cot.lista", "cot.ver", "cot.nova", "cot.lojas"), contador="cotacoes"),
         _o("Pedidos de compra", "Pedidos aos fornecedores e recebimento", "compras.lista", "📦",
            lambda u: u.pode("compras_ver"), ("compras.lista", "compras.ver"), contador="pedidos_receber"),
         _o("Notas de fornecedores", "XML e notas da SEFAZ para dar entrada", "entrada.lista", "📥",
            lambda u: u.pode("compras"), ("entrada.",), contador="notas"),
         _o("Sugestão de reposição", "O que comprar pelo estoque mínimo", "compras.sugestao", "💡",
            lambda u: u.pode("compras")),
         _o("Histórico de preços", "Quanto subiu cada material", "compras.precos", "📉", lambda u: u.pode("compras_ver")),
         _o("Fornecedores", "Cadastro de fornecedores", "cad.fornecedores", "🏢", lambda u: u.pode("fornecedores_ver"),
            ("cad.fornecedores", "cad.fornecedor")),
     ]},
    {"chave": "financeiro", "nome": "Financeiro", "icone": "💰", "desc": "Contas, caixa, banco e resultados",
     "opcoes": [
         _o("Alertas", "Vencidos, vencendo e caixa projetado", "fin.alertas", "🔔", lambda u: u.pode("financeiro"),
            contador="vencidas"),
         _o("Contas a receber", "Faturas e recebimentos", "fin.inicio", "⬇️", lambda u: u.pode("financeiro"),
            args={"tipo": "receber"}, telas=(_receber, "fin.cobranca")),
         _o("Contas a pagar", "Pagamentos a fazer", "fin.inicio", "⬆️", lambda u: u.pode("financeiro"),
            args={"tipo": "pagar"}, telas=(_pagar,)),
         _o("Painel do dono", "O mês, o caixa, quem deve e o que precisa de atenção, numa tela só", "painel.dono", "👔",
            lambda u: (u.pode("relatorios") or u.pode("config")) and u.pode("financeiro")),
         _o("Fluxo de caixa", "Entradas e saídas previstas", "fin.fluxo", "🌊", lambda u: u.pode("financeiro")),
         _o("Lançar conta pela foto", "Boleto, nota ou recibo: a IA lê e você confere", "fin.ler_conta", "📸",
            lambda u: u.pode("financeiro"), ("fin.ler_conta", "fin.conta_lida")),
         _o("Previsão de caixa", "13 semanas à frente, com aviso de aperto e o que fazer", "fin.previsao", "🔮",
            lambda u: u.pode("financeiro")),
         _o("Régua de cobrança", "Lembretes antes e depois do vencimento", "fin.regua", "🔔",
            lambda u: u.pode("financeiro")),
         _o("Implantação: quem está usando", "Por pessoa e por dia: entrou, lançou, e o que ficou para trás",
            "implantacao.inicio", "🚦", lambda u: u.pode("config")),
         _o("Resumo da semana", "OS, margem, caixa, propostas e compras numa página", "rel.resumo_semanal", "🗞️",
            lambda u: u.pode("relatorios") or u.pode("config")),
         _o("Custo-hora da oficina", "Quanto custa cada hora trabalhada", "fin.custo_hora", "⏱️",
            lambda u: u.pode("financeiro")),
         _o("Conciliação bancária", "Extrato do banco × lançamentos", "banco.inicio", "🏦", lambda u: u.pode("financeiro"),
            ("banco.",)),
         _o("Saneamento a receber", "Limpeza de recebíveis antigos", "fin.saneamento", "🧹", lambda u: u.pode("financeiro")),
         _o("DRE mês a mês", "Resultado de cada mês, margem e ponto de equilíbrio", "rel.dre_mensal", "📆",
            lambda u: u.pode("financeiro") or u.pode("relatorios")),
         _o("Resultado (DRE)", "Receitas, custos e lucro do período", "fin.dre", "📑", lambda u: u.pode("relatorios")),
         _o("Lucro e curva ABC", "O que mais vende e mais dá lucro", "rel.lucro", "🏆", lambda u: u.pode("relatorios")),
     ]},
    {"chave": "fiscal", "nome": "Nota fiscal", "icone": "🧾", "desc": "NF-e, NFS-e de serviço, configuração e regras",
     "opcoes": [
         _o("NFS-e (serviço)", "Nota de serviço no padrão nacional: montagem, instalação, mão de obra", "nfse.lista",
            "🛠️", lambda u: u.pode("fiscal") or u.pode("financeiro") or u.pode("config"), ("nfse.",)),
         _o("Notas emitidas", "NF-e e NFC-e emitidas", "fiscal.notas", "🧾", lambda u: u.pode("fiscal"),
            ("fiscal.notas", "fiscal.nota", "fiscal.emitir")),
         _o("Configuração fiscal", "Certificado, série e SEFAZ", "fiscal.config", "🔐", lambda u: u.pode("fiscal")),
         _o("Regras fiscais", "CFOP, CST e alíquotas por operação", "fiscal.regras", "📜", lambda u: u.pode("fiscal"),
            ("fiscal.regra",)),
     ]},
    {"chave": "config", "nome": "Configurações", "icone": "⚙️", "desc": "Empresa, usuários, certificado e importação",
     "opcoes": [
         _o("Empresa e módulos", "Dados da empresa e o que está ligado", "cfg.empresa", "🏭", lambda u: u.pode("config")),
         _o("Usuários e permissões", "Quem acessa e o que pode fazer", "cfg.usuarios", "🔑", lambda u: u.pode("config")),
         _o("Certificado e SEFAZ", "Certificado A1 para buscar notas", "fiscal.config", "🔐",
            lambda u: u.pode("certificado") and not u.pode("fiscal")),
         _o("Agenda Google (avisos)", "Vencimentos na agenda", "cfg.agenda", "📅", lambda u: u.pode("config")),
         _o("Cobrança (PIX e boleto)", "Chave PIX da empresa e conta Asaas", "cfg.cobranca", "💳", lambda u: u.pode("config")),
         _o("Empresa de treino", "Uma empresa de mentira para a equipe praticar", "cfg.treino", "🎓",
            lambda u: u.pode("config") and not u.empresa.treino_de),
         _o("Cópia de segurança", "Baixar todos os dados e a cópia automática diária", "cfg.backup", "💾",
            lambda u: u.pode("config")),
         _o("Primeiros passos", "O que falta configurar para cada recurso funcionar", "painel.primeiros_passos", "🚀",
            lambda u: True),
         _o("Saúde do sistema", "Erros, rotinas, cópia e a checagem depois de cada publicação", "cfg.saude", "🩺",
            lambda u: u.pode("config")),
         _o("Histórico de alterações", "Quem mudou valores, contas, OS, notas e usuários, e quem entrou", "cfg.auditoria",
            "🕵️", lambda u: u.pode("config")),
         _o("Importar planilha", "Produtos, clientes e fornecedores por planilha", "imp.inicio", "📥",
            lambda u: u.pode("produtos") or u.pode("estoque") or u.pode("clientes") or u.pode("fornecedores"),
            ("imp.",)),
     ]},
    {"chave": "app", "nome": "Aplicativo", "icone": "📱", "desc": "Instalar, notificações e modo sem internet",
     "opcoes": [
         _o("Instalar o app", "Ícone no celular e no computador", "app.instalar", "📲", lambda u: True),
         _o("Notificações", "Avisos no celular", "avisos.inicio", "🔔", lambda u: True),
         _o("Minha agenda", "Onde vou trabalhar nos próximos dias", "agenda.minha", "🗓️", lambda u: True),
         _o("Modo campo", "Horas e saída de material sem internet", "campo.tela", "📶",
            lambda u: u.pode("os") or u.pode("almoxarifado")),
     ]},
]
POR_CHAVE = {s["chave"]: s for s in SECOES}


def _bate(o, ep):
    for t in o["telas"]:
        if callable(t):
            if t():
                return True
        elif ep == t or (t.endswith(".") and ep.startswith(t)) or ep.startswith(t + "_") or ep == t:
            return True
    return False


def opcoes(secao, u):
    return [o for o in secao["opcoes"] if o["pode"](u)]


def url(o):
    return url_for(o["endpoint"], **o["args"])


def para_menu(u):
    """Seções que o usuário vê, com o link (a página da seção, ou a opção direto se for uma só) e se está ativa."""
    ep = request.endpoint or ""
    saida = []
    for s in SECOES:
        ops = opcoes(s, u)
        if not ops:
            continue
        ativa = (ep == "secao.ver" and (request.view_args or {}).get("chave") == s["chave"]) or \
            any(_bate(o, ep) for o in ops)
        so_uma = len(ops) == 1  # uma opção só: o menu leva direto a ela, com o nome dela
        saida.append({"chave": s["chave"], "nome": ops[0]["nome"] if so_uma else s["nome"],
                      "icone": ops[0]["icone"] if so_uma else s["icone"],
                      "url": url(ops[0]) if so_uma else url_for("secao.ver", chave=s["chave"]), "ativa": ativa})
    # a mesma tela pode estar em duas seções (ex.: modo campo): fica destacada só a primeira
    vista = False
    for s in saida:
        if s["ativa"] and vista:
            s["ativa"] = False
        vista = vista or s["ativa"]
    return saida


def atual(u):
    """A seção da tela aberta (para o "← Compras" do topo), ou None."""
    ep = request.endpoint or ""
    if ep == "secao.ver":
        return None
    for s in SECOES:
        ops = opcoes(s, u)
        if len(ops) > 1 and any(_bate(o, ep) for o in ops):
            return {"nome": s["nome"], "url": url_for("secao.ver", chave=s["chave"])}
    return None
