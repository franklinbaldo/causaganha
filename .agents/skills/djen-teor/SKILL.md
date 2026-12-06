---
name: djen-teor
description: Pesquise publicações e teor no DJEN arquivado, por CNJ, palavras ou dispositivo. Use para consulta pontual, levantamento auditável e análise local de recortes.
---

# Consulte o teor do DJEN

Execute na raiz deste checkout. Defina `ROOT` como o endereço HTTPS do item
publicado, sem `/coverage.json`, ou como um diretório de artefatos locais.
Consulte o [relatório do piloto](../../../docs/architecture/djen-teor-piloto-2026-11.md)
para obter o endereço da rodada validada.
A implementação e os artefatos são independentes do site.

```sh
ROOT=https://archive.org/download/causaganha-djen-tjro-2026-11-47661032474-1/indice.zip
curl -fLsS "$ROOT/coverage.json"
uv run python -m causaganha.indice_teor.piloto_djen --root "$ROOT" coverage
```

Em um sandbox com apenas o checkout e `uv`, as consultas e a análise
sobre ZIPs rodam com DuckDB como única dependência adicional.

```sh
PYTHONPATH=src uv run --no-project --python 3.12 --with duckdb==1.5.5 \
  python -m causaganha.indice_teor.piloto_djen --root "$ROOT" coverage
```

Use os ZIPs e as datas do manifesto como limite de cobertura. Datas sem ZIP
ficam fora do levantamento, inclusive quando não houve expediente. Um zero
no índice só descreve o recorte e a consulta executados.

## Consulta pontual

```sh
uv run python -m causaganha.indice_teor.piloto_djen --root "$ROOT" cnj 0028980-94.2007.8.22.0010
uv run python -m causaganha.indice_teor.piloto_djen --root "$ROOT" search '"prescrição intercorrente" "execução fiscal"'
uv run python -m causaganha.indice_teor.piloto_djen --root "$ROOT" search '"prescrição intercorrente" "execução fiscal"' --offset 20
uv run python -m causaganha.indice_teor.piloto_djen --root "$ROOT" citation CPC 487 --provision III
```

Para CNJ, percorra todo o vetor `publicacoes` do Protobuf. A data, o caderno
e o membro JSON localizam o lote original conforme o
[contrato do índice por CNJ](../../../docs/architecture/djen-original-zip-index.md).
Para palavras, use os 20 resultados padrão e avance com `--offset`.
Aspas exigem tokens adjacentes e na ordem, com normalização de caixa e acento.
Cada resultado lexical inclui todas as comunicações agrupadas pelo mesmo texto
e CNJ. Escolha o ponteiro cuja data e órgão correspondam ao pedido.

Para abrir o original, passe a URL do membro, o ID e o hash do resultado.

```sh
uv run python -m causaganha.indice_teor.piloto_djen --root "$ROOT" original "$URL" "$ID" "$HASH"
curl -fLsS "$URL" > membro.json
```

O comando Python confere ID e hash no lote. O curl retorna o membro inteiro.
O CLI escreve tempos em stderr. Na busca HTTPS, contabiliza requisições
incluindo redirecionamentos e bytes úteis dos corpos recebidos, com cache em
`.djen-cache` ou em `--cache DIRETORIO` antes do subcomando.

## Levantamento de um recorte

Use `search --all --start AAAA-MM-DD --end AAAA-MM-DD` para percorrer todos os
candidatos da consulta. Use `--court` ou `--kind Sentença` quando o pedido
explicitamente delimitar o órgão ou o tipo do DJEN. Um teor de sentença também
pode aparecer em uma publicação classificada como intimação. Para cobrir um
semestre, percorra cada partição disponível e liste separadamente as ausentes.

Para a triagem de prescrição intercorrente, rode `audit` sobre uma cópia local.
Revise os trechos e abra o original quando a regra capturar precedente, relatório,
pedido da parte ou comandos conflitantes. Registre reconhecimento, rejeição,
abertura de vista ou inconclusivo por publicação. Preserve o ponteiro mesmo
quando várias publicações pertencerem ao mesmo processo.

## Análise intensiva no sandbox

Para o piloto, baixe os ZIPs mensais e prepare uma cópia local reutilizável.

```sh
uv run python -m causaganha.indice_teor.piloto_djen --root cache/tjro-2026-11 fetch
uv run python -m causaganha.indice_teor.piloto_djen --root cache/tjro-2026-11 seed
uv run python -m causaganha.indice_teor.piloto_djen --root cache/tjro-2026-11 audit --csv > candidatos.csv
uv run python -m causaganha.indice_teor.piloto_djen --root cache/tjro-2026-11 audit --fiscal > fiscais.json
```

`fetch` reaproveita os ZIPs conferidos contra o inventário do Archive.
`audit` reaproveita `local.duckdb`. Em um cache compartilhado, mantenha
essa cópia fora do Git. Para reproduzir os dois índices, execute `build` após
`seed`. Depois de `build`, `search --daily` usa a segmentação diária local.

Para preparar um recorte a partir dos Parquets anuais, use o cache compartilhado
com o construtor de teor.

```sh
uv run python -m causaganha.indice_teor.piloto_djen --root cache annual --start 2026-11-01 --end 2026-11-30 --output novembro.parquet
```

Para fazer a mesma junção à mão, baixe `comunicacoes.parquet` e `textos.parquet` do
[item DJEN/TJRO 2026](https://archive.org/details/djen-tjro-2026) com
`curl -fL --continue-at - -o ARQUIVO URL`. Em DuckDB, filtre as comunicações
pela data e junte `c.texto_id = t.id`.

```sql
SELECT c.id, c.numero_processo, c.data_disponibilizacao,
       c.nome_orgao, c.tipo_documento, t.texto
FROM read_parquet('comunicacoes.parquet') c
JOIN read_parquet('textos.parquet') t ON c.texto_id = t.id
WHERE c.data_disponibilizacao >= DATE '2026-11-01'
  AND c.data_disponibilizacao < DATE '2026-12-01';
```

O download integral destes dois Parquets anuais custa 1.189.781.774 bytes,
mesmo para estudar um mês. Neste recorte, os ZIPs diários somaram
157.865.103 bytes. Use a mesma cópia nos refinamentos e meça-os sem novo
download.

### Repetir buscas locais em dois meses do TJRO

Para pesquisar outubro e novembro de 2026 com o agente offline após baixar os
índices, use o leitor Tantivy e os pacotes mensais do experimento. Os dois
pacotes e o auxiliar das republicações somam 285.951.203 bytes. Um único mês
usa apenas seu pacote. Para ler publicações, resolva os IDs nos Parquets de
ponteiros dos meses abertos e use o comando `original` da consulta pontual.
O relatório traz o comando para obter os pacotes da rodada, a busca executável
e as medidas de abertura, busca e leitura do original.
[Busca local com índices mensais](../../../docs/architecture/djen-lucene-tantivy.md).
