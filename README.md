# ERP próprio (multiempresa, com PDV)

ERP feito a partir da base do painel da DEPIS (custo médio, kardex, compras com recebimento, contas a pagar e a
receber, fluxo de caixa e lucro), agora como sistema separado, sem a loja online, para várias empresas.

## Rodar no computador (Windows)
```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
flask --app wsgi init-db
flask --app wsgi demo            # opcional: empresa de exemplo (demo@erp.local / demo12345)
flask --app wsgi run --port 5050
```
Abra http://127.0.0.1:5050. Nova empresa: botão "Criar conta" ou `flask --app wsgi criar-empresa`.

A demonstração é uma metalúrgica (senha de todos `demo12345`): `demo@erp.local` (dono), `supervisor@erp.local`,
`almox@erp.local`, `compras@erp.local` e `financeiro@erp.local`. O comando `demo` também grava em `exemplos/` uma
NF-e de fornecedor (`nfe_fornecedor_aco.xml`) e um extrato (`extrato_c6.ofx`) para testar as importações.
`python exemplos/gerar_ficticios.py` gera em `exemplos/ficticios/` notas e extratos fictícios mais difíceis (usina
em mm e kg, revenda abreviada com bitola #, caixa C/25, nota de outro CNPJ, sem protocolo, NFC-e, XML quebrado,
ZIP com repetida, OFX do Itaú com vírgula e do C6 em XML), que também rodam nos testes (`tests/test_ficticios.py`).

## Almoxarifado e produção (OS)
- **Ordens de serviço**: abertura (de cliente ou interna, para reposição do almoxarifado), diário de bordo com tudo o
  que entrou e saiu, anotações, encerramento e **resumo de materiais** impresso: comprado para a OS, retirado,
  devolvido, consumo, custo e saldo final de cada material.
- **Saída de material**: só almoxarife, supervisor, gerente e dono lançam. Cada saída guarda a OS, quem retirou e
  quem lançou. Não deixa o saldo ficar negativo.
- **Troca**: produto marcado "troca" (disco de corte, luva) só sai com o item gasto devolvido, conferido na hora.
- **Matéria-prima e consumível** separados. Aço longo (perfil, cantoneira, barra, tubo) fica em metros; chapa em m²
  ou kg. Com o peso (kg/m ou kg/m²; para chapa, basta a espessura) e o tamanho da barra/chapa inteira, o sistema
  converte o que vem na nota (kg, barra, chapa, peça). A sobra do corte vira **retalho** (com medida e local),
  que continua no saldo e pode ser usado na próxima saída.
- **Auditoria do estoque**: valor total por tipo, maiores valores (onde costuma estar o saldo fictício), saldo
  negativo, saldo que não bate com o kardex (com acerto pelo kardex), custo médio fora do normal (unidade errada)
  e itens parados há 6 meses.

## Painel inicial
Indicadores por área; cada pessoa vê só os blocos do seu papel.
- **Produção** (quem vê OS): OS abertas, atrasadas (previsão vencida) e com entrega em 7 dias, encerradas no mês.
- **Resultado das OS** (supervisor, gerente, dono, financeiro): faturado no mês, margem real das OS encerradas no
  mês, quanto falta faturar e as OS abertas com custo acima do orçado.
- **Caixa** (financeiro): saldo nos bancos, caixa previsto em 30 dias, recebido e pago no mês, a receber e a pagar
  (em aberto, vencido, próximos 7 dias) e o aviso de caixa negativo.
- **Compras**: pedidos em aberto, notas de fornecedor a lançar e cotações abertas. Mais o estoque abaixo do mínimo
  e, com o módulo ligado, as vendas.

## Orçado × realizado por OS
Na OS, botão **Orçado × realizado** (supervisor, gerente, dono e financeiro). Nada é fixo no sistema: tudo é digitado
e editável em cada OS.
- **Orçamento**: linhas de material, mão de obra (horas × valor da hora), serviços de terceiros e outros custos.
- **Taxas**: quantas quiser, cada uma com nome, % e se incide **sobre o custo** (ex.: despesas administrativas) ou
  **sobre a venda** (ex.: impostos, comissão). Dá para copiar as taxas de outra OS e ajustar.
- **Margem desejada** e **valor de venda combinado**. Preço sugerido = custo com as taxas sobre o custo ÷ (1 − taxas
  sobre a venda − margem). Sem valor combinado, vale o sugerido.
- **Realizado**: o material retirado do almoxarifado entra sozinho (retiradas menos devoluções, pelo custo da
  saída); horas trabalhadas, terceiros e outros custos são lançados na OS (ficam no diário de bordo).
- **Comparação** por grupo (orçado, realizado, diferença e % do orçado), as mesmas taxas aplicadas ao realizado e o
  resultado (venda − custos − taxas) com a margem orçada e a real.

## Anexos, reservas, plano de corte e cronograma
- **Anexos na OS**: fotos (direto da câmera do celular), desenhos (PDF, DWG, DXF), planilhas e documentos. Ficam no
  banco (o disco do Render é temporário); fotos acima de 2000 px são reduzidas. 10 MB por arquivo, 150 MB por OS.
  Supervisor, gerente, dono e almoxarife enviam; apaga o supervisor ou quem enviou, no mesmo dia.
- **Orçamento → cotação**: a linha de material do orçamento pode apontar para um produto do cadastro (descrição,
  unidade e custo se preenchem); "Gerar cotação de compra do material" cria a cotação da OS, por padrão só com o que
  falta no estoque livre.
- **Reserva de material**: separa saldo de um produto para uma OS (à mão ou "Reservar o material do orçamento"); as
  outras OS só retiram o livre, a retirada da própria OS consome a reserva, e encerrar ou cancelar libera. Os saldos
  do estoque mostram o reservado e o livre.
- **Plano de corte** (Produção > Plano de corte): para aço longo, a partir da lista de peças, usa primeiro os
  retalhos e depois barras inteiras para sobrar menos; mostra cada barra, sobras que viram retalho, perda,
  aproveitamento e quantas barras comprar. Espessura do corte e sobra mínima são informadas a cada plano.
- **Cronograma** (Produção > Cronograma): OS abertas por semana de entrega, atrasadas no topo, horas orçadas × feitas,
  carga da semana e, com a capacidade informada, o aviso de semana acima da capacidade. O supervisor muda a previsão
  ali mesmo.

