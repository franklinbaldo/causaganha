"""Etiquetas e citações extraídas do teor, sem modelo.

Porta da skill ``juris-tjro`` do repositório pge-iperon/judicial (índice local
que motivou a #1733). A extração é determinística (expressões regulares) e roda
dentro do DuckDB, inclusive a normalização das citações (macros SQL em
``MACROS``), sem função Python registrada no banco.

Duas famílias:

- **etiquetas**: assunto TPU como caminho hierárquico, verbetes da ementa no
  padrão da Recomendação CNJ 154/2024 (caixa alta até "I. CASO EM EXAME"),
  resultado lido nos verbetes e tese de julgamento;
- **citações**: dispositivos (lei, artigo, inciso/parágrafo), precedentes (CNJ,
  REsp, RE...), súmulas e temas, com **peso** por ocorrência: 3 na seção que o
  juiz marca como relevante na ementa ("Dispositivos/Jurisprudência relevante
  citada"), 1 na fundamentação, 0,25 em frase de modelo (o mesmo contexto em
  ``LIMIAR_MODELO`` ou mais documentos; só para lei/súmula/tema) e 0 para número
  de processo sem contexto de precedente ou em contexto de origem. A contagem
  bruta privilegia o banal (art. 55 da Lei 9.099); o peso e o log-odds do
  consumidor corrigem isso.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from pathlib import Path

    import duckdb


TPU_URL = "https://gateway.cloud.pje.jus.br/tpu/api/v1/publico/download/assuntos"

RE_CABECALHO = r"(?i)^ementa[:\s]+(.+?)\s+(?:I\s*[.\-–]\s*CASO EM EXAME|1\s*[.\-–]\s)"
RE_TESE = (
    r"(?i)teses? de julgamento\s*:?\s*(.+?)"
    r"(?:dispositivos? relevantes?|jurisprud[eê]ncia relevante|$)"
)

LEI = (
    r"\bart(?:igo)?s?\.?\s*\d{1,4}\s*[º°o]?(?:-[A-Z])?"
    r"(?:\s*,\s*(?:§\s*\d+[º°]?|par[áa]grafo [úu]nico|inc(?:iso)?\.?\s*[IVXLC]+|[IVXLC]+\b"
    r"|al[íi]nea\s*[\"“']?[a-z][\"”']?))*"
    r"\s*,?\s*d[aoe]s?\s+(?:Lei(?:\s+Complementar)?(?:\s+Estadual|\s+Federal)?\s*(?:n[º°o.]*\s*)?"
    r"[\d.]+(?:/\d{2,4})?|LC\s*(?:n[º°o.]*\s*)?[\d.]+(?:/\d{2,4})?|CPC|CTN|CLT|CF(?:/88)?"
    r"|Constitui[çc][ãa]o(?:\s+Federal|\s+da\s+Rep[úu]blica)?"
    r"|C[óo]digo\s+(?:de\s+Processo\s+Civil|Tribut[áa]rio\s+Nacional|Civil)"
    r"|Decreto\s*(?:n[º°o.]*\s*)?[\d.]+(?:/\d{2,4})?"
    r"|(?:EC|Emenda\s+Constitucional)\s*(?:n[º°o.]*\s*)?\d+(?:/\d{4})?)"
)
PREC = (
    r"\b(?:(?:Ag(?:Int|Rg)|EDcl)\s+(?:no|na|nos|nas)\s+)*(?:REsp|AREsp|RE|ARE|RMS|MS|ADI|ADPF|IRDR)"
    r"(?:\s+|\s*n\s*\.?\s*[º°]?\.?\s*)\d[\d.]{2,}(?:/[A-Z]{2})?"
    r"|\b\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}\b|\b\d{7}-\d{2}\.\d{4}\.\d{3}\.\d{4}\b"
)
SUMTEMA = (
    r"\b(?:s[úu]mula(?:\s+vinculante)?|tema(?:\s+repetitivo|\s+de\s+repercuss[ãa]o\s+geral)?)"
    r"\s*(?:n[º°o.]*\s*)?(\d+(?:\.\d{3})*)\b"
    r"(?:\s*(?:/|do\b|da\b)\s*(STJ|STF|TST|TJRO)\b)?"
)
NUCLEOS = {"lei": LEI, "precedente": PREC, "súmula": SUMTEMA}
SECAO = (
    r"(?i)(?:dispositivos? relevantes? citados?|jurisprud[eê]ncia relevante citada)"
    r".{0,1000}.{0,1000}.{0,500}"
)
_PISTA_PRECEDENTE = (
    r"(?i)apela[çc][ãa]o|agravo|recurso|embargos|mandado|incidente|tjro|"
    r"ac[óo]rd[ãa]o|precedente|julgad|turma|c[âa]mara|tribunal"
)
_PISTA_ORIGEM = r"(?i)origem|apenso|conexo|depend[êe]ncia|refer[eê]nte aos autos"
LIMIAR_MODELO = 50

# Normalização das citações em SQL puro (macros temporárias da conexão).
MACROS = r"""
CREATE OR REPLACE TEMP MACRO so_digitos(s) AS regexp_replace(s, '\D', '', 'g');
CREATE OR REPLACE TEMP MACRO milhar(d) AS
    reverse(array_to_string(list_transform(range(0, length(d), 3),
            lambda i: substr(reverse(d), i + 1, 3)), '.'));
