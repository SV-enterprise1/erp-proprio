"""Primeiros passos: o que falta configurar para cada recurso funcionar, e o "como usar" curto das telas."""
import time
from datetime import timedelta

from markupsafe import Markup, escape

ULTIMO_PING = {"em": None}  # o /ping (UptimeRobot) anota aqui, sem tocar no banco


def _passos():
    from erp.models import (AparelhoConfiavel, ConfigFiscal, ContaBancaria, EpiEntrega, Equipamento, OrdemServico,
                            PushInscricao, Treinamento, Usuario)
    from erp.services import correio, correspondencia, saude
    from erp.util import ZERO  # noqa: F401

    def rotinas_ok(e, u):
        r = saude.estado("rotinas")
        from erp.models import agora_utc
        return bool(r) and r["em"] > agora_utc() - timedelta(hours=3)

    def ping_ok(e, u):
        return bool(ULTIMO_PING["em"]) and time.time() - ULTIMO_PING["em"] < 20 * 60

    def fiscal(campo):
        def f(e, u):
            c = ConfigFiscal.query.first()
            return bool(c and getattr(c, campo))
        return f

    return [
        # (chave, título, por que, link, essencial, feito?, quem vê)
        ("empresa", "Dados da empresa", "CNPJ, endereço e cidade: vão nas propostas, notas e data book.", "/fiscal/config",
         True, fiscal("cnpj"), lambda u: u.pode("config")),
        ("equipe", "Cadastrar a equipe", "Cada um com o seu usuário e o que pode ver (oficina, compras, financeiro).",
         "/config/usuarios", True, lambda e, u: Usuario.query.filter_by(ativo=True).count() >= 2, lambda u: u.pode("config")),
        ("celular", "Notificações no seu celular", "Instale o app e ative os avisos: OS atrasada, contas do dia, resumo da semana.",
         "/avisos", True, lambda e, u: PushInscricao.query.filter_by(usuario_id=u.id).count() > 0, lambda u: True),
        ("caixa", "Saldo do caixa", "Informe o saldo de hoje (ou importe o extrato) para a previsão de caixa acertar.",
         "/financeiro/previsao", True,
         lambda e, u: e.caixa_saldo is not None or ContaBancaria.query.filter(ContaBancaria.saldo.isnot(None)).count() > 0,
         lambda u: u.pode("financeiro")),
        ("metas", "Metas do mês", "Meta de faturamento e margem desejada: o painel do dono mostra se está no ritmo.",
         "/dono", True, lambda e, u: e.meta_faturamento is not None, lambda u: u.pode("config")),
        ("pix", "Chave PIX da empresa", "Cada parcela a receber ganha QR code e copia e cola, também no portal do cliente.",
         "/config/cobranca", True, lambda e, u: bool(e.pix_chave), lambda u: u.pode("config")),
        ("rotinas", "Rotinas automáticas rodando", "Avisos, baixas do Asaas, régua de cobrança, resumo e cópia dependem delas.",
         "/config/saude", True, rotinas_ok, lambda u: u.pode("config")),
        ("uptime", "UptimeRobot mantendo o sistema acordado",
         "Crie o monitor em uptimerobot.com chamando /ping a cada 5 minutos (pode levar 5 min para aparecer aqui).",
         "/config/saude", True, ping_ok, lambda u: u.pode("config")),
        ("custo_hora", "Custo-hora da oficina", "Base do orçamento de mão de obra e da margem real das OS.",
         "/financeiro/custo-hora", False, lambda e, u: e.custo_hora is not None, lambda u: u.pode("financeiro")),
        ("regua", "Régua de cobrança", "Lembretes antes e depois do vencimento, por e-mail ou WhatsApp.", "/financeiro/regua",
         False, lambda e, u: bool(e.regua_ligada), lambda u: u.pode("financeiro")),
        ("historico", "Importar as OS antigas", "Com valor e peso: o orçamento por kg, o DRE e o painel ganham base desde já.",
         "/importar?tipo=os", False, lambda e, u: OrdemServico.query.filter_by(status="encerrada").count() >= 5,
         lambda u: u.pode("os")),
        ("codigo", "Código rápido no celular da oficina", "A equipe entra só com um código de 4 a 6 números.",
         "/config/minha-senha", False, lambda e, u: AparelhoConfiavel.query.filter_by(ativo=True).count() > 0, lambda u: True),
        ("maquinas", "Máquinas e instrumentos", "Manutenção preventiva e calibração, com aviso do que vence.", "/maquinas/",
         False, lambda e, u: Equipamento.query.count() > 0, lambda u: u.pode("os") or u.pode("almoxarifado")),
        ("sst", "EPI e treinamentos", "Ficha de EPI com assinatura e treinamentos (NR) com validade.", "/seguranca/",
         False, lambda e, u: EpiEntrega.query.count() + Treinamento.query.count() > 0,
         lambda u: u.pode("os") or u.pode("almoxarifado")),
        ("certificado", "Certificado digital A1", "Para emitir NF-e e NFS-e.", "/fiscal/config", False, fiscal("certificado"),
         lambda u: u.pode("config")),
        ("ia", "IA ligada", "Leitura de boletos, projetos e listas, proposta com IA, Pergunte ao ERP (chave da Anthropic no Render).",
         "", False, lambda e, u: correspondencia.ia_ligada(), lambda u: u.pode("config")),
        ("email", "E-mail do sistema", "Resumo da semana e régua de cobrança por e-mail (variáveis SMTP no Render).", "",
         False, lambda e, u: correio.ligado(), lambda u: u.pode("config")),
    ]