## Apontamento de horas (celular)
Menu Produção > **Apontar horas** (supervisor, gerente, dono e almoxarife), feito para usar no celular: OS aberta,
quem trabalhou, horas (`2,5`, `2:30`, `2h30` ou `45min`), dia e o que foi feito. Cada apontamento vira custo
realizado de mão de obra na OS (entra no orçado × realizado e na margem) e fica no diário da OS. O **valor da hora**
fica no cadastro de cada colaborador (editável na mesma tela por supervisor, gerente e dono, que também podem
informar outro valor num apontamento); o almoxarife aponta sem ver valores, até 7 dias para trás, e apaga só o
próprio apontamento do dia.

## Proposta para o cliente (PDF)
No **Orçado × realizado** da OS, bloco **Proposta para o cliente**: escopo do fornecimento, prazo de entrega,
condições de pagamento, validade (dias), garantia e observações, todos livres e salvos na OS. **Gerar PDF** monta a
proposta com os dados da empresa (da configuração fiscal, se preenchida), do cliente, o objeto, o valor de venda e as
condições, com espaço para o aceite. Custos, taxas e margem nunca aparecem. A geração fica no diário da OS.

## Menu por seções
- O menu lateral mostra só as **seções** (Produção, Vendas, Estoque, Compras, Financeiro, Nota fiscal, Configurações,
  Aplicativo), mais Painel e Pergunte ao ERP. Cada seção abre uma página com as opções em **cartões** (ícone, descrição
  e números úteis: OS atrasadas, cotações abertas, pedidos a receber, contas vencidas...). Cada pessoa vê só o que a
  permissão dela deixa; seção com uma opção só leva direto a ela. A seção da tela aberta fica destacada e o topo mostra
  "← Seção" para voltar. Tudo vem de `erp/menu.py`.

## Pergunte ao ERP (assistente de IA)
- Menu → **Pergunte ao ERP**: perguntas em português ("quais OS estão atrasadas?", "quanto tenho a receber esta
  semana?", "quanto paguei na última cantoneira?"). A IA usa ferramentas **só de consulta** (OS, margem, estoque,
  histórico de preço, compras, financeiro, propostas), apenas as que a permissão do usuário libera, e responde com os
  números e os **links das telas**. Nunca altera dados. Precisa de `ANTHROPIC_API_KEY`.

## Acompanhamento da obra pelo cliente
- Na OS, **Criar link para o cliente** (WhatsApp ou copiar): o cliente vê, sem login, a **etapa** (projeto, material,
  fabricação, pintura, montagem, pronto, entregue), a previsão, as **fotos e documentos marcados "Mostrar ao cliente"**
  nos anexos e as anotações do diário marcadas "mostrar ao cliente". Custos, valores, materiais e o resto do diário não
  aparecem.
- Na entrega, quem recebe **assina na tela** com o dedo; sai o **termo de entrega em PDF** com a assinatura, nome,
  data, hora e IP (guardado nos anexos e visível ao cliente) e quem cuida das OS recebe a notificação.

## Aceite da proposta pelo link
- No orçamento da OS, **Enviar para o cliente aprovar** salva os textos e prepara um link (WhatsApp, e-mail ou copiar)
  com o valor de agora. O cliente abre **sem login**, vê escopo, valor, prazo, pagamento, garantia e validade, baixa o
  PDF e **aprova** (marcando "li e aprovo") ou **recusa** com motivo. Ficam registrados nome, CPF/cargo, data, hora e
  IP; quem cuida das OS e de vendas recebe a notificação no celular.
- Ao aprovar: o valor de venda fica fixado (se ainda não tinha), o material do orçamento é **reservado** e abre a
  **cotação do que falta** comprar. A tela mostra se o cliente já abriu, se a validade passou e se o valor da OS
  mudou depois do envio. Recusada, dá para ajustar e mandar de novo (link novo; o antigo deixa de valer).

## Funil de propostas
- Produção → **Funil de propostas** (quem cuida das OS e vendas): as OS de cliente no período, em colunas por etapa
  (em orçamento, enviada, aberta pelo cliente, vencida, aprovada, recusada), com o **funil acumulado** (oportunidades →
  enviadas → vistas pelo cliente → aprovadas), **taxa de aprovação** (em quantidade e em valor), **valor aguardando o
  cliente**, **tempo médio até a resposta**, **motivos de recusa** e a conversão **por cliente**.
- Resposta que veio por telefone, e-mail ou pessoalmente: no orçamento da OS, "O cliente respondeu por telefone..." →
  Aprovou/Recusou (com observação). Aprovar dispara o mesmo que pelo link (valor fixado, reserva e cotação).

## Custo-hora real da oficina
- Financeiro → **Custo-hora da oficina**: (folha e encargos + despesas fixas + outros custos do mês) ÷ horas
  apontadas, nos últimos 1 a 12 meses completos. As contas a pagar entram por categoria (a tela sugere pelo nome e
  você marca o que é folha e o que é despesa fixa); compras de material ficam de fora. Outros custos (pró-labore,
  depreciação) entram por mês.
- Mostra a **ocupação** (horas apontadas ÷ horas disponíveis da equipe), o custo-hora com 100% de ocupação e compara
  com o valor da hora dos colaboradores, dos apontamentos e da mão de obra nos orçamentos abertos (avisa se o
  orçamento está abaixo do custo real).
- **Usar como custo-hora**: vale no apontamento de quem não tem valor da hora próprio e nas linhas de mão de obra do
  orçamento deixadas sem valor; opcionalmente troca o valor da hora de todos os colaboradores.

## Margem por OS
Menu Produção > **Margem por OS** (supervisor, gerente, dono e financeiro): todas as OS do período lado a lado, com
receita (o faturado ou, sem faturamento, o valor de venda), custo orçado e realizado, % do orçado, resultado e margem
real, com a margem orçada e o desvio em pontos percentuais. Filtros por período de abertura, situação, cliente, só
com estouro de custo e OS internas; ordem pela pior margem, maior estouro ou menor resultado. Totais, agrupamento
por cliente e planilha Excel. Os números são os mesmos do Orçado × realizado de cada OS.

## Faturamento da OS
Na OS, bloco **Faturamento** (dono, gerente e financeiro; o financeiro passa a ver as OS). Gera as contas a receber
do cliente, ligadas à OS, de uma vez ou em partes (sinal, medições, saldo): valor, prazos (`30/60/90`; vazio = à
vista), data, forma e nº da nota. O total faturado não passa do valor de venda do orçamento e respeita o limite de
crédito do cliente. Parcela em aberto pode ser cancelada; a recebida, só depois de estornar a baixa. No orçado ×
realizado, a receita realizada é o valor faturado. Os **alertas do financeiro** listam as OS encerradas sem faturar.
A nota de serviço (NFS-e) ainda não é emitida pelo sistema: registre o número no campo NF.

