"""Monta o índice de teor do TJRO (JURIS + DJEN) num único arquivo DuckDB.

O índice reúne, por documento, o texto, os metadados, o índice de texto
completo (FTS/BM25, stemmer português, sem caixa e acento), as etiquetas e o
grafo de citações (``extracao``). É o mesmo contrato do índice local da skill
``juris-tjro`` (pge-iperon/judicial): o consumidor baixa o arquivo pronto em vez
de reconstruí-lo, o que leva horas numa máquina comum.

Decisões medidas (#1733, 04/12/2026):
- o DJEN entra inteiro: filtrar o "teor decisório" cortava 74% dos documentos
  para ganhar 35% de tempo e perdia ~38% das citações relevantes; a coluna
  ``decisorio`` fica para o consumidor filtrar;
- o texto do DJEN já vem deduplicado (``texto_id``); o ``DISTINCT ON`` só junta
  as comunicações do mesmo processo que apontam para o mesmo texto.
"""

from __future__ import annotations

import gzip
import shutil
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import httpx
import structlog

from causaganha.indice_teor.extracao import TPU_URL, montar_citacoes, montar_etiquetas, tpu_caminhos


log = structlog.get_logger()

IA = "https://archive.org"
TPU_EMPACOTADA = "tpu-assuntos.json.gz"
_UA = {"User-Agent": "causaganha indice-teor"}


def arquivos_do_item(item: str) -> dict[str, int]:
    """{nome: tamanho} dos Parquets publicados no item do Internet Archive."""
    resp = httpx.get(f"{IA}/metadata/{item}", headers=_UA, timeout=60, follow_redirects=True)
    resp.raise_for_status()
    return {
        f["name"]: int(f.get("size") or 0)
        for f in resp.json().get("files", [])
        if f["name"].endswith(".parquet")
    }


def _baixar(url: str, destino: Path, tamanho: int) -> Path:
    if destino.exists() and (not tamanho or destino.stat().st_size == tamanho):
        return destino
    destino.parent.mkdir(parents=True, exist_ok=True)
    parcial = destino.with_suffix(destino.suffix + ".parcial")
    with (
        httpx.stream("GET", url, headers=_UA, timeout=600, follow_redirects=True) as r,
        parcial.open("wb") as f,
    ):
        r.raise_for_status()
        for bloco in r.iter_bytes(1 << 20):
            f.write(bloco)
    parcial.replace(destino)
    log.info("indice_teor_baixado", arquivo=destino.name, bytes=destino.stat().st_size)
    return destino


def baixar_fontes(
    pasta: Path, anos_juris: list[int], anos_djen: list[int], paralelo: int = 4
) -> tuple[list[Path], list[tuple[int, Path, Path]]]:
    """Baixa os Parquets do JURIS (tjro-juris-{ano}) e do DJEN (djen-tjro-{ano})."""
    baixar_tpu(pasta / "tpu-assuntos.json")
    tarefas = []
    for ano in anos_juris:
        item = f"tjro-juris-{ano}"
        for nome, tam in arquivos_do_item(item).items():
            url = f"{IA}/download/{item}/{urllib.parse.quote(nome)}"
            tarefas.append((url, pasta / item / nome, tam))
    for ano in anos_djen:
        item = f"djen-tjro-{ano}"
        arqs = arquivos_do_item(item)
        for nome in ("comunicacoes.parquet", "textos.parquet"):
            if nome in arqs:
                url = f"{IA}/download/{item}/{nome}"
                tarefas.append((url, pasta / item / nome, arqs[nome]))
    with ThreadPoolExecutor(paralelo) as ex:
        list(ex.map(lambda t: _baixar(*t), tarefas))
    juris = sorted(p for ano in anos_juris for p in (pasta / f"tjro-juris-{ano}").glob("*.parquet"))
    djen = [
        (
            ano,
            pasta / f"djen-tjro-{ano}" / "comunicacoes.parquet",
            pasta / f"djen-tjro-{ano}" / "textos.parquet",
        )
        for ano in anos_djen
        if (pasta / f"djen-tjro-{ano}" / "textos.parquet").exists()
    ]
    return juris, djen


