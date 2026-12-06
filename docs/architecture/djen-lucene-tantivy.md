# Busca local no DJEN com dois índices mensais

**Para o agente que baixa um tribunal e repete buscas locais, recomendo Tantivy
com índice posicional mensal e BM25 calculado sobre os meses selecionados.**
Em outubro e novembro juntos, o processo novo conseguiu obter os 20 resultados
fiscais com seus ponteiros em 40 ms. O Lucene fez a mesma consulta em 407 ms e
economizou 8,87 MB no download dos pacotes. Ambos ficaram abaixo da meta de 5 s
com os índices em disco. Os números completos, identificadores do top 20 e hashes
dos pacotes estão no [registro das medições](djen-lucene-tantivy-medicoes.json).

| Medição no executor Linux | Lucene | Tantivy |
|---|---:|---:|
| ZIP de outubro, índice e ponteiros | 148.982.521 B | 153.686.892 B |
| ZIP de novembro, índice e ponteiros | 127.553.299 B | 131.674.256 B |
| ZIP auxiliar para os 519 grupos recorrentes | 541.142 B | 590.055 B |
| Total a transferir para pesquisar o par corrigido | **277.076.962 B** | **285.951.203 B** |
| ZIP único deduplicado com os mesmos ponteiros | 274.222.065 B | 282.263.714 B |
| Construir outubro / novembro a partir dos tokens | 17,13 / 13,42 s | 11,05 / 9,65 s |
| Extrair os três ZIPs locais e verificar SHA-256 | 1,370 s | 1,562 s |
| Iniciar o leitor em outro processo e receber o top 20 fiscal | 367,83 ms | 4,10 ms |
| Iniciar o leitor, receber top 20 e consultar os ponteiros | **407,31 ms** | **39,57 ms** |
| Busca aquecida, p50 / p95 (60 buscas, só ranking) | 1,70 / 3,64 ms | 0,80 / 1,12 ms |