## Compras, cotação e notas de fornecedor
- **Toda compra é de uma OS** (para estoque, use a OS interna). Lista de orçamento colada → **cotação** com vários
  fornecedores → matriz com o menor preço de cada item, total por fornecedor, frete, prazo → **pedidos de compra**
  gerados um por fornecedor vencedor, já na OS.
- **Descrição técnica padrão** no produto (ex.: `CANTONEIRA L 1" X 1/8" ASTM A36 6M`) e norma. A nota do fornecedor
  pode dizer "BARRA L 1X1/8 A36": o sistema entende as abreviações e as medidas, sugere o produto e aprende
  (código e descrição do fornecedor + fator de conversão) para a próxima nota entrar sozinha.
- **Importação do XML** (arquivo .xml ou .zip) ou **direto da SEFAZ** (distribuição DF-e com o certificado A1: as
  notas emitidas contra o CNPJ; para as que vêm só em resumo, o sistema registra a ciência da operação e baixa o
  XML). Na conferência você confirma produto e fator; a entrada dá estoque, custo médio (com IPI, ST, frete e
  desconto da nota), contas a pagar pelas duplicatas e liga tudo à OS (e ao pedido, se houver).
- **IA (opcional)**: com `ANTHROPIC_API_KEY` no `.env`, os itens em dúvida podem ser sugeridos pelo Claude (só
  entre os produtos do cadastro; você confirma) e a cotação ganha uma análise escrita. Sem a chave, tudo funciona
  com a correspondência por regras. O modelo é `claude-opus-5-5` (troque com `IA_MODELO`). Só a descrição dos itens
  e da cotação vai para a Anthropic.

## Aplicativo (instalar no celular e no computador)
- O ERP é um **aplicativo instalável (PWA)**: no Android (Chrome) aparece "Instalar app"; no iPhone (Safari),
  Compartilhar → "Adicionar à Tela de Início"; no computador (Chrome/Edge), o ícone de instalar na barra de endereço.
  Passo a passo na página **/app** (menu → Instalar o app). Abre em tela cheia, com ícone próprio e atalhos (segurando
  o ícone: Apontar horas, OS, Saída de material, Cotações).
- No celular, **barra de atalhos embaixo** (Início, OS, Horas, Saída ou Cotações, conforme a permissão, e Menu); o
  nome do usuário, a senha e o Sair ficam no fim do menu.
- Sem internet, aparece a tela **"Sem conexão"**. Só estilo, scripts e ícones ficam guardados no aparelho; nenhuma
  página com dados da empresa. A cada publicação o app troca os arquivos sozinho (versão pelo commit do Render).
- Ícones em `erp/static/app/` (gerados por `scripts/gerar_icones.py`).
- **Câmera**: na OS, **Tirar foto** abre a câmera e envia direto para os anexos (a foto é reduzida). **Ler código**
  (saída de material, modo campo e cadastro do produto) lê código de barras e QR pela câmera: o código exato (EAN ou
  código interno) já abre o material. Usa o leitor do navegador e, onde ele não existe (iPhone), a biblioteca ZXing
  (MIT) guardada em `erp/static/vendor/` (funciona também sem internet no modo campo).
- **Notificações no celular** (menu → Notificações): cada pessoa toca em "Ativar notificações" no próprio aparelho e
  escolhe o que quer receber: **fornecedor respondeu a cotação**, **a IA terminou de ler** (lista do cliente, projeto),
  **OS atrasadas** e **contas vencendo hoje / vencidas** (estes dois uma vez por dia, a partir das 7h, pelas rotinas
  de hora em hora). Cada aviso só vai para quem tem a área (compras, OS, financeiro). Tocar na notificação abre a
  tela certa. Padrão Web Push, sem serviço pago e sem configurar nada: a chave do servidor vem da `SECRET_KEY` (se
  ela mudar, é preciso ativar de novo); `VAPID_PRIVATE_KEY` troca por outra. Só o aparelho lê o texto (cifrado).
  No iPhone, só com o app instalado na Tela de Início (iOS 16.4+). Aparelho que desinstalou some da lista sozinho.
- **Modo campo (sem internet)** em `/campo` (menu → Modo campo, ou o atalho do ícone): **apontar horas** e **saída /
  devolução de material** funcionam sem sinal. A tela fica guardada no aparelho; a lista de OS abertas, colaboradores e
  materiais é baixada sempre que há internet. Cada lançamento entra numa **fila no aparelho** e sobe sozinho quando a
  conexão volta (ou em "Enviar agora"), com um código único: reenviar não lança em dobro. Passa pelas mesmas regras da
  tela normal (OS aberta, saldo, troca, reserva); o que for recusado aparece na fila com o motivo. O lançamento fica
  marcado "lançado sem internet em dd/mm hh:mm". Retalho e sobra com medida, só na tela normal. Ao sair do sistema, as
  listas são apagadas do aparelho; a fila de cada usuário fica até ser enviada.

### Pedido de preço automático (link para o fornecedor)
- Na cotação, card **Pedir preço aos fornecedores**: cada fornecedor tem um **link próprio**. Botão **WhatsApp** abre a
  conversa com a mensagem e o link prontos (pelo celular do cadastro); **E-mail** abre o e-mail pronto, ou envia sozinho
  se o SMTP estiver configurado (`SMTP_HOST`, `SMTP_USUARIO`, `SMTP_SENHA`; Gmail com "senha de app"), com
  "Enviar por e-mail a todos". Também dá para copiar o link.
- O fornecedor abre o link **sem login** e vê só os itens (nada do cliente, da OS ou do preço dos outros). Ele **digita**
  preço por unidade, IPI, frete, pagamento, entrega e validade, ou **envia o orçamento dele** (PDF, foto, planilha) e a
  IA lê, converte para a unidade do estoque e preenche. Pode corrigir enquanto a cotação estiver aberta.
- Os preços caem direto na matriz, marcados **fornecedor** ou **IA** (com "como cotou", ex.: R$ 90,00 a barra). A
  situação de cada um aparece na cotação (enviado, abriu o link, respondeu) e na lista de cotações (respostas 2/3).
- Resposta que chegou **por fora** (WhatsApp, e-mail): envie o arquivo ou cole o texto na linha do fornecedor e a IA lê.
- O link deixa de aceitar resposta quando a cotação é fechada. O orçamento enviado fica nos anexos da OS.