CREATE OR REPLACE TEMP MACRO numero(n) AS milhar(CAST(TRY_CAST(so_digitos(n) AS HUGEINT) AS VARCHAR));
CREATE OR REPLACE TEMP MACRO ano4(a) AS CASE
    WHEN coalesce(a, '') = '' THEN ''
    WHEN length(a) = 4 THEN a
    WHEN CAST(a AS INTEGER) >= 30 THEN '19' || a ELSE '20' || a END;
CREATE OR REPLACE TEMP MACRO contexto(antes) AS
    trim(regexp_replace(regexp_replace(lower(replace(antes, '|', ' ')), '\d', '#', 'g'), '\s+', ' ', 'g'));

-- 'art. 6º, XIV, da Lei nº 7.713/88' -> 'LEI 7.713/1988|6|XIV' (lei|artigo|dispositivo)
CREATE OR REPLACE TEMP MACRO lei_partes(c) AS regexp_extract(trim(c),
    '(?i)^art(?:igo)?s?\.?\s*(\d{1,4})\s*[º°o]?(-[A-Z])?(.*?)\s*,?\s*d[aoe]s?\s+(.+)$',
    ['art', 'suf', 'disp', 'lei']);
CREATE OR REPLACE TEMP MACRO lei_disp(d) AS regexp_replace(regexp_replace(
    replace(replace(regexp_replace(
        array_to_string(list_filter(list_transform(string_split(d, ','), lambda x: trim(x)),
                                    lambda x: x <> ''), ', '),
        '(?i)inc(?:iso)?\.?\s*', '', 'g'), 'º', ''), '°', ''),
    '§\s*', '§ ', 'g'), '\s+$', '');
CREATE OR REPLACE TEMP MACRO lei_numerada(s) AS CASE WHEN s.num = '' THEN NULL ELSE
    (CASE WHEN regexp_matches(lower(s.tipo), '^(lei c|lc)') THEN 'LC'
          WHEN regexp_matches(lower(s.tipo), '^(ec|emenda)') THEN 'EC'
          WHEN starts_with(lower(s.tipo), 'decreto') THEN 'DECRETO' ELSE 'LEI' END)
    || ' ' || numero(s.num) || CASE WHEN s.ano = '' THEN '' ELSE '/' || ano4(s.ano) END END;
