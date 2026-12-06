# Piloto de busca no DJEN/TJRO em novembro de 2026

Use a [skill djen-teor](../../.agents/skills/djen-teor/SKILL.md) para
reproduzir as consultas. O navegador pode consumir o mesmo manifesto, os
mesmos Parquets e os mesmos ponteiros. O piloto usa um cliente Python com
DuckDB 1.5.5 e acesso direto ao Internet Archive.

Veja também os [experimentos com Fightin’ Words e PISA](djen-experimentos-fightin-words-pisa.md)
sobre o mesmo recorte.

O [teste com Lucene e Tantivy](djen-lucene-tantivy.md) acrescenta outubro e
mede o agente consultando dois pacotes mensais no mesmo processo de busca.

[Manifesto público dentro do ZIP](https://archive.org/download/causaganha-djen-tjro-2026-11-47661032474-1/indice.zip/coverage.json) ·
[Manifesto da rodada com arquivos separados](https://archive.org/download/causaganha-djen-tjro-2026-11-47659761897-1/coverage.json).

## Cobertura

Os 21 ZIPs publicados no item `djen-tjro-2026` somaram 157.865.103 bytes.
O inventário e o SHA-1 de cada ZIP foram conferidos. Os arquivos contêm
133.318 comunicações e 131.718 grupos pesquisáveis de CNJ e teor. O
manifesto lista os dias 02 a 06, 09 a 13, 16 a 20, 23 a 27 e 30 de
novembro. Os dias 01, 07, 08, 14, 15, 21, 22, 28 e 29, outros cadernos
e o JURIS ficam fora do recorte.

Para abrir o teor, siga o ponteiro até o membro JSON do ZIP original e
confira o ID e o hash oficiais da comunicação. No piloto, um grupo reúne
comunicações do mesmo CNJ com o mesmo texto bruto. Os ponteiros de todas
as comunicações do grupo permanecem disponíveis, inclusive quando as
datas diferem.

## Comparação dos índices

| Artefato ou medição | Resultado |
|---|---:|
| DuckDB FTS com corpo | 643.575.808 bytes |
| DuckDB FTS copiado sem corpo | 133.443.584 bytes |
| Parquets de ocorrências, 21 segmentos diários | 195.927.893 bytes |
| Parquet de ocorrências, segmento mensal | 205.475.276 bytes |
| Pacote mensal publicado por blocos de termos, incluindo comprimento, ponteiros e citações | 213.930.565 bytes |
| Cópia local de análise, incluindo espaço alocado pelo build | 1.575.235.584 bytes |

O DuckDB conserva os IDs e os escores dos 20 primeiros resultados de
`prescrição intercorrente` após remover a coluna de corpo, copiar o
banco e reabrir o arquivo final somente para leitura. O bloco posicional
e o DuckDB FTS têm 19 IDs em comum nessa consulta. O FTS usa stemmer
português. O bloco posicional normaliza caixa e acentos e conserva os
tokens, inclusive os de uma frase entre aspas.

No índice invertido, o SQL calcula a frequência documental a partir de
todos os segmentos solicitados e usa a mesma contagem e comprimento médio
do corpus antes de ordenar e limitar. A paridade diária/mensal foi exata
nos 20 IDs, na ordem e nos escores, tanto para `prescrição intercorrente`
como para `"prescrição intercorrente" "execução fiscal"`. Nesta prova os
dois formatos partem do mesmo conjunto de IDs, com o texto duplicado
roteado pelo primeiro dia do grupo. O teste de regressão verifica a ordem
e a adjacência de uma frase, dois ponteiros no mesmo grupo e a retenção
dos incisos I e III do art. 487 do CPC em um único documento.

Para comparar os formatos, rode a primeira consulta com e sem `--daily`
e compare os JSONs. O comando `build` compara o ranking do FTS antes e
depois da compactação e falha em caso de divergência.

### Contrato dos artefatos

Leia `coverage.json` do item da rodada. Ele fornece os dias e as
identidades SHA-256 dos artefatos. Depois de normalizar caixa e acentos,
o primeiro byte do MD5 do termo, módulo 64, dá o número de
`term-N.parquet`. Cada linha do bloco fornece `term`, `id`, `tf` e
`positions`. Use `lengths.parquet` para o comprimento do documento e
as estatísticas do corpus, `pointers.parquet` para resolver o resultado e
`citations.parquet` para as ocorrências de lei, artigo e dispositivo.
Os IDs numéricos pertencem à rodada. Use o ID e o hash oficiais da
comunicação para verificar um original entre rodadas.

O workflow empacota os Parquets e o manifesto em `indice.zip`, com
um membro por artefato. O consumidor pede os membros por URL, usando
o acesso seletivo do Archive, e verifica cada bloco contra o manifesto.
O primeiro ensaio enviou objetos separados. A aceitação de todos os
PUTs antecedeu a disponibilidade integral no GET público. Após o fim
do workflow, o inventário ainda listava 53 arquivos sem o manifesto.
Na leitura posterior, o manifesto e os 67 Parquets listados estavam
disponíveis no inventário, com os tamanhos esperados.
No ensaio seguinte, a mesma busca usou o manifesto e os membros do
ZIP público de 213.900.783 bytes. Os 20 resultados coincidiram com
a consulta local, sem baixar o ZIP inteiro.

## Tarefa A — cinco publicações sobre execução fiscal

Consulta da skill: `search '"prescrição intercorrente" "execução fiscal"'`.
Dos 20 resultados, estas cinco comunicações têm material diretamente
pertinente ao reconhecimento ou à extinção por prescrição intercorrente.

| CNJ | Data | Órgão | Tipo DJEN | Original |
|---|---|---|---|---|
| 7008628-97.2019.8.22.0002 | 2026-11-24 | Ariquemes, 2ª Vara Cível | Sentença | [795326538](https://archive.org/download/djen-tjro-2026/djen-2026-11-24-TJRO.zip/TJRO-D-2026-11-24_3.json) |
| 0000126-46.2014.8.22.0010 | 2026-11-09 | Rolim de Moura, 1ª Vara Cível | Sentença | [779033810](https://archive.org/download/djen-tjro-2026/djen-2026-11-09-TJRO.zip/TJRO-D-2026-11-09_2.json) |
| 7022732-05.2016.8.22.0001 | 2026-11-12 | Porto Velho, Vara de Execuções Fiscais | Intimação | [784306045](https://archive.org/download/djen-tjro-2026/djen-2026-11-12-TJRO.zip/TJRO-D-2026-11-12_7.json) |
| 0004028-47.2013.8.22.0008 | 2026-11-24 | Espigão do Oeste, 1ª Vara Genérica | Intimação | [795442562](https://archive.org/download/djen-tjro-2026/djen-2026-11-24-TJRO.zip/TJRO-D-2026-11-24_4.json) |
| 0009582-63.2013.8.22.0007 | 2026-11-04 | Cacoal, 2ª Vara Cível | Sentença | [775870175](https://archive.org/download/djen-tjro-2026/djen-2026-11-04-TJRO.zip/TJRO-D-2026-11-04_7.json) |

O comando `original` conferiu o ID 795326538 e o hash
`on1OxBm7ZEJtlvGHaTpdav8Y3revpE` no JSON do Archive. O teor declara a
extinção do crédito em virtude da prescrição intercorrente.

| Operação | Tempo até produzir resultado | Requisições HTTP | Bytes recebidos |
|---|---:|---:|---:|
| Busca no Parquet mensal local | 0,305 s | 0 | 0 |
| Busca nos segmentos diários locais | 0,427 s | 0 | 0 |
| Busca da skill pelo manifesto público, cache frio | 12,595 s | 12 | 16.326.037 |
| Busca da skill pelo manifesto público, cache quente | 0,808 s | 0 | 0 |
| Busca da skill pelos membros do ZIP público, cache frio | 11,300 s | 12 | 16.314.208 |
| Busca da skill pelos membros do ZIP público, cache quente | 0,817 s | 0 | 0 |
| Busca remota, cache frio, com o inventário do Archive | 9,452 s | 11 | 16.326.681 |
| Busca remota, cache quente, com inventário e blocos locais | 0,266 s | 0 | 0 |
| Abrir o original 795326538 no Archive | 9,060 s | 2 | 5.447.553 |

As requisições do CLI contam o GET inicial e os redirecionamentos. A
contagem de bytes mede o corpo recebido pelo agente, sem cabeçalhos.
O primeiro acesso baixou três blocos de termos, as duas tabelas
auxiliares e o manifesto. O cliente conferiu os SHA-256. Os 20
resultados, os escores e os ponteiros coincidiram com a consulta local.
O ensaio remoto com o inventário verificou o SHA-1 de cada objeto
baixado e usou a mesma função de busca da skill. Os 20 resultados,
os escores e os ponteiros coincidiram com a consulta local.

DuckDB com `httpfs` também executou a mesma consulta diretamente sobre
os Parquets do Archive e devolveu os mesmos 20 resultados em 18,712 s.
Esse ensaio mediu tempo de consulta, sem instrumentar bytes e
requisições internas. Os tempos da skill começam após interpretar os
argumentos do CLI e incluem produzir o JSON.

A consulta pontual ao CNJ `0028980-94.2007.8.22.0010` leu o
Protobuf público em 2,324 s, com 2 requisições e 1.492 bytes. O
leitor retornou 16 comunicações com endereço para o original.
A segunda página lexical retornou outros 20 resultados sem interseção.
`citation CPC 487 --provision III` retornou as mesmas 1.033 linhas
no Archive e na cópia local. Como o cache já tinha os ponteiros,
o comando recebeu 409.874 bytes em 2 requisições e levou 3,167 s.

## Tarefa B — triagem de decisões sobre prescrição intercorrente

O comando `audit` percorreu todos os textos locais com menção literal
normalizada, incluindo tipos além de Sentença. Encontrou 2.193
comunicações, em 2.136 CNJs distintos. Os rótulos são triagem por trecho
operativo. Um mesmo processo pode ter publicações em categorias
diferentes. Redações indiretas, conflitos e citações exigem revisão do
original. A triagem não estabelece o desfecho de cada CNJ.

| Classificação | Comunicações | CNJs distintos | Após refinar para execução fiscal |
|---|---:|---:|---:|
| Reconhecimento | 277 | 259 | 249 |
| Rejeição | 7 | 7 | 1 |
| Abertura de vista | 799 | 799 | 760 |
| Inconclusivo | 1.110 | 1.078 | 217 |

| CNJ | Data | Classificação | Trecho de apoio | Original |
|---|---|---|---|---|
| 7002194-51.2017.8.22.0006 | 2026-11-03 | Reconhecimento | “reconheço a PRESCRIÇÃO INTERCORRENTE” | [774547421](https://archive.org/download/djen-tjro-2026/djen-2026-11-03-TJRO.zip/TJRO-D-2026-11-03_1.json) |
| 7002492-70.2018.8.22.0018 | 2026-11-04 | Rejeição | “REJEITO a preliminar de prescrição intercorrente” | [775275729](https://archive.org/download/djen-tjro-2026/djen-2026-11-04-TJRO.zip/TJRO-D-2026-11-04_5.json) |
| 7000800-04.2025.8.22.0014 | 2026-11-02 | Abertura de vista | “intime-se a parte exequente para se manifestar quanto à prescrição intercorrente” | [773755604](https://archive.org/download/djen-tjro-2026/djen-2026-11-02-TJRO.zip/TJRO-D-2026-11-02_1.json) |
| 7000856-47.2019.8.22.0014 | 2026-11-02 | Inconclusivo | “começará a fluir o prazo da prescrição intercorrente” | [773448098](https://archive.org/download/djen-tjro-2026/djen-2026-11-02-TJRO.zip/TJRO-D-2026-11-02_1.json) |

`audit` gerou a tabela completa em JSON em 17,774 s. O refinamento
`audit --fiscal` reutilizou a cópia local e selecionou 1.227 comunicações
em 12,388 s. Ambos fizeram zero requisições. O refinamento inclui casos
cuja classe ou corpo menciona execução fiscal.

## Escolha do caminho de consulta

Use o Protobuf remoto para um CNJ específico. Para palavras em consultas
repetidas sobre o mesmo período, mantenha no cache os blocos usados. Para
abrir muito teor ou revisar todos os candidatos de um mês, baixe os ZIPs
diários desse recorte e prepare `local.duckdb` uma vez. O ZIP com um JSON
de lote custou 5,45 MB na abertura pontual da tarefa A, motivo para medir
um derivado com um membro por publicação ou offsets menores.

Mantenha os Parquets anuais locais quando consultar vários meses em
sequência ou precisar da camada tabular para cruzamentos. A cópia integral
de comunicações e textos do TJRO/2026 custa 1.189.781.774 bytes no
inventário do Archive, cerca de 7,5 vezes os ZIPs testados para novembro.
O piloto verificou esse tamanho no inventário, sem baixar os dois
Parquets anuais. O teste remoto atingiu a meta experimental de cinco
segundos com cache quente e na consulta do CNJ. A busca fria e a
abertura do original ficaram acima da meta. Para atacar o custo frio,
meça leitura por faixa dentro dos blocos de termos e distribua os
ponteiros em partições que permitam buscar apenas os IDs da página.

DuckDB conferiu remotamente os esquemas dos dois Parquets anuais. A
chave de junção é `VARCHAR` dos dois lados, e a data da comunicação é
`DATE`. No teste de uma faixa de um byte do Parquet publicado, o
Archive retornou `206`, sem `Access-Control-Allow-Origin` para a origem
do Pages. O GET do mesmo bloco como membro do ZIP retornou `302 → 200`
com `Access-Control-Allow-Origin: https://franklinbaldo.github.io` na
resposta final. A verificação usou HTTP com cabeçalho de origem, sem
executar o fluxo de busca em um navegador.