### Projeto do cliente lido pela IA (levantamento de material)
- Na OS, botão **Projeto (IA)**: envie o desenho em PDF ou foto (ou escolha um que já está nos anexos). A IA faz o
  levantamento: posição (P1, V2, CH-3), peças, comprimento, largura e peso de cada material, usando a lista de
  materiais do desenho ou, sem ela, as vistas e as marcas. Mostra um resumo da obra e os **pontos para conferir**
  (cota ilegível, quantidade presumida). DWG/DXF: exporte em PDF no AutoCAD.
- Cada material é ligado ao cadastro (regras + IA nos casos em dúvida) e convertido para a unidade do estoque:
  peças × comprimento = metros (ou kg, se o perfil é controlado em kg), chapa = m² ou kg. Peso da estrutura pelo
  peso cadastrado (ou o do desenho) e custo do material pelo custo do cadastro. Peças e medidas podem ser corrigidas
  na tela; o que não tiver produto fica pendente.
- Com um botão: **levar para o orçamento** da OS (uma linha por produto, com o custo atual; de novo, atualiza sem
  duplicar), **plano de corte** de cada perfil (as peças já vão preenchidas) e **cotação de compra** (só o que falta
  no estoque, se quiser).
- Para testar sem projeto de cliente: "Testar com o projeto de exemplo" (`erp/static/exemplos/projeto-exemplo-mezanino.pdf`,
  um mezanino 4 × 6 m fictício). Cada leitura usa créditos da Anthropic.

### Histórico de preço por material
- Cada compra recebida grava o **preço pago** por unidade do estoque (com IPI, ST e frete rateado). A referência do
  material é a **média das compras dos últimos 6 meses** (ponderada pela quantidade) ou a última compra.
- Na **cotação**, o preço pago aparece sob cada material e o preço (com IPI) **15% ou mais acima** fica em vermelho;
  **40% ou mais abaixo** pede para conferir a unidade. O aviso de "fornecedor respondeu" diz quantos itens vieram acima.
- No **produto**, gráfico do preço no tempo, última compra, referência, menor/maior e a lista de compras.
- Compras → **Histórico de preços**: a última compra de cada material contra a média anterior, do que mais subiu para
  o que mais caiu.

### IA de cotação (lista do cliente, prioridade, mais baratos, preços na internet e lojas perto)
- **Lista do cliente em PDF, foto, planilha (.xlsx), CSV ou texto**: em Compras → Cotações (ou dentro de uma
  cotação, "Lista do cliente com IA"). A IA transcreve cada material na descrição técnica (traduz apelidos como
  "L 1x1/8", "metalon", "ferro chato"), separa por etapa (estrutura, fixação, acabamento, consumível), marca o que a
  lista pede como urgente e guarda as observações gerais. Cada linha é ligada ao cadastro pelas mesmas regras da
  nota fiscal; o que ficar em dúvida a IA escolhe entre os candidatos; a unidade é convertida (12 barras = 72 m).
  O que não tiver produto seguro ou conversão fica **pendente** para você escolher; dá para tirar ou ignorar linhas.
  Opção "só o que falta" desconta o estoque livre. O arquivo fica nos anexos da OS.
- A leitura e a pesquisa rodam **em segundo plano** (levam de 1 a 5 minutos); a página se atualiza sozinha.
- **Prioridade de compra** de cada item, com o motivo: etapa (estrutura 3, fixação 2, outras 1), +2 sem estoque
  livre (+1 se cobre só parte), +1 entrega da OS em até 14 dias (+2 atrasada), +1 urgente. Alta ≥ 5, Média 3–4.
  Etapa e urgente são editáveis na matriz.
- **Onde cada item sai mais barato**: compara os fornecedores da matriz (com IPI) e os preços da internet, com a
  economia sobre a oferta mais cara.
- **Preços na internet (sob demanda)**: botão "Pesquisar preços na internet" (itens marcados ou os 15 de maior
  prioridade). A IA pesquisa em lojas brasileiras perto da região da empresa e converte para a unidade do estoque;
  cada preço tem o link da loja e é só referência. "Usar na matriz" cadastra a loja como fornecedor com aquele preço.
  Cada pesquisa usa créditos da Anthropic (busca na web + IA).
- **Lojas perto da empresa ou da obra** (botão "Lojas perto (mapa)"): aço e metais, ferragens e parafusos,
  materiais de construção, tintas, ferramentas e solda, num raio de 5 a 40 km, com desenho das posições, distância,
  telefone, link para o mapa e rota. "Pôr na cotação" cadastra a loja como fornecedor. O endereço da obra fica na OS
  (vazio = endereço do cliente). Grátis pelo **OpenStreetMap** (sem chave); com `GOOGLE_MAPS_API_KEY` (Places API
  New) usa o Google, que tem mais lojas, telefone e nota. Só o endereço procurado vai para o serviço de mapa.

## Financeiro: conciliação, saneamento e alertas
- **Conciliação bancária** pelo extrato **OFX** (C6, Itaú, qualquer banco): recebimento ou pagamento com um título
  só de mesmo valor e data próxima (ou com o nome do cliente no histórico) é baixado sozinho; o resto você concilia,
  cria como tarifa/juros ou ignora. Lançamentos repetidos não entram duas vezes.
- **Banco conectado (Open Finance pela Pluggy)**: em Conciliação bancária, cole o Client ID e o Client Secret da
  conta da empresa em dashboard.pluggy.ai e clique em "Conectar banco"; escolha o Itaú ou o C6 e autorize no app do
  banco (só leitura). Cada conta corrente vira uma conta no sistema e o extrato (90 dias na primeira vez) entra
  sozinho, com a mesma baixa automática do OFX. Para testar sem banco real, marque "banco de teste" e conecte o
  Pluggy Bank com `user-ok` / `password-ok`. Mantenha em dia agendando `flask --app wsgi rotinas` a cada hora (busca o
  extrato e atualiza a Agenda do Google).
- **Saneamento do contas a receber**: envelhecimento e títulos suspeitos (venda cancelada, parcelas que não fecham
  com a venda, duplicados, sem cliente, vencidos há mais de 180 dias, valor fora do padrão). Correção em lote
  (já recebido, indevido, valor, vencimento) com motivo obrigatório e **trilha de auditoria**.
- **Alertas**: vencidos, vencendo hoje e na semana, nº e emissão da nota de cada conta, notas de fornecedor sem
  lançar, extrato sem conciliar e o dia em que o caixa previsto fica negativo (saldo do banco + a receber − a pagar).

### Cobrança: PIX próprio e boleto/PIX pelo Asaas

Em **Configurações → Cobrança (PIX e boleto)**:

