# Revisão da Central de respostas — 27/10/2026

Referência: `docs/padrao-tabelas.md` e Central de julgamentos.

## Cobertura

Inventário recursivo de 48 arquivos locais: templates, componentes, macro de
navegação, 21 folhas CSS e 15 scripts, incluindo bibliotecas de terceiros.
Os arquivos foram lidos integralmente pela verificação automatizada; os scripts
foram analisados pelo parser JavaScript e as folhas CSS pelo navegador (4.730
regras, incluindo regras aninhadas). Essa verificação não equivale a uma auditoria
funcional ou de segurança interna das bibliotecas minificadas Font Awesome e XLSX.

A revisão de implementação e do resultado visual concentrou-se na página,
seus componentes e nas regras compartilhadas que a afetam. Foram exercitados
o painel inicial e as sete subseções do espaço analítico, inclusive as tabelas
criadas dinamicamente, análises consolidadas, mudanças de julgador e estados vazios.

## Correções

- A cascata antiga reduzia fontes das tabelas internas apesar da padronização
  da tabela principal. Cabeçalhos agora usam Montserrat 11,52 px e dados Roboto
  11,84 px; títulos de seção usam 14 px, subseções 13 px e títulos internos
  de tabelas/análises 12 px, com indicadores de 24 px.
- Células de identificação das linhas da matriz homologada deixaram de herdar
  o visual de cabeçalho de coluna. A semântica de cabeçalho de linha foi mantida.
- Zebrado branco/azul-claro também se aplica às matrizes. O afastamento entre
  julgamentos continua indicado por uma marca colorida na base da célula,
  em vez de substituir o zebrado ou deixar texto branco sobre fundo branco.
- Análises consolidadas receberam cabeçalho de subseção e numeração 7.1, 7.2
  etc., com alternância de fundo correspondente à profundidade.
- Hierarquia tipográfica dos cards, rótulos, valores, explicações e campos
  foi alinhada à referência. Controles de tabelas mantêm gap de 8 px.
- Os contêineres adicionados pelos controles de tabela agora ocupam a posição
  correta no grid com gráficos; telas estreitas empilham tabela e gráfico.
- A tabela de pares preserva filtros, seletores, controles e rodapé quando vazia.
- Filtros principais correspondem às colunas visíveis e usam datas formatadas
  como as células. Campos de hierarquização ausentes da tabela foram retirados
  do seletor de filtros da Central de respostas.
- Calcular fica desativado sem respostas selecionadas e durante gravação.
- Barras interativas dos gráficos funcionam por Enter/espaço, com foco visível.
- Duas funções homônimas de formatação da escala de Saaty foram separadas,
  evitando que o simulador sobrescrevesse a formatação dos dados analíticos.
- Removida a inclusão duplicada de Font Awesome no template da página.

Os ajustes finais de CSS estão em
`assets/css/paginas/central-respostas-padrao.css`, com escopo exclusivo da
Central de respostas. O carregamento continua usando os componentes comuns.

## Validação

### Modos de consulta e edição

Na barra principal, **Ver respostas colaborativas** recupera o julgamento em
somente leitura. Matriz, pesos e métricas usam a análise homologada registrada
(ou a primeira análise retornada, quando não há homologação); não existe cálculo
de uma nova prévia nesse modo. A consulta por julgador mostra sua matriz gravada.
Campos, seleção de respostas para consolidação, cálculo e homologação ficam
bloqueados. Filtros, paginação e consulta continuam disponíveis.

**Editar respostas colaborativas** requer um único julgamento selecionado e
habilita os controles já editáveis: nome da análise, RC máximo, exclusão de
inconsistentes, método de agregação e respostas incluídas. Salvar continua
utilizando o fluxo existente de criação de análise consolidada; não altera
automaticamente as matrizes originais enviadas pelos colaboradores.

`tests/browser/central-respostas-modos.cjs` verifica dados persistidos,
bloqueio dos handlers de cálculo/homologação, habilitação da edição e retorno
à consulta sem manter alterações locais não salvas.

- `tests/browser/central-respostas-padrao-completo.cjs`: fontes computadas de
  todas as tabelas internas, seletores de 44 px, filtros de 25 px, títulos sem
  corte, desktop e celular, filtros de métricas/datas, estados dos botões,
  teclado, troca de julgador e tabelas vazias.
- `tests/browser/central-respostas-rodapes.cjs`: filtros, navegação e rodapés.
- `tests/browser/table-smart-widths.cjs`: cabeçalhos e larguras nas quatro páginas.
- `tests/browser/fluxo-integrado.cjs`: seleção de respostas, prévia da matriz,
  método de agregação, identidade do julgamento e paginação com 17 respostas.

Os testes utilizam respostas de API simuladas; não alteram registros reais,
não homologam análises reais e não enviam e-mails.

