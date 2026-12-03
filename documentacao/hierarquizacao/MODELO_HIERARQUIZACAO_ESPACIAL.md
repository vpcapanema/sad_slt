# Modelo de Hierarquizacao Espacial

Aplica-se a [terminologia oficial do SICARD](../geral/TERMINOLOGIA.md):
“objeto de demanda” é o termo geral para plano, programa ou projeto.
As classes técnicas `grade`, `rede`, `atributo_objeto` e `hibrido` são preservadas;
o nome da Fase 2 não transforma uma grade em unidade municipal.

## Objetivo

Este documento reclassifica os 55 fatores da aba Matriz de Criterios e Premissas em quatro tipos de modelagem:

- grade: fator que pode ser representado como superficie continua em uma malha celular cobrindo todo o estado;
- rede: fator que precisa ser calculado sobre segmentos, nos, corredores ou pares origem-destino;
- atributo_objeto: fator que existe como atributo intrínseco do objeto de demanda e não deve ser rasterizado;
- hibrido: fator que depende de combinação entre localização, rede e atributos do objeto de demanda.

O criterio identifica a propriedade pela qual as alternativas sao avaliadas;
a variavel operacionaliza essa propriedade por uma grandeza observavel.
A premissa de avaliacao declara como essa grandeza e interpretada em relacao
ao fenomeno estudado: "Quanto maior [grandeza medida pela variavel],
maior/menor [fenomeno avaliado]". Essa frase nao e o nome do criterio e nao
substitui a justificativa teorica, empirica ou normativa da premissa.

Este documento conserva os nomes dos 55 fatores do acervo anterior de nove
dimensoes, sem os homologar ou impor como configuracao da nova pagina.
A relacao oficial de dimensoes, consultada na aba "Dimensões de Critérios" do
[modelo publicado](../matrizes/Modelo_Matriz_Criterios_Premissas_SLT.xlsx),
contem 12 dimensoes: Tecnica, Financeiro, Economica, Social, Seguranca,
Ambiental, Territorial, Institucional, Risco, Fundiario-patrimonial,
Infraestrutura e servidoes e Juridico-institucional.

As premissas, metricas e relacoes do acervo anterior permanecem preservadas.
Eventuais divergencias entre condicao atual, necessidade de intervencao e
beneficio esperado exigem validacao especifica; nao sao resolvidas por
renomeacao. Esta correcao conceitual nao altera pesos, formulas, resultados
salvos ou a matriz espacial v3, nem transforma atributos de projeto em
variaveis territorializaveis.

## Observações exógenas no AHP colaborativo

Ao selecionar o julgamento de origem, a interface apresenta seus conjuntos como
“Grupo de comparação — etapa 1” e, quando existir, “Grupo de comparação — etapa 2”.
O responsável associa explicitamente cada grupo a dimensões ou critérios do
julgamento atual, exclusivamente nesta página, sem reclassificar a origem. Um
grupo só pode atender a um dos dois escopos; nenhum escopo recebe dois grupos.
A associação fica registrada na fotografia da inclusão e no relatório PDF.
No corpo principal do PDF, julgadores intrínsecos e exógenos integram a mesma
listagem compacta em três blocos de colunas “Cód.”, “Colaborador” e “RC”,
com códigos J e JE, conforme o relatório de referência. Na interface, os códigos
dos julgadores também ocupam coluna própria, separada do nome. Rótulos e títulos
usam caixa de frase, preservando siglas e os nomes cadastrados. As larguras das
colunas são ajustadas automaticamente ao conteúdo, em todas as
tabelas, inclusive no anexo. Os registros permanecem em uma única linha,
sem cortes; quando a largura necessária excede a área útil do A4, reduz-se
proporcionalmente o tamanho da fonte da tabela, preservando o formato da página.
O relatório mantém
as seções 1 Colaboradores, 2 Notas e pesos de critérios e dimensões,
3 Parâmetros de cálculo e 4 Resultados. A seção 4 apresenta, nesta ordem, o
ranking das dimensões, o ranking dos critérios em cada dimensão e o ranking
global dos critérios; em dimensão com critério único, informa-se que o peso
local é 100% e que o peso global é igual ao peso da dimensão. A seção 2 apresenta os índices
consolidados e os pesos resultantes de cada dimensão e critério, sem detalhar
as notas de cada julgador por par. Cada emissão recebe identificação sequencial
própria, com séries independentes RP-000001 para relatórios parciais e RF-000001
para finais, registrada no banco e impressa no PDF. O arquivo CSV da análise,
em tabela única com uma linha por julgador e uma coluna por par, compartilha as mesmas séries:
cada exportação recebe número próprio, registrado com o formato do arquivo
(PDF ou CSV) e repetido na coluna "Código do relatório". A classificação considera
a fotografia da análise, não sua situação de homologação. Uma falha de geração
reverte o registro da emissão; números reservados por sequências do PostgreSQL
não são reutilizados, podendo haver lacunas.
Não se repete marcação de parcial nos cabeçalhos das páginas ou nas faixas
das seções. A identificação de parcial permanece no título inicial, no código
RP e nos parâmetros e avisos do cálculo.