- **PIX próprio (grátis):** cadastre a chave PIX da empresa, o nome do recebedor e a cidade. Cada parcela a receber
  ganha QR code e "copia e cola" com o valor e o identificador (ex.: `OS12P34`), no padrão BR Code do Banco Central.
  O dinheiro cai direto na conta da chave; a baixa é manual ou pela conciliação bancária.
- **Asaas (opcional):** com a chave da API (fica cifrada no banco; ambiente *sandbox* para testar), o botão
  **Criar cobrança no Asaas** gera uma página de pagamento onde o cliente escolhe boleto ou PIX. Quando ele paga, as
  rotinas de hora em hora dão baixa sozinhas (o botão **Atualizar** confere na hora). O cliente precisa ter CPF/CNPJ.

Na OS (faturamento) e no contas a receber, o link **Cobrar** abre a tela da parcela (QR, copia e cola, WhatsApp).
No **portal do cliente** (link de acompanhamento da obra) aparece a seção **Pagamentos** com as parcelas em aberto.

### NFS-e (nota de serviço, padrão nacional)

Em **Nota fiscal → NFS-e (serviço)**: emissão pelo emissor nacional (Sefin Nacional), com o mesmo certificado A1 da
NF-e. A DPS é montada, assinada e enviada (gzip + base64, TLS mútuo com o certificado); a resposta traz a chave de
acesso e o número da NFS-e. DANFSe (PDF) e cancelamento (evento 101101) na tela da nota. Da OS: **Faturamento →
Emitir NFS-e** (valor e descrição já preenchidos). Configure o código de tributação nacional (ex.: 070201), a
alíquota (ou deixe a do município) e comece em **produção restrita** (teste). O município precisa usar o emissor
nacional e a empresa precisa estar habilitada no cadastro nacional.

### DRE mês a mês e ponto de equilíbrio

Em **Financeiro → DRE mês a mês**: receita (OS encerradas no mês, vendas da loja, outras receitas), impostos,
custos diretos (material e terceiros das OS, custo das mercadorias), margem de contribuição, despesas por categoria e
resultado, com média e planilha. Ponto de equilíbrio = despesas médias ÷ margem de contribuição (últimos 3 meses
fechados). A mão de obra entra pelos salários (despesas), não pelas horas apontadas.

### Régua de cobrança

Em **Financeiro → Régua de cobrança**: lembretes ao cliente antes e depois do vencimento das parcelas a receber
(padrão: 3 dias antes, no dia, 3 e 10 dias depois), com valor, PIX da empresa, link do Asaas e o link de
acompanhamento da obra. Quem tem e-mail recebe sozinho a partir das 8h (precisa do SMTP); quem não tem aparece na
lista do dia com o botão do WhatsApp com a mensagem pronta. Cada lembrete sai uma vez só; dá para pausar um cliente.

### Painel do dono

Em **Financeiro → Painel do dono** (ou o botão no Painel): faturamento do mês contra a meta e o ritmo do mês,
margem de contribuição, resultado, ponto de equilíbrio, caixa de hoje e o menor saldo previsto, quem está devendo,
produção (abertas, atrasadas, entregas), propostas na mesa e o que precisa de atenção (qualidade, compras atrasadas,
EPI/treinamentos, máquinas, estoque, contas vencidas), mais os últimos 6 meses. Metas editáveis na própria tela.

### Conta a pagar pela foto do boleto ou da nota

Em **Financeiro → Lançar conta pela foto** (ou "📸 Pela foto" em contas a pagar): foto ou PDF (até 5 de uma vez). A
IA lê fornecedor, CNPJ, valor, vencimento, parcelas da nota, linha digitável e categoria. A linha digitável do boleto
(47 dígitos) e das contas de consumo (48) é conferida pelos dígitos verificadores e manda no valor e no vencimento.
Você confere e lança; o fornecedor novo é cadastrado, conta repetida é avisada e o arquivo fica ligado à conta (📎).

### Visita técnica (funciona sem internet)

Em **Produção → Visitas técnicas → Nova visita** (no celular): cliente, contato, endereço, o que o cliente quer,
medidas, fotos (reduzidas no aparelho) e croqui desenhado com o dedo. Sem internet, a visita fica guardada no
aparelho e sobe sozinha quando a conexão volta. No sistema: **Abrir OS com esta visita** (fotos e croqui vão para os
anexos), **Orçamento rápido por kg** já com a descrição e as medidas, e a visita entra na proposta com IA.

### Proposta comercial com IA

No orçamento da OS → Proposta → **Escrever com IA**: a IA usa a descrição da OS, a visita técnica, os itens do
orçamento, o projeto do cliente e o estilo das últimas propostas da empresa, e preenche escopo, prazo, pagamento,
validade, garantia e observações (o que não está incluso). Mostra os pontos a confirmar; nada vai ao cliente sem
revisão. Custos, margem e taxas não aparecem.

### Cópia de segurança

Em **Configurações → Cópia de segurança**: baixa um ZIP com todos os dados (planilha para consulta e todas as
tabelas em JSON) ou a cópia completa com anexos, fotos e certificados. Toda madrugada o GitHub Actions
(`copia-de-seguranca`) baixa a cópia dos dados de cada empresa e guarda por 30 dias (Actions → a execução →
Artifacts), com os mesmos secrets das rotinas. Senhas, chaves de API, certificado digital e códigos dos links não vão
na cópia.

A cópia automática é guardada **cifrada** (AES-256) com a senha do secret `BACKUP_SENHA` (Settings → Secrets and
variables → Actions; 16 caracteres ou mais). Sem esse secret a cópia falha de propósito, para nunca ficar guardada
aberta. Guarde a senha também fora do GitHub (sem ela a cópia não abre). Para abrir uma cópia baixada:

    openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -in empresa_1.zip.cifrado -out empresa_1.zip

### Previsão de caixa (13 semanas)

Em **Financeiro → Previsão de caixa**: saldo de hoje (das contas bancárias pelo último extrato, ou informado à mão)
mais o que vai entrar (parcelas, vencidas em atraso, OS a faturar e, se quiser, propostas pela taxa de aprovação)
menos o que vai sair (contas, pedidos de compra enviados pela condição de pagamento e despesas fixas ainda não
lançadas, pela média dos 3 últimos meses). Mostra a primeira semana abaixo do mínimo (ou negativa) e o que fazer
antes: cobrar vencidas, negociar os maiores pagamentos, faturar OS. Toda segunda, se houver aperto, aviso no celular.

### Portal do fornecedor (pedido de compra)