## Seção 6: tabela das análises gravadas — 03/12/2026

A coluna **Criado por** (grupo P) informa o nome e o tipo do usuário que executou
o cálculo, obtidos do SIGMA a partir de `criado_por`; se o SIGMA estiver
indisponível, a tabela é exibida com a coluna vazia.

Os códigos das análises mantêm o prefixo `ANL` e indicam o tipo de cálculo no
segmento seguinte: `ANL-PAR-…` (parcial) e `ANL-FNL-…` (final). A migração
`197_codigo_tipo_analise_ahp.sql` renomeia as análises existentes preservando o
identificador e impõe a correspondência entre o código e a coluna `parcial`;
deve ser aplicada após o deploy do código que gera o novo formato. Os registros
de emissão de relatórios conservam o código impresso no documento emitido.

Nomes de pessoas (colaboradores, inscritos, convidados e destinatários) são
padronizados na API e na interface (`api/services/nome_pessoa.py` e
`assets/js/nome-pessoa.js`): inicial maiúscula em cada nome, partículas
portuguesas (da, das, de, do, dos, e) em minúsculas fora do início, numerais
romanos em maiúsculas e espaços repetidos removidos. Os registros existentes são
corrigidos por `scripts/normalizar_nomes_pessoas_ahp.py`, inclusive nas
fotografias das respostas guardadas nas análises; sem `--aplicar`, o script
apenas lista as alterações.

Nomes de análises seguem a grafia de frase dos nomes padrão do sistema
(`api/services/nome_registro.py` e `assets/js/nome-registro.js`, campos com
`data-nome-registro`): inicial maiúscula, siglas conhecidas (PLI, SP, AHP etc.)
em maiúsculas, espaços repetidos, delimitadores sem par e pontuação final
removidos. Texto digitado todo em maiúsculas passa para minúsculas, exceto siglas
e termos com algarismos (PLI-2050); em caixa mista, a grafia do usuário é
mantida. O mesmo script corrige os nomes das análises já gravadas.

O seletor “Pesos globais gravados” foi substituído pela tabela das análises
gravadas, no padrão das tabelas da Central (filtro, botões de grupos de colunas,
seletores, zebrado, barra de controles, paginador e contador), nos layouts v1 e v2.
Cada linha é uma análise; as colunas trazem nome, código, situação, tipo de
cálculo, medida de agregação, base dos pesos, data do cálculo, respostas
incluídas, RC das dimensões, maior RC dos critérios e consistência. Os grupos
“Parâmetros do cálculo” (P) e “Respostas e consistência” (C) podem ser ocultados.
O resultado não é carregado automaticamente: o usuário seleciona uma única
análise e usa **Visualizar a análise selecionada**; o gráfico, a tabela dos pesos
e os botões de homologação, PDF e CSV aparecem abaixo. Após um novo cálculo, a
análise recém-gravada é exibida; a análise em exibição é preservada quando a
tela é atualizada.

## Resultados de julgamentos de uma etapa e exportação CSV — 03/12/2026

Julgamentos somente de critérios ou somente de dimensões mantêm a seção
**Consolidação das respostas** e passam a apresentar a seção **Pesos globais —
resultados** com os pesos da matriz consolidada, sem multiplicação entre
dimensões e critérios. O cálculo AHP e os registros existentes são preservados.
Julgamentos de dimensões identificam os itens pelo código DM.

O botão **Baixar CSV**, ao lado do relatório PDF, obtém do servidor
(`/api/ahp/comparacao-colaborativa/analises/{id}/relatorio.csv`) uma tabela
única, com um cabeçalho, uma linha por julgador do julgamento e uma coluna por
par comparado, na mesma fotografia de respostas do PDF, pronta para filtros e
tabelas dinâmicas. Colunas:

- identificação: código do relatório, julgamento, análise, tipo de cálculo e
  medida de tendência central. Cada exportação consome a numeração RP (parcial)
  ou RF (final) do PDF e é registrada em `ahp.comparacao_colaborativa_relatorio`
  com `formato = 'csv'` (migração `196_formato_relatorios_ahp.sql`);
- julgador: código, nome, e-mail, instituição, tipo (intrínseco
  ou exógeno), julgamento de origem, situação da resposta, situação nas etapas de
  dimensões e de critérios e inclusão no cálculo;
- pares e métricas, agrupados por etapa: primeiro uma coluna por par de dimensões,
  seguida das métricas das dimensões (RC da matriz e peso de cada dimensão); depois
  uma coluna por par de critérios de cada dimensão, seguida das métricas dos
  critérios (RC de cada matriz com dois ou mais critérios e peso local de cada
  critério). Os pares são identificados pela matriz, pelo número do par e pelos dois
  elementos, com o índice dado pelo julgador; RC e pesos derivam da matriz do
  julgador.