CREATE OR REPLACE TEMP MACRO lei_nome(l) AS CASE
    WHEN regexp_matches(l, '(?i)c[óo]digo\s+de\s+processo\s+civil|^cpc$') THEN 'CPC'
    WHEN regexp_matches(l, '(?i)c[óo]digo\s+tribut[áa]rio|^ctn$') THEN 'CTN'
    WHEN regexp_matches(l, '(?i)^clt$') THEN 'CLT'
    WHEN regexp_matches(l, '(?i)c[óo]digo\s+civil') THEN 'CC'
    WHEN regexp_matches(l, '(?i)constitui|^cf') THEN 'CF'
    ELSE lei_numerada(regexp_extract(l,
        '(?i)(lei\s+complementar|lc|lei|decreto|ec|emenda\s+constitucional)\D*?(\d[\d.]*)(?:/(\d{2,4}))?',
        ['tipo', 'num', 'ano'])) END;
CREATE OR REPLACE TEMP MACRO cit_lei(c) AS CASE WHEN lei_partes(c).art = '' THEN NULL ELSE
    lei_nome(trim(lei_partes(c).lei)) || '|' || CAST(CAST(lei_partes(c).art AS INTEGER) AS VARCHAR)
    || upper(lei_partes(c).suf) || '|' || lei_disp(lei_partes(c).disp) END;

-- precedente: CNJ em máscara (None se for o próprio processo); REsp/RE etc. sem pontos
CREATE OR REPLACE TEMP MACRO cnj_mascara(d) AS substr(d, 1, 7) || '-' || substr(d, 8, 2) || '.'
    || substr(d, 10, 4) || '.' || substr(d, 14, 1) || '.' || substr(d, 15, 2) || '.' || substr(d, 17, 4);
CREATE OR REPLACE TEMP MACRO prec_partes(c) AS regexp_extract(trim(c),
    '(?i)^(.*?)(\d[\d.]*)(/[A-Z]{2})?$', ['cl', 'num', 'uf']);
CREATE OR REPLACE TEMP MACRO cit_prec(c, proprio) AS CASE
    WHEN regexp_full_match(trim(c), '[\d.\-]+') AND length(so_digitos(c)) = 20 THEN
        CASE WHEN so_digitos(c) = coalesce(proprio, '') THEN NULL ELSE cnj_mascara(so_digitos(c)) END
    WHEN prec_partes(c).num = '' THEN NULL
    ELSE upper(trim(regexp_replace(regexp_replace(prec_partes(c).cl,
            '(?i)\bn\s*\.?\s*[º°]\.?|\bn\.', ' ', 'g'), '\s+', ' ', 'g')))
         || ' ' || so_digitos(prec_partes(c).num) || upper(prec_partes(c).uf) END;

-- súmula/tema: 'Tema 1.037 do STJ' -> 'TEMA 1.037/STJ'; sem tribunal, chave própria
CREATE OR REPLACE TEMP MACRO st_partes(c) AS regexp_extract(rtrim(trim(c), '.'),
    '(?i)^(?:s[úu]mula(?:\s+vinculante)?|tema(?:\s+repetitivo|\s+de\s+repercuss[ãa]o\s+geral)?)'
    || '\s*(?:n[º°o.]*\s*)?(\d+(?:\.\d{3})*)\b(?:\s*(?:/|do\b|da\b)\s*(STJ|STF|TST|TJRO)\b)?$',
    ['num', 'trib']);
CREATE OR REPLACE TEMP MACRO cit_sumtema(c) AS CASE WHEN st_partes(c).num = '' THEN NULL ELSE
    (CASE WHEN regexp_matches(lower(trim(c)), '^s[úu]mula\s+vinculante') THEN 'SÚMULA VINCULANTE'
          WHEN starts_with(lower(trim(c)), 's') THEN 'SÚMULA' ELSE 'TEMA' END)
    || ' ' || numero(st_partes(c).num)
    || CASE WHEN st_partes(c).trib = '' THEN '' ELSE '/' || upper(st_partes(c).trib) END END;