No pedido de compra enviado, **Mandar o link pelo WhatsApp**: o fornecedor abre o pedido sem login, confirma o prazo
de entrega, manda o XML da nota (cai em Notas de fornecedores, já ligado ao pedido; nota de outro CNPJ é recusada) e
os certificados da usina de cada material (entram na rastreabilidade). Compras recebe aviso; pedido que passa do
prazo vira aviso de manhã, aparece em **Compras → Atrasadas** e na OS.

### Rastreabilidade do material (certificados da usina)

Em **Estoque → Certificados de material**: cadastre o certificado de cada corrida/lote que chega (norma, usina,
nota de entrada e o PDF ou foto). Na **saída do almoxarifado**, escolha a corrida: o certificado fica ligado à OS
(também dá para ligar à mão). Na tela de Qualidade da OS aparecem os certificados e os materiais ainda sem
certificado; o **data book** traz a tabela de rastreabilidade e anexa os PDFs dos certificados no fim.

### Máquinas e calibração

Em **Produção → Máquinas e calibração**: cadastro de máquinas (manutenção preventiva) e instrumentos de medição
(calibração), com periodicidade, histórico, certificado/nota, custo (pode virar conta a pagar em Manutenção) e
"parado" (reprovado na calibração ou quebrado). Painel do que vence em 15 dias e aviso no celular às segundas. Os
instrumentos com calibração válida entram no data book.

### Inspeção de qualidade e data book

Na OS, **Qualidade** abre o checklist por etapa (corte, solda, dimensional, pintura, montagem — o modelo é
editável), com resultado, medida, observação, foto pelo celular e quem inspecionou. Não conformidade exige descrição
e fica no diário até ser corrigida. **Data book (PDF)** junta capa, inspeções, materiais aplicados, fotos,
documentos e a entrega assinada; pode ser liberado no portal do cliente.

### Segurança do trabalho (EPI e treinamentos)

Em **Produção → Segurança do trabalho**: ficha de cada colaborador com a entrega de EPI (CA, quantidade, motivo e
assinatura com o dedo na tela), prazo de troca e devolução; treinamentos (NR-35, NR-12, NR-10...) com validade e o
certificado. O painel mostra o que está vencido ou vence em 30 dias, e toda segunda vai um aviso no celular. A
**Ficha de EPI (PDF)** sai no modelo da NR-6, com as assinaturas.

### Orçamento rápido por kg

Em **Produção → Orçamento rápido por kg**: informe a descrição e o peso do aço; o sistema pega o R$/kg das OS
encerradas mais parecidas (faturado ÷ aço consumido) e sugere o preço, a faixa usual, o custo e a margem. Sem o
peso, **Estimar peso com IA** monta a lista de peças com o peso aproximado e as premissas.

### Resumo da semana

Toda segunda, a partir das 7h, quem tem Relatórios ou Configurações recebe no celular (e por e-mail, se o SMTP
estiver configurado: `SMTP_HOST`, `SMTP_PORTA`, `SMTP_USUARIO`, `SMTP_SENHA`, `SMTP_REMETENTE`) o resumo da semana:
OS atrasadas e entregas da semana, margem das encerradas, propostas, caixa e compras/estoque — cada parte só para
quem tem a permissão. A página fica em **Financeiro → Resumo da semana**; dá para desligar em Notificações.

## Outros módulos
- **Vendas**: pedidos e orçamentos (orçamento → confirmada → cancelada), impressão do comprovante.
- **Módulos opcionais** (desligados por padrão; ligue em Configurações > Empresa e módulos): vendas e orçamentos,
  PDV de loja com NFC-e e contingência offline, emissão de NF-e de venda e relatórios de lucro/curva ABC/DRE.
  Desligado, o módulo some do menu e das telas; nada é apagado.