Na composição dos pesos globais e no resultado coletivo, o responsável deve
escolher explicitamente o tipo de cálculo, Final ou Parcial; não há seleção
inicial. O cálculo final somente é admitido quando o prazo de preenchimento
for atingido, independentemente de participantes que não tenham iniciado
ou concluído a resposta. Nesse instante, inclusive no limite exato do prazo,
o sistema bloqueia novos preenchimentos, gravações de progresso e envios,
preservando as inscrições e os rascunhos existentes. Somente respostas
enviadas participam do cálculo. O cálculo parcial considera as respostas
recebidas até o instante registrado e não pode ser homologado. A fotografia
do cálculo registra também o prazo de preenchimento e se ele já havia sido
atingido; o relatório informa esses dados sem reclassificar análises antigas.
O gráfico dos pesos globais antecede a tabela de resultados na interface,
mantendo a seleção cruzada entre ambos.

Os registros de inclusão e a associação
declarada integram o Anexo A, ao final do mesmo PDF, após os resultados.
Após essa declaração, a interface apresenta um modal com uma
tabela de dimensões e outra de critérios, confrontando os itens do julgamento
atual com os do julgamento exógeno. A conclusão de cada escopo aparece abaixo
da respectiva tabela, inclusive quando não houver compatibilidade ou novas
respostas disponíveis. A inclusão permanece condicionada à confirmação explícita.

Na Central de respostas, podem ser incorporados índices de importância enviados
em outro julgamento, mediante comparação prévia dos conjuntos completos de
dimensões e de critérios, nessa ordem, e confirmação explícita do responsável.
A correspondência é nominal, unívoca, independente da ordem das linhas e exige
100% dos elementos do escopo; os critérios conservam a vinculação à dimensão
definida no julgamento de destino.
Conjuntos ambíguos ou incompletos não autorizam a transferência daquele escopo.
Na associação explícita, a correspondência é verificada pelos nomes dos itens
do grupo declarado; sua classificação anterior não define o escopo do destino.
Pares ausentes na origem nunca são completados para viabilizar a transferência.
Somente comparações efetivamente coletadas na origem podem ser utilizadas.

Os julgadores intrínsecos permanecem no julgamento. Os exógenos recebem códigos
JE sequenciais após a numeração existente, com fotografia persistida dos índices,
identificador da resposta e julgamento de origem, responsável e data da inclusão.
A repetição da mesma resposta de origem no destino é impedida. A incorporação
não altera nem transforma as respostas do julgamento de origem.

Nos julgamentos em duas etapas, as observações de dimensões e critérios são
agregadas separadamente pela medida de tendência central selecionada. Admite-se
que um julgador exógeno contribua somente em uma das etapas, sem completar a outra
com valores artificiais. O cálculo global exige observações em ambas as etapas,
mas não exige o mesmo conjunto de julgadores entre elas. O universo de dimensões
e critérios é preservado; aumenta-se apenas o número de observações no escopo
compatível. As regras de cálculo parcial e de homologação permanecem vigentes.
O relatório PDF identifica os códigos JE, a procedência, os escopos e a quantidade
de observações por etapa, conservando a fotografia utilizada no cálculo.
As faixas de pesos individuais consideram apenas respostas intrínsecas completas;
não se imputam pesos globais individuais a contribuições restritas a uma etapa.

## Tecnica

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| VDM - Volume Diario Medio | rede | indice de demanda por segmento ou corredor, combinando VDM observado e VDM modelado |
| Nivel de Servico (NS) / Saturacao | rede | indice de saturacao por segmento, com base em V/C, NS observado e NS projetado |
| Congestionamento real (tempo lento) | rede | razao entre tempo observado e tempo de fluxo livre por segmento, corredor ou OD |
| Estado de conservacao do pavimento | rede | indice de degradacao do pavimento por segmento, derivado de IRI, PCI e idade |
| Deficiencia geometrica (rampas, alcas e raios) | rede | indice de restricao geometrica por segmento, combinando rampa, curvatura, raio e velocidade operacional |
| Prontidao / maturidade do projeto | atributo_objeto | escore ordinal de maturidade, de ideia ate projeto executivo |
| Trafego sazonal (fins de semana e feriados) | rede | razao de sobrecarga sazonal por segmento ou corredor |

