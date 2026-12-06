# Experimentos de contraste lexical e compressão no DJEN

Os dois experimentos usam os ZIPs do [piloto DJEN/TJRO de novembro de 2026](djen-teor-piloto-2026-11.md).
O Fightin’ Words mede quais termos sobrevivem numa representação
contrastiva. O PISA mede quanto a ordem dos documentos afeta a
compressão das mesmas listas de ocorrências.

## Fightin’ Words

A amostra tem 29 CNJs distintos. Inclui as cinco publicações fiscais
da tarefa A e seis candidatos de cada rótulo da triagem da tarefa B.
Os rótulos servem à seleção da amostra e à conferência posterior.
Para formar uma consulta de vizinhança, o script seleciona até 24 termos
do texto por peso TF-IDF e consulta todo o mês por BM25. Exclui o
próprio CNJ e cópias do mesmo corpo. O contraste compara cada publicação
com seus três vizinhos, e o controle usa três documentos aleatórios
distintos tirados de uma amostra fixa de 128 textos do mês.

A implementação de [Wigder](https://github.com/Wigder/fightin_words/tree/50dfbff4be606477b7e974813a7d7768b4f398da)
aplica o log-odds de [Monroe, Colaresi e Quinn](https://languagelog.ldc.upenn.edu/myl/Monroe.pdf)
a palavras e sequências de até três palavras. O script testa um prior
simétrico e um prior informado pelas contagens dos 128 textos de fundo,
igualando a massa total do prior por comparação.

| Prior e referência | Termos dos 16 primeiros ausentes dos vizinhos, média | Cinco publicações que retêm todos os termos da consulta, com 16 / 32 / 64 expressões | Bytes gzip com 64 expressões |
|---|---:|---:|---:|
| Simétrico, três vizinhos | 5,52 | 0 / 1 / 1 | 9.829 |
| Simétrico, três aleatórios | 0,79 | 2 / 5 / 5 | 8.989 |
| Informado, três vizinhos | 4,66 | 0 / 0 / 1 | 11.438 |
| Informado, três aleatórios | 0,59 | 0 / 0 / 3 | 10.484 |

Os corpos dos mesmos 29 documentos empregam 49.079 bytes no mesmo
contêiner JSON/gzip. A medição das assinaturas inclui as expressões
e os escores, sem ponteiros ou estruturas para consultar. O tempo de
geração e avaliação foi 23,94 s com prior simétrico e 26,85 s com
prior informado, com dados locais e sem transferência HTTP.

A cobertura das cinco publicações é uma checagem de presença dos termos
`prescrição intercorrente execução fiscal`, sem exigir ordem, adjacência
ou ranking. Mesmo nessa checagem, o contraste local elimina termos
necessários para encontrar quatro das cinco publicações. O controle
aleatório preserva melhor o vocabulário temático nessa amostra. A métrica
de ausência mede o contraste literal. Ela favorece o método que foi
construído para distinguir o texto dos vizinhos e não mede relevância
jurídica. A revisão da amostra encontrou nomes de partes e expressões
administrativas entre os primeiros lugares, além de termos úteis como
`penhora` e `ano de suspensão`. A presença de um trigrama do trecho
operativo da triagem ocorreu em 2 de 29 assinaturas dos vizinhos, nos
dois priors. Essa checagem usa a triagem anterior como referência textual.

Para reproduzir a partir da cópia do piloto já construída, execute na
raiz do repositório. Acrescente `--informative` e use outro arquivo de
saída para o tratamento com prior informado.

```sh
PYTHONPATH=src uv run --no-project --python 3.12 --with duckdb==1.5.5 \
  --with 'fightin-words @ git+https://github.com/Wigder/fightin_words.git@50dfbff4be606477b7e974813a7d7768b4f398da' \
  --with 'scikit-learn==1.9.1' --with 'numpy==2.5.3' \
  python experiments/djen_fightin_words.py cache/tjro-2026-11 fightin-words.json
```

## PISA com reordenação por similaridade

O [workflow](../../.github/workflows/djen-pisa-experiment.yml) verifica
os ZIPs no Archive e exporta um JSONL com um registro por grupo de CNJ
e teor. O exportador normaliza caixa e acentos e usa os mesmos tokens
alfanuméricos do índice segmentado. O comparador executa duas variantes
na [imagem oficial do tutorial do PISA](https://github.com/pisa-engine/pisa/blob/main/test/docker/tutorial/instructions.md)
com SHA-256 fixado no workflow.

- Ordem cronológica do piloto, com desempate pelo hash do grupo.
- [Recursive Graph Bisection](https://pisa-engine.github.io/pisa/book/guide/reordering.html),
  com o léxico de documentos remapeado para manter a identidade original.

As variantes usam o mesmo codec `block_simdbp`, BM25 com `k1=1.2` e
`b=0.75`, e as mesmas dez consultas conjuntivas com limite de 20
resultados. O pacote medido inclui as ocorrências comprimidas,
estatísticas WAND e os dois léxicos. O PISA verifica a descompressão
das ocorrências durante a construção. O benchmark é sobre arquivos
locais e usa IDs e frequências. No piloto publicado, posições continuam
a confirmar a adjacência nas consultas entre aspas.

A [execução validada](https://github.com/franklinbaldo/causaganha/actions/runs/47664283541)
usou 21 ZIPs, 133.318 comunicações e 131.718 grupos pesquisáveis.

| Medição | Ordem cronológica | Recursive Graph Bisection |
|---|---:|---:|
| Ocorrências comprimidas | 42.841.710 B | 37.672.840 B |
| Ocorrências, WAND e léxicos | 66.698.141 B | 61.529.271 B |
| Tempo mediano local, q50 | 130 µs | 88 µs |
| Tempo local, q95 | 812 µs | 553 µs |
| Publicações fiscais de referência entre os 20 primeiros | 5/5 | 5/5 |

A reordenação economizou **12,07%** nas ocorrências e **7,75%**
no pacote com seus metadados. As duas variantes retornaram os mesmos
198 pares de documento e escore nas dez consultas. Nove listas
mantiveram a ordem inteira. Em `alienacao fiduciaria`, houve troca
de ordem entre resultados com o mesmo escore. Os tempos são do
benchmark local do PISA em uma rodada no runner, sem download de arquivo,
abertura do teor ou ida ao Archive.

O artefato `djen-pisa-results` da execução contém os arquivos TREC,
os tamanhos e os tempos. Compare os rankings com
`diff -u chronological.trec bp.trec`. Para ignorar desempates, projete
consulta, documento e escore, ordene e compare os dois lados.

## Decisão para o piloto

Use Fightin’ Words para explicar diferenças depois de recuperar
documentos ou para explorar grupos parecidos. A baixa cobertura da
consulta fiscal mostra o custo de usar a assinatura como única entrada
da busca. Para compactar a busca lexical, continue com PISA como
referência de compressão e reordenação. Para decidir se o ganho chega
ao agente, ainda é preciso medir um formato de transporte com posições
e com leitura seletiva no Archive.