def baixar_tpu(destino: Path) -> None:
    """Baixa a TPU antes dos Parquets, para falhar cedo; sem acesso, usa a cópia empacotada.

    O gateway do PJe responde 403 aos runners do GitHub (bloqueio por IP, e o
    relay do projeto só encaminha stj/tjro/tse). A cópia ``tpu-assuntos.json.gz``
    guarda só código, pai e nome: o suficiente para o caminho hierárquico.
    """
    if destino.exists():
        return
    try:
        _baixar(TPU_URL, destino, 0)
    except httpx.HTTPError as erro:
        log.warning("indice_teor_tpu_empacotada", erro=str(erro))
        destino.write_bytes(gzip.decompress((Path(__file__).parent / TPU_EMPACOTADA).read_bytes()))


def construir(pasta: Path, saida: Path, anos_juris: list[int], anos_djen: list[int]) -> dict:
    """Baixa as fontes para `pasta` e monta o índice em `saida`; devolve o manifesto."""
    juris, djen = baixar_fontes(pasta, anos_juris, anos_djen)
    temp = saida.with_suffix(".construindo")
    temp.unlink(missing_ok=True)
    con = duckdb.connect(temp.as_posix())
    con.execute(f"SET temp_directory = '{(pasta / 'duckdb_tmp').as_posix()}'")
    con.execute("""CREATE TABLE docs (id VARCHAR PRIMARY KEY, fonte VARCHAR, nr_processo VARCHAR,
        tipo VARCHAR, classe VARCHAR, orgao VARCHAR, relator VARCHAR, data DATE,
        url VARCHAR, texto VARCHAR, assunto_cd VARCHAR, decisorio BOOLEAN)""")
    if juris:
        lista = [p.as_posix() for p in juris]
        con.execute(f"""INSERT INTO docs SELECT DISTINCT ON (id_documento)
            'J' || id_documento, 'JURIS', nr_processo, tipo, classe_judicial, orgao, relator,
            data_julgamento, url_portal, texto_limpo, cd_assunto_trf, TRUE
            FROM read_parquet({lista!r}, union_by_name=true) WHERE texto_limpo IS NOT NULL""")
    for ano, com, txt in djen:
        log.info("indice_teor_djen", ano=ano)
        con.execute(f"""INSERT INTO docs SELECT DISTINCT ON (c.texto_id, c.numero_processo)
            'D' || c.id, 'DJEN', c.numero_processo, c.tipo_documento, c.nome_classe,
            c.nome_orgao, NULL, c.data_disponibilizacao, c.link,
            trim(regexp_replace(t.texto, '<[^>]+>|\\s+', ' ', 'g')), NULL,
            c.tipo_documento IN ('Sentença', 'Acórdão') OR t.texto ILIKE '%ementa%'
               OR t.texto ILIKE '%julgo %' OR t.texto ILIKE '%ante o exposto%'
            FROM read_parquet('{com.as_posix()}') c
            JOIN read_parquet('{txt.as_posix()}') t ON t.id = c.texto_id
            ON CONFLICT DO NOTHING""")
    log.info("indice_teor_etiquetas")
    montar_etiquetas(con, tpu_caminhos(pasta / "tpu-assuntos.json"))
    log.info("indice_teor_citacoes")
    n_cit = montar_citacoes(con)
    log.info("indice_teor_fts")
    con.execute("INSTALL fts; LOAD fts;")
    con.execute(
        "PRAGMA create_fts_index('docs', 'id', 'texto', stemmer='portuguese', "
        "stopwords='none', strip_accents=1, lower=1, overwrite=1)"
    )
    con.execute("CREATE INDEX docs_processo ON docs (nr_processo)")
    resumo = con.execute("""SELECT fonte, count(*), min(data)::VARCHAR, max(data)::VARCHAR
        FROM docs GROUP BY fonte ORDER BY fonte""").fetchall()
    con.execute("CHECKPOINT")
    con.close()
    temp.replace(saida)
    shutil.rmtree(pasta / "duckdb_tmp", ignore_errors=True)
    return {
        "duckdb": duckdb.__version__,
        "anos_juris": anos_juris,
        "anos_djen": anos_djen,
        "fontes": [{"fonte": f, "docs": n, "de": a, "ate": b} for f, n, a, b in resumo],
        "citacoes": n_cit,
        "bytes": saida.stat().st_size,
    }