## Financeiro

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| Capex (custo de investimento) | atributo_objeto | custo total de investimento e custo por unidade de beneficio entregue |
| Opex (operacao e manutencao) | atributo_objeto | custo anual equivalente de operacao e manutencao ao longo do ciclo de vida |
| Relacao beneficio/custo | atributo_objeto | escore de retorno economico-financeiro derivado de B/C, VPL e TIR |
| Potencial de financiamento privado / concessao | atributo_objeto | percentual de alavancagem privada ou indice de atratividade para PPP/concessao |
| Custos logisticos diferenciados (porto/corredor) | hibrido | penalidade de custo logistico por corredor e mercadoria atendida pelo projeto |
| Beneficio social na priorizacao | atributo_objeto | VPL social ou B/C social consolidado do projeto |

## Economica

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| Empregos e producao envolvidos | grade | massa economica no entorno, combinando empregos e valor de producao por celula ou area de influencia |
| Competitividade da producao paulista | hibrido | ganho de competitividade derivado da reducao do custo logistico para cadeias e regioes atendidas |
| Reducao dos tempos de viagem | rede | economia de tempo por OD, corredor ou segmento critico |
| Inducao de producao e emprego regional | hibrido | potencial de inducao economica regional estimado para a area de influencia do projeto |
| Atendimento a cargas sem alternativa eficiente | hibrido | tonelagem cativa ou reprimida desbloqueada pelo projeto |
| Suporte a cadeias estrategicas (Pre-Sal, agro, sucroenergetico) | hibrido | tonelagem e valor economico de cadeias estrategicas efetivamente servidas |
| Participacao da hidrovia na matriz de transporte | rede | incremento esperado de TKM hidroviario atribuivel ao projeto |
| Desenvolvimento ferroviario estadual | rede | incremento de conectividade ferroviaria, km ativos e TKM ferroviario associado |

## Social

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| Reducao de desigualdades regionais | grade | indice territorial de prioridade social, derivado do inverso de IDH, renda e PIB per capita |
| Populacao beneficiada | hibrido | populacao adicional beneficiada dentro da area de influencia ou catchment do projeto |
| Equidade no acesso ao transporte | hibrido | ganho de cobertura sobre populacao subatendida por servico ou infraestrutura de transporte |
| Acesso a servicos essenciais (saude e educacao) | hibrido | populacao com melhoria de acessibilidade a saude e educacao apos o projeto |
| Acessibilidade a polos (portos e aeroportos) | rede | reducao do tempo generalizado de acesso terrestre aos polos logisticos prioritarios |
| Atendimento a comunidades isoladas | hibrido | numero e peso relativo de comunidades isoladas conectadas ou com acessibilidade ampliada |

## Seguranca

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| Acidentes com vitimas (gravidade) | rede | densidade de obitos e feridos graves por km ou por exposicao de trafego |
| Acidentes com usuarios vulneraveis | rede | densidade de ocorrencias com pedestres, ciclistas e motociclistas em segmentos e nos |
| Transporte de cargas perigosas | hibrido | indice de exposicao a risco com cargas perigosas, combinando ocorrencias, severidade e entorno sensivel |
| Concentracao de pontos criticos (black spots) | rede | densidade kernel ou clusterizacao de acidentes graves por km |

## Ambiental

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| Reducao de emissoes de gases de efeito estufa (GEE) | hibrido | tCO2eq/ano evitadas em funcao do projeto, da mudanca modal e do ganho operacional |
| Reducao de poluentes locais | hibrido | emissao local evitada ponderada pela exposicao populacional no entorno do corredor |
| Eficiencia energetica | hibrido | reducao da intensidade energetica por tonelada.km ou passageiro.km atribuivel ao projeto |
| Otimizacao da matriz modal | hibrido | percentual de migracao efetiva do rodoviario para modos mais eficientes |
| Impacto sobre areas sensiveis ou protegidas | hibrido | indice de conflito ambiental espacial, medido por sobreposicao, proximidade e area afetada |
| Complexidade do licenciamento ambiental | atributo_objeto | escore de carga licenciatoria, combinando tipologia, prazo e numero de condicionantes esperadas |