def lista(u):
    from erp.models import Empresa, db
    e = db.session.get(Empresa, u.empresa_id)
    saida = []
    for chave, titulo, porque, link, essencial, feito, pode in _passos():
        if not pode(u):
            continue
        try:
            ok = bool(feito(e, u))
        except Exception:
            ok = False
        saida.append({"chave": chave, "titulo": titulo, "porque": porque, "link": link, "essencial": essencial, "feito": ok})
    essenciais = [p for p in saida if p["essencial"]]
    return {"passos": saida, "feitos": sum(1 for p in saida if p["feito"]), "total": len(saida),
            "faltam_essenciais": [p for p in essenciais if not p["feito"]]}


AJUDA = {
    "regua": ["Liga os lembretes de cobrança: antes, no dia e depois do vencimento.",
              "Quem tem e-mail recebe sozinho; quem não tem aparece aqui com o botão do WhatsApp.",
              "\"Não lembrar este cliente\" pausa um cliente em negociação."],
    "previsao": ["Saldo de hoje + o que vai entrar − o que vai sair, semana a semana (13 semanas).",
                 "Sem extrato importado, informe o saldo de hoje no fim da tela.",
                 "Se uma semana ficar negativa, a tela mostra o que fazer antes (cobrar, negociar, faturar)."],
    "ler_conta": ["Tire a foto do boleto ou da nota (ou mande o PDF): a IA preenche fornecedor, valor e vencimento.",
                  "Boleto com código de barras conferido: o valor e o vencimento vêm dele.",
                  "Confira e lance; a foto fica guardada na conta (📎)."],
    "nfse": ["Nota de serviço pelo emissor nacional, com o certificado A1 da empresa.",
             "Configure o código do serviço e a alíquota com o contador e teste em produção restrita.",
             "Da OS: Faturamento → Emitir NFS-e (valor e descrição já vêm preenchidos)."],
    "certificados": ["Cadastre o certificado da usina de cada lote (corrida) que chega.",
                     "Na saída do almoxarifado, escolha a corrida: o certificado fica ligado à OS e entra no data book.",
                     "Pelo portal do fornecedor, o próprio fornecedor manda o certificado."],
    "maquinas": ["Cadastre máquinas (preventiva) e instrumentos (calibração) com o prazo em dias.",
                 "Lance a última manutenção/calibração: o próximo vencimento é calculado sozinho.",
                 "Instrumento reprovado fica parado e sai do data book."],
    "sst": ["Abra a ficha do colaborador e registre a entrega de EPI com a assinatura dele na tela.",
            "Registre os treinamentos (NR-35, NR-12...) com a validade e o certificado.",
            "O painel mostra o que vence em 30 dias; às segundas vai aviso no celular."],
    "visitas": ["Na obra, pelo celular: o que o cliente quer, medidas, fotos e croqui. Funciona sem internet.",
                "Depois: \"Abrir OS com esta visita\" leva fotos e croqui para os anexos.",
                "A visita entra no orçamento por kg e na proposta com IA."],
    "agenda": ["Marque quem vai, escolha a OS (ou escreva Oficina/Folga), os dias, o carro e a hora de saída.",
               "Avisa carro em dois lugares e OS com entrega na semana sem ninguém escalado.",
               "Ligue cada colaborador ao usuário dele: na véspera, às 17h, chega a agenda no celular."],
    "chamados": ["O cliente abre chamado pelo portal (link de acompanhamento), com fotos; você recebe aviso no celular.",
                 "Responda (o cliente vê no portal) e, se precisar, abra a OS de atendimento.",
                 "\"Oferecer manutenção\" lista as obras fazendo aniversário ou com a garantia acabando."],
    "capacidade": ["Capacidade = quem está na produção × horas por pessoa, menos folga, férias e curso da agenda.",
                   "A fila trabalha as OS pela data de entrega e estima quando cada uma termina: as vermelhas vão atrasar.",
                   "Para uma proposta nova, informe as horas (ou o peso) e veja o prazo realista.",
                   "Só entram OS com mão de obra orçada; o que já foi apontado sai da conta."],
    "soldagem": ["Cadastre as EPS (procedimentos) e o RQS de cada soldador, com o certificado.",
                 "A qualificação vale enquanto o soldador usa o processo: cada solda registrada na OS renova os 6 meses.",
                 "Na OS, em Qualidade, registre quem soldou cada junta: só aparece quem está qualificado.",
                 "O data book lista as soldas, os soldadores e anexa os certificados e as EPS.",
                 "Consumíveis: marque o eletrodo/arame do estoque; os lotes são os certificados do material. Eletrodo "
                 "básico só fica liberado com a secagem registrada na estufa."],
    "pessoas": ["Informe a admissão de cada um: as férias são calculadas pelos períodos (12 meses de trabalho dão 30 "
                "dias, a tirar nos 12 meses seguintes; depois disso, pagas em dobro).",
                "Registre os exames (ASO): o sistema avisa antes do próximo periódico.",
                "Holerites: suba o PDF único do contador e cada página vai para o dono do nome; ele vê no Meu espaço."],
    "documentos": ["Cadastre alvará, AVCB, certidões (CND, CRF do FGTS, CNDT), seguros e licenças com o vencimento.",
                   "Às segundas, aviso no celular do que vence em 30 dias. Ao renovar, cadastre o novo com o mesmo nome."],
    "ferramentas": ["Cadastre as ferramentas e, na entrega, o técnico assina na tela.",
                    "Na devolução, marque o estado: danificada vai para manutenção, perdida sai do estoque.",
                    "O termo de cautela em PDF (clique no nome) lista o que está com cada um, com as assinaturas."],
    "despesas": ["O técnico tira a foto do recibo no Meu espaço; a IA lê valor, data e estabelecimento.",
                 "Confira a foto, corrija se precisar e aprove: vira conta a pagar (o reembolso) e, se tiver OS, custo dela.",
                 "Recusou? O técnico recebe o motivo no celular."],
    "treino": ["Crie o treino, passe o e-mail da função e a senha para cada pessoa e deixe praticarem à vontade.",
               "Antes de começar de verdade (etapa 1 do cronograma), apague o treino."],
    "contador": ["O pacote junta os XML das notas e uma planilha com contas pagas e recebidas, extrato, horas, férias "
                 "e admissões do mês.",
                 "Com o e-mail do contador e o envio ligado, o mês anterior vai sozinho no dia 1 (precisa do SMTP)."],
    "apontar": ["Escolha a OS, quem trabalhou e as horas (2,5 ou 2:30). Lance no fim de cada dia.",
                "As horas viram custo da obra e mostram se ela está dentro do orçado.",
                "Sem sinal na obra? Use o modo campo: guarda no celular e envia depois."],
    "campo": ["Funciona sem internet: lance horas e saídas de material normalmente.",
              "O que você lança fica guardado no celular (aba Fila) e sobe sozinho quando o sinal voltar.",
              "Abra esta tela com internet antes de sair para a obra: ela guarda as OS e os materiais do dia."],
    "agenda_minha": ["Onde você trabalha nos próximos dias: a obra, o carro e a hora de saída.",
                     "Na véspera, às 17h, a agenda do dia seguinte chega no celular."],
    "saida": ["Busque o material pelo nome ou leia o código de barras com a câmera.",
              "Escolha a OS e quem está retirando: o custo vai para a obra e o saldo do estoque baixa.",
              "Voltou material da obra? Use Devolução. Em barras e chapas, use os retalhos antes do material novo."],
    "os_lista": ["Uma OS para cada obra ou serviço, com o cliente e a previsão de entrega.",
                 "Abra a OS para ver o diário, o material, as horas, os anexos, o faturamento e a qualidade."],
    "os_ver": ["O resumo da obra: o que já foi gasto, o diário e os anexos.",
               "Pelos botões: orçamento e proposta, qualidade (data book), diário de obra (RDO) e faturamento."],
    "orcamento": ["Lance material, mão de obra (em horas) e terceiros: sai o preço sugerido pela margem desejada.",
                  "O realizado vem sozinho das horas apontadas, das saídas de material e das despesas aprovadas.",
                  "Na proposta, use o prazo pela capacidade e mande o link para o cliente aprovar pelo celular."],
    "cronograma": ["As OS abertas pela semana de entrega, com as horas que ainda faltam.",
                   "Mude a previsão aqui mesmo. Para saber o que vai atrasar, veja a Capacidade da oficina."],
    "compras": ["Os pedidos de compra, do rascunho ao recebido. Todo pedido fica ligado a uma OS (ou à OS interna).",
                "Quando o material chegar, importe a nota do fornecedor: ele entra no estoque com o custo certo."],
    "compras_ver": ["Itens, preços e condição do pedido. Mande o link ao fornecedor para ele confirmar o prazo e "
                    "mandar a nota e o certificado.",
                    "Quando chegar, registre o recebimento."],
    "cotacoes": ["Compare os preços de vários fornecedores antes de comprar.",
                 "A IA lê a lista do cliente e o orçamento que o fornecedor mandou; escolha o melhor de cada item e "
                 "gere o pedido."],
    "entradas": ["As notas dos fornecedores: importe o XML ou busque as notas novas na SEFAZ.",
                 "Ao dar entrada, o material vai para o estoque com o custo da nota e as parcelas para o contas a pagar."],
    "financeiro": ["Contas a pagar e a receber. Boleto ou nota chegou? Lance pela foto em Ler conta.",
                   "Dê baixa no que foi pago no mesmo dia, ou importe o extrato do banco.",
                   "A conta a receber da obra nasce no faturamento da própria OS."],
    "alertas": ["O que precisa de atenção: contas vencidas e as que vencem em 7 dias, e OS encerradas sem faturar."],
    "estoque": ["O saldo de cada material. O que está abaixo do mínimo aparece em destaque.",
                "Ajuste e inventário ficam com o almoxarife, e toda mudança fica registrada."],
    "retalhos": ["As sobras de barra e chapa guardadas, com o tamanho e o lugar.",
                 "O plano de corte usa os retalhos antes do material novo."],
    "corte": ["Informe as peças a cortar: o sistema distribui nas barras e retalhos com a menor sobra."],
    "rdo": ["Um por dia de obra: clima, equipe, o que foi feito, ocorrências e fotos.",
            "Mostre ao cliente na obra e peça a assinatura no celular; assinado, não muda mais.",
            "Os RDOs entram no data book e são a prova do que aconteceu na obra."],
    "eu": ["Seus holerites, férias, agenda, exames e as ferramentas que estão com você.",
           "Gastou na obra? Tire a foto do recibo aqui para o reembolso."],
    "desenhos": ["Anexe cada desenho com código e revisão. Revisão nova do mesmo código deixa a anterior obsoleta.",
                 "Diga o que mudou: a oficina recebe o aviso, com as peças que já foram cortadas pela revisão antiga.",
                 "Revisão antiga baixa com o carimbo OBSOLETO em todas as folhas."],
    "pecas": ["Cole a lista de peças do projeto (marca; descrição; quantidade; peso; desenho).",
              "Na oficina, lance quantas peças passaram por cada etapa. Uma etapa não passa da anterior.",
              "O andamento da OS é pelo peso. Lançou errado: lance a mesma etapa com número negativo."],
    "medicao": ["Para obra paga por etapa: a cada período, o % acumulado executado vira o valor a faturar.",
                "Com lista de peças, o % vem do andamento na oficina; sem ela, digite o % avaliado na obra.",
                "Imprima o boletim para o cliente aprovar e fature: vira conta a receber. Nunca passa do valor da OS."],
    "produtividade": ["Quantos kg cada pessoa lançou em cada etapa, e por hora apontada.",
                      "Só conta o avanço com \"quem fez\" preenchido e peça com peso na lista.",
                      "Use para conversar com a equipe e orçar melhor, não como único critério."],
    "romaneio": ["Marque quantas peças vão na carga: só entram as que já terminaram as etapas.",
                 "Imprima o romaneio para o motorista, ou colha a assinatura de quem recebe no celular, na obra.",
                 "Os romaneios entram no data book da OS."],
    "oficina": ["As OS abertas com lista de peças, da entrega mais próxima para a mais longe.",
                "Toque na OS para lançar o avanço das peças."],
    "implantacao": ["Confira no fim do dia: quem não entrou, quem só olhou e as OS sem hora apontada.",
                    "Cobre no dia seguinte de manhã, com o nome e o dia na mão: na primeira semana é o que cria o hábito.",
                    "Muitos ajustes de estoque no dia indicam contagem errada ou saída que não foi lançada."],
    "nc": ["Abra uma RNC quando algo sair errado. Item reprovado no checklist e ensaio de solda reprovado abrem sozinhos.",
           "Preencha na ordem: correção na peça, causa (pergunte por quê até a raiz), ação para não repetir, com "
           "responsável e prazo.",
           "Feche só depois de ver que a ação funcionou. A vencida é cobrada no celular do responsável."],
    "dono": ["O mês contra a meta, margem, resultado, caixa, quem deve e o que precisa de atenção.",
             "Cada número leva à tela com o detalhe. As metas ficam no fim da página."],
    "qualidade": ["Comece o checklist e marque cada item: conforme, não conforme (com descrição) ou não se aplica.",
                  "Tire a foto pelo celular no próprio item.",
                  "O data book junta inspeções, certificados, instrumentos, fotos e a entrega assinada."],
    "saude": ["Erros do sistema, rotinas, cópia de segurança e a checagem das telas depois de cada publicação.",
              "Quando aparecer erro, mande o \"detalhe técnico\" para quem cuida do sistema e marque como resolvido."],
    "backup": ["\"Baixar os dados\": planilha + todas as tabelas. \"Completo\": também anexos e fotos.",
               "A cópia diária automática fica no GitHub por 30 dias. Guarde uma completa no seu computador de vez em quando.",
               "Todo mês a cópia guardada é restaurada num banco separado e conferida; o resultado fica aqui e na Saúde."],
    "cobranca": ["Chave PIX: cada parcela ganha QR code e copia e cola (grátis, direto na sua conta).",
                 "Asaas (opcional): boleto/PIX com baixa automática quando o cliente paga."],
    "orcamento_rapido": ["Descreva o serviço e informe o peso do aço: o preço sai do R$/kg das OS parecidas.",
                         "Sem o peso, a IA estima pela descrição. Importe as OS antigas para ter mais base."],
    "dre": ["Uma coluna por mês: receita, custos diretos, margem, despesas e resultado.",
            "Ponto de equilíbrio: quanto faturar por mês para empatar (últimos 3 meses fechados)."],
    "auditoria": ["Quem mudou o quê: contas, OS, orçamento, compras, notas, usuários, configurações, e quem entrou.",
                  "Senhas, códigos e chaves aparecem só como \"alterado\"."],
}


def ajuda(chave):
    itens = AJUDA.get(chave)
    if not itens:
        return ""
    lis = "".join(f"<li>{escape(t)}</li>" for t in itens)
    return Markup(f'<details class="card ajuda"><summary>Como usar esta tela</summary><ul class="passos mt">{lis}</ul></details>')