- **Importar planilha** (menu Configurações ou Cadastros): produtos e materiais (com saldo e custo opcionais),
  saldos de estoque, clientes e fornecedores, em .xlsx ou .csv. Baixe o modelo de cada um na tela (a aba "Como
  preencher" explica as colunas) ou use a sua planilha com títulos parecidos. **Conferir** mostra os erros linha a
  linha sem gravar; **Importar** grava tudo ou nada. Quem já existe (mesmo código ou nome; nas pessoas, mesmo CPF/CNPJ
  ou nome) é atualizado só nas colunas preenchidas. O saldo importado entra no kardex como "Cadastro".
- **Produtos e estoque**: categorias, unidade, EAN, NCM, estoque mínimo, preço pelo custo + markup, kardex de
  todas as movimentações, ajuste com motivo e inventário.
- **Compras**: fornecedores com preço de compra (IPI, ST, frete %), sugestão de reposição pela média de vendas,
  pedido de compra (texto pronto para WhatsApp/e-mail), recebimento que dá entrada no estoque, recalcula o custo
  médio e lança as contas a pagar.
- **Financeiro**: contas a pagar e a receber (parcelas, recorrência mensal, baixa e estorno), fluxo de caixa
  realizado + previsto, DRE simplificada, limite de crédito por cliente.
- **Relatórios**: lucro por produto, categoria, cliente e vendedor, curva ABC e planilha Excel.
- **Usuários e permissões**: papéis prontos (dono, gerente, supervisor de produção, almoxarife, compras, vendedor,
  financeiro) e, em Configurações > Usuários e permissões, a lista exata do que cada pessoa pode fazer (ex.: o
  almoxarife só faz saída de material e vê o saldo, sem ajustar estoque). Cada um só vê no menu o que pode usar.

## Avisos de vencimento na Agenda do Google
Configurações > Agenda Google: cada conta a pagar e a receber em aberto (de 60 dias atrás a 90 dias à frente) vira
um evento de dia inteiro no vencimento, numa agenda do Google da empresa, com aviso no celular N dias antes e na
véspera, às 9h. Conta baixada, excluída ou alterada: o evento some ou é atualizado. A ligação usa uma conta de
serviço do Google Cloud (passo a passo na tela); quem deve ser avisado (celular da empresa e do financeiro) só
precisa ter a agenda compartilhada e as notificações dela ligadas no app Google Agenda. Para manter em dia, agende
`flask --app wsgi agenda` a cada hora no Agendador de Tarefas do Windows (ou cron no servidor).

## Banco de dados: migrações (Alembic)
A estrutura do banco muda por **migrações**, na pasta `migrations/versions/` (Flask-Migrate). O `init-db` roda a
cada publicação e aplica as que faltam; num banco criado antes das migrações, ele completa tabelas e colunas como
antes e marca o banco na migração inicial (`0001_inicial`), sem apagar nada.

Para mudar um modelo (`erp/models.py`):
1. Altere o modelo.
2. `flask --app wsgi db migrate -m "o que mudou"` gera o arquivo em `migrations/versions/`. **Leia o arquivo**: o
   Alembic não percebe renomeação (gera apagar + criar, perdendo os dados), então troque por `op.alter_column(...,
   new_column_name=...)`. Coluna nova `nullable=False` em tabela com dados precisa de `server_default`.
3. `flask --app wsgi init-db` aplica no seu banco; rode os testes e envie o arquivo junto com o modelo.
4. Se a migração só cria estrutura (tabela, coluna, índice), acrescente o nome dela em `SO_ESTRUTURA`
   (`erp/migracao.py`); se ela preenche ou converte dados, não acrescente.

O teste `tests/test_migracoes.py` falha se um modelo mudar sem migração. Outros comandos: `flask --app wsgi db
current` (em que migração o banco está), `db history` e `db downgrade` (volta uma; em produção, só com backup).
Os nomes das restrições seguem o padrão do PostgreSQL (`CONVENCAO_NOMES` em `erp/models.py`), então uma migração pode
removê-las pelo nome. No SQLite antigo elas não têm nome: se uma migração precisar disso, recrie o banco de testes
(apague `instance/erp.db` e rode `init-db`/`demo`).

## Nota fiscal eletrônica (NF-e modelo 55)
Adaptada do fiscal do site da DEPIS, agora com configuração e certificado por empresa:
1. **Nota fiscal > Configuração fiscal**: dados do emitente (o CEP preenche cidade e código IBGE), regime,
   série, numeração e ambiente. Comece em **homologação**.
2. Envie o **certificado A1 (.pfx)** e a senha. O arquivo fica no banco, só daquela empresa; a senha é cifrada
   com a `SECRET_KEY` (se a chave mudar, envie o certificado de novo).
3. **Regras fiscais**: CFOP e tributação (CSOSN/CST, IPI, PIS, COFINS). A padrão é criada sozinha conforme o
   regime; cada produto pode usar outra. Confira com o contador.
4. No produto: **NCM** (obrigatório), CEST, origem e regra.
5. Na venda confirmada: **Emitir NF-e** (os dados do cliente vêm preenchidos e podem atualizar o cadastro).

Tem: emissão direto na SEFAZ do estado, reenvio da rejeitada com o mesmo número, consulta, cancelamento, carta de
correção, inutilização de números, DANFE em PDF, XML e ZIP do mês para o contador. Venda com NF-e autorizada só
é cancelada depois de cancelar a nota.
Ainda não tem: DIFAL para consumidor de outro estado no regime normal, nota de devolução e envio da nota por
e-mail.

## NFC-e no PDV (cupom fiscal, modelo 65)
1. Gere o **CSC** (Código de Segurança do Contribuinte) no site da SEFAZ do seu estado, um para homologação e outro
   para produção, e preencha o ID e o código em **Configuração fiscal > NFC-e**. A NFC-e tem série e numeração
   próprias, separadas da NF-e.
2. No PDV, deixe marcado **Emitir NFC-e** e, se o cliente quiser, preencha **CPF/CNPJ na nota** (ao escolher um
   cliente, o CPF dele entra sozinho). Ao finalizar, a venda é gravada, a NFC-e vai para a SEFAZ e o cupom
   (DANFCE de 80 mm, com QR Code) abre para imprimir.
3. Se a nota falhar (sem internet, rejeição), a venda continua gravada: emita pelo botão **Emitir NFC-e** na
   tela da venda; a rejeitada é reenviada com o mesmo número.

Tem: troco, cartão sem TEF integrado, consulta, cancelamento (prazo curto, varia por estado), inutilização e o
XML no ZIP do contador. Em homologação a descrição do 1º item sai como exige a SEFAZ.
Ainda não tem: TEF integrado e envio do cupom por e-mail/WhatsApp.

### Contingência offline da NFC-e (sem internet ou SEFAZ fora do ar)
- **Automática** (padrão, pode desligar na Configuração fiscal): se a SEFAZ não responde na hora da venda, a
  NFC-e sai em contingência (tpEmis 9, com outro número), assinada no próprio sistema, com o QR Code offline e o
  cupom marcado "EMITIDA EM CONTINGÊNCIA". O cliente leva o cupom normalmente.
- **Manual**: em **Configuração fiscal > Contingência da NFC-e**, ligue com o motivo (ex.: internet fora). O PDV
  nem tenta a SEFAZ até você desligar; ao desligar, as pendentes são transmitidas.
- **Transmissão** (prazo de 24 horas): sozinha na próxima venda que a SEFAZ responder, pelo botão **Transmitir
  agora** (PDV, lista de notas, tela da nota) ou pelo comando abaixo, para agendar a cada 15 minutos:
  `flask --app wsgi transmitir-nfce`. Avisos aparecem a partir de 20 horas sem transmitir.
- **A nota que ficou sem resposta**: se a SEFAZ a tinha recebido, é cancelada com o evento de **cancelamento por
  substituição** (110112, apontando a NFC-e de contingência); se não tinha, o número é **inutilizado**.
- Contingência rejeitada na transmissão: corrija o cadastro e reenvie pela venda (sai com o mesmo número, já
  como emissão normal). Confira com o contador se o seu estado exige imprimir duas vias em contingência.

## Multiempresa e segurança
Cada tabela de dados tem `empresa_id`. Com um usuário logado, toda consulta recebe sozinha o filtro da empresa
dele e gravar dado de outra empresa dá erro (`erp/tenant.py`). Senhas com hash, CSRF em todos os formulários,
bloqueio após 5 senhas erradas, CSP sem scripts embutidos.

## Publicar na internet (Render + Neon, como o site da DEPIS)
1. **GitHub**: crie um repositório **privado** e envie este projeto (`git remote add origin ...` e `git push -u
   origin main`). A cada envio, o GitHub Actions roda todos os testes num PostgreSQL (`.github/workflows/testes.yml`).
2. **Neon** (neon.tech): crie um projeto (região AWS us-east-2, Ohio) e copie a *connection string*
   (`postgresql://...neon.tech/neondb?sslmode=require`).
3. **Render** (render.com): New > **Blueprint** > escolha o repositório. O `render.yaml` cria o serviço (plano gratuito),
   gera `SECRET_KEY` e `ROTINAS_TOKEN` e pede o `DATABASE_URL`: cole a do Neon. A cada publicação o `init-db` aplica
   as migrações do banco que faltam, sem apagar dados.
   - **Não troque a `SECRET_KEY` depois**: ela cifra o certificado A1, o CSC e as chaves da Pluggy e do Google.
4. **Primeiro acesso**: abra o endereço do Render, clique em "Criar conta" e crie a empresa e o dono. Com o banco
   vazio, esse cadastro fica aberto só até a primeira empresa existir; depois fecha (`CADASTRO_ABERTO=0`).
5. **Rotinas de hora em hora** (extrato dos bancos e Agenda do Google): no GitHub, em Settings > Secrets and
   variables > Actions, crie `ERP_URL` (o endereço do Render) e `ROTINAS_TOKEN` (copiado das variáveis do Render).
   O `.github/workflows/rotinas.yml` chama `POST /rotinas/executar` com essa senha.
6. **Domínio próprio** (opcional): Render > Settings > Custom Domain e um CNAME no DNS. O https é automático.
7. Em produção (`PRODUCAO=1`): cookie só por https, HSTS, cadastro fechado e `SECRET_KEY` de 32+ caracteres
   obrigatória (sem ela o sistema não sobe). Backup: o Neon guarda o histórico do banco (restauração por data).

### Pós-obra e garantia

Cada obra entregue tem garantia (12 meses por padrão, em Produção → Pós-obra e garantia; ajustável na OS). No portal do
cliente aparece a validade e o botão para **abrir chamado** com descrição e fotos; quem cuida das OS recebe aviso,
responde (o cliente vê no portal) e pode **abrir a OS de atendimento**. A tela lista também as obras fazendo
aniversário ou com a garantia acabando nos próximos 60 dias, com **Oferecer pelo WhatsApp**, e de manhã vai um
lembrete no celular.

### Painel da oficina (TV)

Em **Produção → Painel da oficina (TV)**: gere o link e abra na TV do galpão (sem login; dá para trocar o link). A tela
escura, em letras grandes, se atualiza a cada 2 minutos: quem está em qual obra hoje (carro e saída, da agenda da
equipe), entregas de hoje e amanhã, atrasadas, o resto da semana e alertas (qualidade, material atrasado, chamados de
cliente, máquina parada).

### Avaliação do cliente (NPS)

Depois da entrega (ou OS encerrada), o portal do cliente pergunta "de 0 a 10, quanto recomendaria?" com comentário. Na
OS, **Pedir avaliação pelo WhatsApp** manda o link. Nota 9 ou 10 mostra o botão **Avaliar no Google** (link em
Produção → Avaliações dos clientes); nota até 6 avisa na hora e fica em "notas baixas para tratar". A tela mostra o
NPS (% promotores − % detratores), a média e a taxa de resposta.

### Agenda da equipe

Em **Produção → Agenda da equipe**: a semana (segunda a sábado) com quem vai para qual OS (ou oficina, folga, curso),
turno, carro, horário de saída e ferramentas. Escala várias pessoas e vários dias de uma vez, copia a semana
anterior, avisa carro em dois lugares e OS com entrega na semana sem ninguém escalado; a OS mostra a equipe escalada.
Ligando cada colaborador ao seu usuário, ele recebe no celular, na véspera às 17h, a agenda do dia seguinte, e vê
**Minha agenda** no app.

### Primeiros passos e ajuda nas telas

**Configurações → Primeiros passos** (e o aviso no Painel): o que falta configurar para cada recurso funcionar
(dados da empresa, equipe, notificações no celular, saldo do caixa, metas, chave PIX, rotinas, UptimeRobot, custo-hora,
régua, OS antigas, máquinas, EPI, certificado, IA, e-mail), cada um com o link para a tela. As telas novas têm um
"Como usar esta tela" curto no topo.

### Código rápido no celular e histórico de alterações

Em **Minha senha**: defina um código de 4 a 6 números e, no celular da oficina, **Lembrar este aparelho**. Nele, a
pessoa entra só com o código (5 erros bloqueiam por 15 minutos; o aparelho pode ser esquecido; usuário desativado
perde o acesso na hora). **Configurações → Histórico de alterações**: quem mudou o quê (contas, OS, orçamento e
custos, compras, NFS-e, usuários, configurações, preços e cadastros) com o antes e o depois, e quem entrou ou errou a
senha/código. Senhas, códigos e chaves aparecem só como "alterado". Na OS, o botão **Histórico** filtra por ela.

### Saúde do sistema e checagem depois de publicar

Em **Configurações → Saúde do sistema**: os erros do servidor (agrupados, com quantas vezes e o detalhe técnico), o
resultado das últimas rotinas, a última cópia de segurança e a última checagem. Quando uma tela dá erro, quem cuida
das configurações recebe aviso no celular, e a pessoa vê uma página "Algo deu errado" em vez da tela de erro.

A cada envio ao ramo principal, o GitHub Actions (`checagem`) espera o Render publicar a versão nova e abre ~30 telas
principais como o dono de cada empresa (painel, OS, financeiro, previsão, DRE, compras, data book...). Se alguma
quebrar, o job falha e vai aviso no celular. Também dá para rodar pelo botão **Checar as telas agora**.

### OS antigas (histórico)

Em **Configurações → Importar planilha → OS antigas (histórico)**: nº, serviço, cliente, abertura, encerramento,
valor faturado, peso do aço, custos (material, mão de obra, horas, terceiros). As OS entram encerradas, marcadas
como histórico, sem mexer no financeiro (não criam contas a receber). O orçamento rápido por kg, o DRE mês a mês e o
painel do dono passam a usar esse histórico. Repetir o número atualiza a OS importada; as OS novas continuam a
numeração depois do maior número importado.

### Manter o sistema acordado (UptimeRobot)

No plano gratuito do Render o servidor dorme depois de 15 minutos sem acesso, e a primeira tela demora quase um
minuto. Para evitar: crie uma conta grátis em uptimerobot.com → **New monitor** → tipo **HTTP(s)**, endereço
`https://SEU-ERP.onrender.com/ping`, intervalo de **5 minutos**. O `/ping` não consulta o banco, então a Neon continua
podendo dormir e não gasta as horas do plano gratuito (o `/saude`, usado pelo Render, consulta o banco: não use ele no
UptimeRobot). Um serviço gratuito ligado o mês todo cabe nas 750 horas mensais do Render.

## Testes
`python -m unittest discover -s . -p "test_*.py" -t . -v` (SQLite em memória; a NF-e usa um provedor de teste e
um certificado gerado na hora, sem falar com a SEFAZ). Com `TEST_DATABASE_URL=postgresql://...` rodam num
PostgreSQL (é o que o GitHub Actions faz).

## Ainda não tem (próximos passos)
Emissão de boletos e DDA pela API de cobrança do próprio banco (precisa das credenciais de desenvolvedor do
C6/Itaú), aviso da Pluggy por webhook (precisa do sistema num endereço público) e retorno CNAB de boletos.