## Territorial

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| Conflito com o trafego urbano e conurbacoes | rede | indice de conflito urbano-regional, combinando pico, travessias urbanas e friccao com trafego local |
| Conflito com o trafego urbano portuario | rede | indice de interferencia urbano-portuaria no acesso a terminais e retroareas |
| Integracao intermodal | rede | indice de conectividade intermodal do projeto com portos, aeroportos, ferrovias e hidrovias |
| Conexao inter-regional e vazios logisticos | hibrido | ganho de conectividade territorial para regioes mal servidas e reducao de vazios logisticos |
| Aderencia aos planos diretores municipais | hibrido | escore de compatibilidade territorial e urbanistica ao longo da implantacao |
| Polos atratores e geradores de trafego | hibrido | pressao potencial de viagens e cargas geradas por polos no entorno da infraestrutura |

## Institucional

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| Nivel de complexidade | atributo_objeto | escore tecnico-institucional de complexidade de implantacao |
| Prazo para implantacao | atributo_objeto | meses ate entrada em operacao ou janela estimada de entrega |
| Pendencias juridicas e jurisdicionais | atributo_objeto | indice de impedimento juridico, combinando numero, gravidade e fase das pendencias |
| Alinhamento aos planos (PPA, PEF, PAN, PNLT) | atributo_objeto | escore de aderencia estrategica aos planos e carteiras vigentes |
| Consenso e apoio institucional dos atores | atributo_objeto | escore de alinhamento entre atores publicos, reguladores, operadores e municipios |
| Demanda social e contribuicoes recebidas | atributo_objeto | escore de legitimidade participativa baseado em mencoes, contribuicoes e apoio social |

## Risco

| Fator avaliativo | Classe | Variavel derivada recomendada |
| --- | --- | --- |
| Resiliencia climatica (Blue Spot) | hibrido | indice de resiliencia da rede, medido por pontos criticos mitigados e reducao da exposicao a eventos extremos |
| Risco de demanda (incerteza de projecao) | atributo_objeto | coeficiente de variacao entre cenarios de demanda e sensibilidade da viabilidade |
| Risco de execucao (atrasos e sobrecustos) | atributo_objeto | escore de risco de entrega por referencia historica de prazo e custo |
| Risco de desapropriacao e interferencias | atributo_objeto | indice de carga fundiaria e de interferencias com utilidades e infraestruturas existentes |
| Dependencia de pre-requisitos (interdependencia) | atributo_objeto | indice de dependencia de predecessores, licences e obras associadas |
| Risco socioambiental (comunidades tradicionais) | hibrido | indice de conflito socioambiental por presenca, proximidade e sensibilidade de comunidades tradicionais |

## Leitura sintetica

### Fatores naturalmente modelaveis em grade

- Empregos e producao envolvidos.
- Reducao de desigualdades regionais.

Esses fatores podem ser representados como superficie continua estadual e depois agregados por area de influencia do projeto.

### Fatores naturalmente modelaveis em rede

- demanda, saturacao, congestionamento, pavimento, geometria e sazonalidade;
- reducao de tempo, acessibilidade a polos, hidrovia, ferrovia;
- acidentes, pontos criticos e conflitos de trafego;
- integracao intermodal e parte relevante da conectividade territorial.

Esses fatores devem ser calculados sobre segmentos, nos, corredores ou matrizes OD.

### Fatores naturalmente modelaveis como atributos de projeto

- custos, retorno e potencial de financiamento;
- maturidade, prazo, complexidade e pendencias;
- alinhamento estrategico, consenso e participacao;
- riscos de demanda, execucao, desapropriacao e interdependencia.

Esses fatores nao devem ser rasterizados.

### Fatores hibridos

Os fatores hibridos exigem combinar localizacao, rede e escopo do projeto. Sao os casos em que a premissa depende simultaneamente de onde o projeto esta, como ele se conecta e que tipo de ativo ele entrega.

## Implicacao para o modulo

O ranqueamento final nao deve ser baseado em uma unica grade statewide. O desenho tecnicamente mais coerente e:

1. construir uma grade de favorabilidade apenas para os fatores locacionais e territoriais;
2. construir indicadores de rede para acessibilidade, saturacao, seguranca e conectividade;
3. manter atributos de projeto e risco fora da grade;
4. agregar tudo no nivel do projeto antes da ponderacao multicriterio.

Com isso, a grade vira uma camada estruturante do modelo, mas nao substitui a analise de rede nem os atributos intrinsecos dos projetos.