Nos relatórios CSV e PDF da análise, a confirmação de geração apresenta as ações
de download no próprio modal. **Baixar** entrega o arquivo ao navegador, sem
afirmar que ele foi salvo. Quando disponível, **Salvar como** usa o seletor
nativo para escolher o destino; o cancelamento preserva o arquivo para nova
tentativa. No PDF, **Abrir PDF** solicita a abertura em outra aba. Essas ações
reutilizam o arquivo já gerado, sem emitir outro código de relatório. Em
navegadores sem o seletor nativo, a escolha de destino depende das configurações
de download do navegador. No cálculo parcial, o relatório é oferecido no mesmo
desfecho do cálculo; eventuais ressalvas sobre a atualização da tela permanecem
visíveis junto às ações do arquivo.

Além do cabeçalho, o arquivo tem exclusivamente uma linha por julgador do
julgamento, independentemente da situação da resposta: os incluídos no cálculo,
as demais respostas e os convidados ou inscritos sem resposta. Fora do cálculo,
os índices só são preenchidos quando a etapa correspondente está concluída. Os
resultados agregados (índices aplicados, RC e pesos agregados) constam do
relatório em PDF. Critério único na dimensão não gera
par; seu peso local é 100%. Análises de etapa única
(somente critérios ou somente dimensões) seguem a mesma estrutura. Na composição
manual por grupos, sem respostas associadas ao cálculo, o botão exporta todas as
linhas da tabela exibida. O arquivo usa ponto e vírgula, decimal com vírgula e
UTF-8 com BOM; textos iniciados por operadores de fórmula são protegidos.

No PDF do ranking coletivo, a seção 4 apresenta 4.1 Ranking das dimensões,
4.2 Ranking dos critérios em cada dimensão e 4.3 Ranking global dos critérios.
Critérios únicos na dimensão são indicados, com nota de que o peso global é
igual ao peso da dimensão.

## Tempo de abertura da área de análise — 03/12/2026

Medição em produção (julgamento em duas etapas, 56 observações): a área levava de
2,5 a 3,3 s para ficar pronta. A resposta de `/espaco-analitico` tinha 7,1 MB, dos
quais 4,2 MB eram as fotografias das respostas (`respostas_snapshot`) de cada
análise, usadas apenas pelo PDF e pelo CSV. Os gráficos de pares geravam 42 mil
dos 48 mil nós da área: cada julgador ocupa cerca de 35 nós na régua.

- A listagem de análises deixa de trazer `respostas_snapshot`; o PDF e o CSV
  continuam lendo a análise completa.
- Os gráficos de pares montam as linhas em lotes de 8 julgadores; somente os lotes
  próximos da área visível do cartão recebem conteúdo, e os demais reservam a
  altura exata das linhas, sem alterar o desenho nem a rolagem.
- `table-labels.js` e `table-smart-widths.js` ignoram as mutações dentro de áreas
  marcadas com `data-mutacoes-sem-tabela` (os cartões dos gráficos de pares), que não
  contêm tabelas; nas demais áreas o comportamento é o mesmo de antes.
- A página da Central carrega ao abrir as variações de Roboto e Montserrat usadas
  pela área de análise.
- Nome e tipo dos autores das análises ficam em cache por 10 minutos, evitando uma
  conexão nova com o SIGMA a cada abertura.

Resultado medido em produção, do clique em Visualizar até a área pronta, no mesmo
julgamento: 4,9 s antes das mudanças e cerca de 2,3 s depois, com 9 mil nós na
página em vez de 49 mil. O restante vem sobretudo do primeiro cálculo de estilo e
layout da área e do ajuste das 28 tabelas por `table-labels.js` e
`table-smart-widths.js` (cerca de 0,6 s).

## Cards de métricas e de participação — 03/12/2026

- Nos cards de consistência das matrizes (dimensões e critérios), λmax e IC seguem
  o status da RC: são outra escala da mesma medida (IC = RC × IA; λmax = n + IC ×
  (n − 1)). A dica de cada card informa o limite equivalente ao limite da RC. As
  faixas próprias anteriores (excedente de λmax acima de 0,2 e IC acima de 0,05)
  marcavam atenção em matrizes com RC dentro do limite. O IA permanece neutro.
- O ícone de cada card fica antes do rótulo, na linha do título, como nos cards de
  participação, e acompanha a cor do status do card.
- Os cards da matriz de dimensões usam o mesmo formato compacto dos cards das
  matrizes de critérios.
- Nos cards de participação e no card "Situação" do julgamento, o ícone usa a
  paleta de status do AHP (`ami-status.js`), a mesma das tabelas: inscritos e
  convidados em azul, não iniciados e em preenchimento em âmbar, enviadas e
  consistentes em verde, inconsistentes em vermelho.