"""


def macros(con: duckdb.DuckDBPyConnection) -> None:
    """Registra as macros de normalização (temporárias: valem também em conexão read-only)."""
    con.execute(MACROS)


def montar_fts(con: duckdb.DuckDBPyConnection, *, coluna: str = "texto") -> None:
    """Index the selected body column in docs with the TJRO search analyzer."""
    if coluna not in {"texto", "body"}:
        msg = "Coluna de teor inesperada"
        raise ValueError(msg)
    con.execute("INSTALL fts; LOAD fts")
    con.execute(
        f"PRAGMA create_fts_index('docs', 'id', '{coluna}', stemmer='portuguese', "
        "stopwords='none', strip_accents=1, lower=1, overwrite=1)"
    )


def _sql(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def tpu_caminhos(arquivo: Path) -> dict[str, str]:
    """{codigo: 'RAIZ > ... > folha'} a partir da tabela de assuntos da TPU (JSON do PJe)."""
    itens = {i["cod_item"]: i for i in json.loads(arquivo.read_text(encoding="utf-8"))}
    caminhos = {}
    for cod in itens:
        nomes, atual, vistos = [], cod, set()
        while atual in itens and atual not in vistos:
            vistos.add(atual)
            nomes.append(itens[atual]["nome"].strip())
            atual = itens[atual].get("cod_item_pai")
        caminhos[str(cod)] = " > ".join(reversed(nomes))
    return caminhos


def montar_etiquetas(con: duckdb.DuckDBPyConnection, tpu: dict[str, str]) -> None:
    """Cria `tpu(cd, caminho)` e `etiquetas(id, assunto, verbetes, tese, resultado)` a partir de `docs`."""
    con.execute("CREATE TABLE tpu (cd VARCHAR PRIMARY KEY, caminho VARCHAR)")
    con.executemany("INSERT INTO tpu VALUES (?, ?)", list(tpu.items()))
    parcial = _sql(r"(?i)parcialmente provid")
    contra = _sql(r"(?i)(n[ãa]o provid|desprovid|improvid|negad[oa] provimento|rejeitad)")
    favor = _sql(r"(?i)(provid|acolhid)")
    con.execute(f"""CREATE TABLE etiquetas AS
        WITH b AS (SELECT id, assunto_cd, texto,
                          CASE WHEN contains(lower(left(texto, 6000)), 'ementa')
                               THEN regexp_extract(substr(texto, strpos(lower(left(texto, 6000)), 'ementa'), 1500),
                                                   {_sql(RE_CABECALHO)}, 1) END AS cab
                   FROM docs)
        SELECT b.id, tpu.caminho AS assunto,
          list_filter(list_transform(string_split(cab, '. '), lambda x: trim(x)),
                      lambda x: length(x) BETWEEN 3 AND 140 AND upper(x) = x) AS verbetes,
          CASE WHEN texto ILIKE '%de julgamento%'
               THEN nullif(trim(regexp_extract(substr(texto, coalesce(nullif(strpos(lower(texto), 'tese de julgamento'), 0),
                   nullif(strpos(lower(texto), 'teses de julgamento'), 0), 1), 1000), {_sql(RE_TESE)}, 1)), '') END AS tese,
          CASE WHEN regexp_matches(cab, {parcial}) THEN 'parcial'
               WHEN regexp_matches(cab, {contra}) THEN 'desfavorável ao recorrente'
               WHEN regexp_matches(cab, {favor}) THEN 'favorável ao recorrente'
          END AS resultado
        FROM b LEFT JOIN tpu ON tpu.cd = b.assunto_cd""")


def _extrair(fonte: str, coluna: str) -> str:
    """Ocorrências (id, nr_processo, tipo, alvo, artigo, dispositivo, ctx, valida) em SQL."""
    norma = {
        "lei": "cit_lei(cit)",
        "precedente": "cit_prec(cit, nr_processo)",
        "súmula": "cit_sumtema(cit)",
    }
    partes = []
    for tipo, nucleo in NUCLEOS.items():
        # Prefixo preguiçoso: o guloso engoliria a citação anterior do mesmo trecho.
        padrao = _sql(r"(?i).{0,120}?(?:" + nucleo + ")")
        fim = _sql(r"(?i)(?:" + nucleo + ")$")
        partes.append(f"""SELECT id, nr_processo, '{tipo}' AS t, cit,
                left(m, length(m) - length(cit)) antes, {norma[tipo]} n
            FROM (SELECT id, nr_processo, m, regexp_extract(m, {fim}) cit
                  FROM (SELECT id, nr_processo, unnest(regexp_extract_all({coluna}, {padrao})) m
                        FROM {fonte}))""")
    return f"""SELECT id, nr_processo,
            CASE WHEN t = 'súmula' AND starts_with(n, 'TEMA') THEN 'tema' ELSE t END AS tipo,
            split_part(n, '|', 1) alvo,
            CASE WHEN t = 'lei' THEN split_part(n, '|', 2) ELSE '' END artigo,
            CASE WHEN t = 'lei' THEN split_part(n, '|', 3) ELSE '' END dispositivo,
            contexto(right(antes, 80)) ctx,
            CASE WHEN t = 'precedente' AND regexp_matches(n, '^[0-9]{{7}}-')
                 THEN NOT regexp_matches(right(antes, 60), {_sql(_PISTA_ORIGEM)})
                      AND regexp_matches(right(antes, 120), {_sql(_PISTA_PRECEDENTE)})
                 ELSE TRUE END AS valida
        FROM ({" UNION ALL ".join(partes)}) WHERE n IS NOT NULL"""


def montar_citacoes(con: duckdb.DuckDBPyConnection) -> int:
    """Cria `cit(id, nr_processo, tipo, alvo, artigo, dispositivo, peso)` a partir de `docs`."""
    macros(con)
    con.execute(f"CREATE TEMP TABLE oc AS {_extrair('docs', 'texto')}")
    # A identidade completa também vale para o peso da seção curada.
    fonte_sec = (
        f"(SELECT id, nr_processo, regexp_extract(texto, {_sql(SECAO)}) sec "
        "FROM docs WHERE texto ILIKE '%relevante% citad%')"
    )
    con.execute(
        f"CREATE TEMP TABLE cur AS SELECT DISTINCT id, alvo, artigo FROM ({_extrair(fonte_sec, 'sec')})"
    )
    con.execute(f"""CREATE TEMP TABLE modelo AS SELECT ctx FROM oc WHERE length(ctx) >= 40
        GROUP BY ctx HAVING count(DISTINCT id) >= {LIMIAR_MODELO}""")
    con.execute("""CREATE TABLE cit AS
        SELECT o.id, any_value(o.nr_processo) nr_processo, o.tipo, o.alvo, o.artigo,
               coalesce(mode(nullif(o.dispositivo, '')), '') dispositivo,
               (CASE WHEN bool_or(c.id IS NOT NULL) THEN 3
                    WHEN bool_or(o.valida AND (m.ctx IS NULL OR o.tipo = 'precedente')) THEN 1
                    WHEN bool_or(o.valida) THEN 0.25 ELSE 0 END)::DOUBLE AS peso
        FROM oc o LEFT JOIN modelo m ON m.ctx = o.ctx
             LEFT JOIN cur c ON c.id = o.id AND c.alvo = o.alvo AND c.artigo = o.artigo
        GROUP BY o.id, o.tipo, o.alvo, o.artigo""")
    completar_anos(con)
    con.execute("CREATE INDEX cit_alvo ON cit (alvo)")
    con.execute("CREATE TABLE cit_identidade_v2 AS SELECT TRUE AS ativa")
    return con.execute("SELECT count(*) FROM cit").fetchone()[0]


def completar_anos(con: duckdb.DuckDBPyConnection) -> None:
    """'LEI 9.250' sem ano vira a forma com ano mais citada ('LEI 9.250/1995')."""
    con.execute(r"""UPDATE cit SET alvo = a.completo FROM (
            SELECT regexp_replace(alvo, '/\d{4}$', '') base, mode(alvo) completo FROM cit
            WHERE tipo = 'lei' AND regexp_matches(alvo, '/\d{4}$') GROUP BY 1) a
        WHERE cit.tipo = 'lei' AND cit.alvo = a.base""")