O teste usou quatro CPUs lógicas AMD EPYC no Ubuntu 24.04, OpenJDK 21.0.13.1 e Rust
1.100.1. A medição de processo novo inclui o lançamento do leitor e a resolução de
metadados via DuckDB no processo Python que o invocou. O cache de páginas do sistema
operacional estava disponível. O download inicial e a abertura dos originais têm custos
separados. Na primeira consulta fiscal, abrir o primeiro resultado diretamente no Archive
custou **8,727 s, duas requisições e 5.271.144 bytes**. O leitor conferiu o ID
`756956085`, o hash oficial e o hash integral do grupo.
[Original de 15 de outubro](https://archive.org/download/djen-tjro-2026/djen-2026-10-15-TJRO.zip/TJRO-D-2026-10-15_4.json).

Nos dois motores, as 12 consultas passaram no confronto do conjunto completo com a
varredura dos textos. Dentro de cada motor, os dois meses com correção reproduziram
exatamente a ordem e os escores do índice único deduplicado. Entre os motores, os IDs
coincidiram nas 220 posições (11 listas de 20 e uma vazia), com escalas de escore
diferentes. A primeira execução independente também reproduziu esses IDs e escores dentro
de cada motor. [Rodada final e artefatos](https://github.com/franklinbaldo/causaganha/actions/runs/47666747326) ·
[Primeira rodada](https://github.com/franklinbaldo/causaganha/actions/runs/47666504708).

O controle em Tantivy calculou BM25 separadamente por mês e misturou as listas.
A ordem mudou nas 11 consultas com resultados. Em `"execução fiscal"`, só 15 dos
20 grupos coincidiram com a referência. Compartilhar as estatísticas já recuperou
a ordem nas 11 consultas. Descontar os 519 grupos repetidos recuperou também os
escores bit a bit. Essa distinção permite avaliar o custo da deduplicação ao testar
um período mais longo.

O teste reproduz o trabalho de um agente que recebe índices prontos de outubro e novembro
de 2026 do TJRO. O publicador lê os ZIPs originais uma vez, normaliza o texto com a regra
lexical do piloto e grava cada termo com frequência e posições. Cada pacote mensal contém
o índice e um Parquet de ponteiros com CNJ, data, órgão, tipo, URL do membro no ZIP, ID e hash
oficiais. O agente pesquisa os pacotes que já estão em disco. Só precisa da rede para
adquirir um pacote ou abrir um original.

Lucene 10.3.1 (Java) e Tantivy 0.25.0 (Rust) são implementações independentes. No Lucene,
um `IndexSearcher` consulta os dois meses através de um `MultiReader`. No Tantivy, um
`Bm25StatisticsProvider` soma a quantidade de documentos, o comprimento do campo e a
frequência documental dos termos nos meses abertos. Cada leitor recebe essa mesma
estatística **antes** de selecionar seus melhores resultados.
[Lucene MultiReader](https://lucene.apache.org/core/10_3_1/core/org/apache/lucene/index/MultiReader.html) ·
[Tantivy Searcher](https://docs.rs/tantivy/0.25.0/tantivy/struct.Searcher.html).

## Corpus e controles

| TJRO | ZIPs | Comunicações | Grupos de CNJ e texto bruto | Bytes dos ZIPs originais |
|---|---:|---:|---:|---:|
| Outubro | 22 | 160.013 | 156.927 | 187.158.285 |
| Novembro | 21 | 133.318 | 131.718 | 157.865.103 |
| Dois meses | 43 | 293.331 | 288.126 distintos | 345.023.388 |

Há 519 grupos presentes em ambos os meses. O agente que só abre novembro precisa encontrá-los
em novembro. Ao abrir os dois meses, precisa exibir uma linha por grupo e recuperar todos os
ponteiros. Para comparar esse resultado com um índice único deduplicado, o teste constrói
um pequeno índice auxiliar com uma cópia de cada grupo repetido. Na consulta conjunta, os
leitores subtraem as estatísticas desse auxiliar. Os resultados usam o escore decrescente e
um identificador estável crescente para desempatar. O ID numérico usa 60 bits do SHA-256 do
grupo, com verificação de colisões sobre este corpus. O Parquet preserva também o hash completo.
Trate esse inteiro como `BIGINT` ou string em consumidores JavaScript.

Foram construídas duas referências independentes por motor. A primeira indexa as mesmas
288.645 entradas físicas dos pacotes mensais. A segunda indexa os 288.126 grupos distintos.
O teste compara cada referência à consulta correspondente nos dois pacotes. Também compara
o conjunto **inteiro** de IDs de cada consulta com uma varredura dos textos normalizados,
independente dos motores. O arquivo de consultas usa `|` para exigir todas as cláusulas.
Palavras na mesma cláusula formam uma frase consecutiva. A consulta de incisos neste ensaio
é lexical. A pesquisa estruturada por dispositivo continua disponível na skill do piloto.

A leitura direta dos textos encontrou 1.991 grupos contendo as quatro palavras
`prescrição`, `intercorrente`, `execução` e `fiscal`. Exigir as duas frases exatas
`"prescrição intercorrente" "execução fiscal"` reduziu o conjunto a 1.919 grupos.
A frase invertida `"intercorrente prescrição"` ocorre em 390 grupos. A consulta
de controle com um termo ausente retornou zero.

## Obter os pacotes do teste

Os pacotes desta rodada estão em um artefato temporário do GitHub Actions, disponível
até 13 de dezembro de 2026. O download conjunto dos dois motores tem 563.028.961 bytes.
O piloto Parquet de novembro continua disponível no Internet Archive.
[Pacotes mensais da rodada](https://github.com/franklinbaldo/causaganha/actions/runs/47666747326/artifacts/15995251747) ·
[Manifesto do piloto no Archive](https://archive.org/download/causaganha-djen-tjro-2026-11-47661032474-1/indice.zip/coverage.json).

Para usar só o leitor Tantivy em Linux, estes comandos baixam os índices montados
e compilam o executável do experimento. A linha de consulta usa o mesmo formato do
teste. Para pesquisar outro assunto, substitua a segunda coluna pelos tokens
normalizados e use `|` entre cláusulas obrigatórias.

```sh
work=$(mktemp -d)
cache="$work/read/tantivy"
gh run download 47666747326 -R franklinbaldo/causaganha -n djen-monthly-indexes -D "$work/packages"
for layout in 2026-10 2026-11 overlap; do
  unzip -oq "$work/packages/tantivy-$layout.zip" -d "$cache/$layout"
done
export CARGO_TARGET_DIR="$work/target"
cargo build --locked --release --manifest-path experiments/djen_engines/Cargo.toml
printf 'fiscal\tprescricao intercorrente|execucao fiscal\n' > "$work/query.tsv"
"$work/target/release/djen-tantivy-bench" lookup "$work/query.tsv" \
  "$cache/overlap/index" "$cache/2026-10/index" "$cache/2026-11/index"
```

## Reproduzir a construção em Linux

Use JDK 21, Cargo com o toolchain do arquivo de ambiente da rodada, `uv`, `curl` e
`/usr/bin/time`. Na raiz do repositório, forneça um diretório vazio em disco local.

```sh
work=$(mktemp -d)
bash experiments/djen_engines/run.sh "$work"
cat "$work/results/summary.json"
```

O script confere os SHA-1 dos 43 ZIPs fixados, os SHA-512 dos JARs e o
`Cargo.lock`. Grava manifesto, tamanhos, hashes, versões, tempos de construção
e latência. O leitor abre o índice em outro processo após fechar o escritor.
Cada rodada faz uma primeira passagem e cinco passagens aquecidas pelas 12 consultas,
seguidas de uma enumeração integral para verificar pertinência e corte nos 20 primeiros.
Os escores são comparados bit a bit dentro de cada motor. Cada pacote ZIP inclui o
manifesto e hashes SHA-256 de seus membros.

Para repetir uma busca sem reconstruir, descompacte os dois ZIPs mensais e o
ZIP `overlap` do **mesmo motor e da mesma rodada** em diretórios separados.
O exemplo abaixo usa o executável compilado pelo experimento. Para pesquisar só
um mês, passe `-` no lugar do índice auxiliar e indique só o diretório daquele mês.

```sh
cache="$work/read/tantivy"
cache_lucene="$work/read/lucene"
for engine in lucene tantivy; do
  for layout in 2026-10 2026-11 overlap; do
    unzip -oq "$work/packages/$engine-$layout.zip" -d "$work/read/$engine/$layout"
  done
done
printf 'fiscal\tprescricao intercorrente|execucao fiscal\n' > consulta.tsv
"$work/target/release/djen-tantivy-bench" lookup consulta.tsv \
  "$cache/overlap/index" "$cache/2026-10/index" "$cache/2026-11/index"

java -cp "$work/jars:$work/jars/*" LuceneBench lookup consulta.tsv \
  "$cache_lucene/overlap/index" "$cache_lucene/2026-10/index" "$cache_lucene/2026-11/index"
```

No resultado, cada par tem o ID do grupo e os bits do escore BM25 em ponto flutuante.
Para cada ID, abra o DuckDB no diretório `$cache` e vincule `$gid` ao ID numérico.
Cada linha dos Parquets dos meses abertos representa uma comunicação.

```sql
SELECT cnj, date, court, kind, communication, hash, url
FROM read_parquet('2026-*/2026-*/pointers.parquet')
WHERE gid = $gid ORDER BY date, communication;
```

Para abrir o original, use a URL do membro JSON, selecione a comunicação pelo ID e confira
o hash. O grupo do processo **7008463-67.2026.8.22.0014** tem publicações em 12 de outubro e
13 de novembro. Em uma leitura independente do Internet Archive, o membro de outubro custou
5.447.155 bytes, duas requisições e 8,597 s. A comunicação `753502455` conferiu pelo ID,
hash oficial e SHA-256 do CNJ e texto bruto.
[Original de 12 de outubro](https://archive.org/download/djen-tjro-2026/djen-2026-10-12-TJRO.zip/TJRO-D-2026-10-12_1.json).

O índice auxiliar deste teste cobre exatamente a interseção de **dois** meses.
Para uma janela de vários anos, um grupo publicado em três meses precisa ter duas cópias
descontadas quando os três são selecionados. Somar indiscriminadamente todas as correções
por pares daria três descontos. Um formato de produção pode registrar os meses e as
estatísticas por grupo recorrente, ou consolidar um ano e tratar a interseção entre anos.
Esse custo depende da recorrência real no período maior.
