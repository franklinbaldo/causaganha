"""Etiquetas e citações extraídas do teor, sem modelo.

Porta da skill ``juris-tjro`` do repositório pge-iperon/judicial (índice local
que motivou a #1733). A extração é determinística (expressões regulares) e roda
dentro do DuckDB; só a normalização das citações é Python (funções escalares).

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
import re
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
_PY = {t: re.compile(p, re.IGNORECASE) for t, p in NUCLEOS.items()}
SECAO = (
    r"(?i)(?:dispositivos? relevantes? citados?|jurisprud[eê]ncia relevante citada)"
    r".{0,1000}.{0,1000}.{0,500}"
)
_PISTA_PRECEDENTE = re.compile(
    r"(?i)apela[çc][ãa]o|agravo|recurso|embargos|mandado|incidente|tjro|"
    r"ac[óo]rd[ãa]o|precedente|julgad|turma|c[âa]mara|tribunal"
)
_PISTA_ORIGEM = re.compile(r"(?i)origem|apenso|conexo|depend[êe]ncia|refer[eê]nte aos autos")
LIMIAR_MODELO = 50

_CODIGOS = [
    (r"(?i)c[óo]digo\s+de\s+processo\s+civil|^cpc$", "CPC"),
    (r"(?i)c[óo]digo\s+tribut[áa]rio|^ctn$", "CTN"),
    (r"(?i)^clt$", "CLT"),
    (r"(?i)c[óo]digo\s+civil", "CC"),
    (r"(?i)constitui|^cf", "CF"),
]


def _ano(a: str | None) -> str:
    if not a:
        return ""
    return a if len(a) == 4 else ("19" if int(a) >= 30 else "20") + a


def _num(n: str) -> str:
    n = re.sub(r"\D", "", n)
    return f"{int(n):,}".replace(",", ".") if n else n


def norm_lei(raw: str | None) -> str | None:
    """'art. 6º, XIV, da Lei nº 7.713/88' -> 'LEI 7.713/1988|6|XIV' (lei|artigo|dispositivo)."""
    if not raw:
        return None
    m = re.match(
        r"(?i)\s*art(?:igo)?s?\.?\s*(\d{1,4})\s*[º°o]?(-[A-Z])?(.*?)\s*,?\s*d[aoe]s?\s+(.+)$",
        raw.strip(),
    )
    if not m:
        return None
    art, suf, disp, lei = m.group(1), (m.group(2) or "").upper(), m.group(3), m.group(4).strip()
    disp = ", ".join(p.strip() for p in disp.split(",") if p.strip())
    disp = re.sub(r"(?i)inc(?:iso)?\.?\s*", "", disp).replace("º", "").replace("°", "")
    disp = re.sub(r"§\s*", "§ ", disp)
    for pad, nome in _CODIGOS:
        if re.search(pad, lei):
            return f"{nome}|{int(art)}{suf}|{disp}"
    m2 = re.search(
        r"(?i)(lei\s+complementar|lc|lei|decreto|ec|emenda\s+constitucional)"
        r"\D*?(\d[\d.]*)(?:/(\d{2,4}))?",
        lei,
    )
    if not m2:
        return None
    tipo = m2.group(1).lower()
    if tipo.startswith(("lei c", "lc")):
        tipo = "LC"
    elif tipo.startswith(("ec", "emenda")):
        tipo = "EC"
    elif tipo.startswith("decreto"):
        tipo = "DECRETO"
    else:
        tipo = "LEI"
    ano = _ano(m2.group(3))
    return f"{tipo} {_num(m2.group(2))}{'/' + ano if ano else ''}|{int(art)}{suf}|{disp}"


def norm_prec(raw: str | None, proprio: str | None = "") -> str | None:
    """CNJ em máscara; REsp/RE etc. em caixa alta e sem pontos; None se for o próprio processo."""
    if not raw:
        return None
    d = re.sub(r"\D", "", raw)
    if re.fullmatch(r"[\d.\-]+", raw.strip()) and len(d) == 20:
        if d == (proprio or ""):
            return None
        return f"{d[0:7]}-{d[7:9]}.{d[9:13]}.{d[13]}.{d[14:16]}.{d[16:20]}"
    m = re.match(r"(?i)(.*?)(\d[\d.]*)(/[A-Z]{2})?$", raw.strip())
    if not m:
        return None
    classe = re.sub(r"(?i)\bn\s*\.?\s*[º°]\.?|\bn\.", " ", m.group(1))
    classe = re.sub(r"\s+", " ", classe).strip().upper()
    numero = re.sub(r"\D", "", m.group(2))
    return f"{classe} {numero}{(m.group(3) or '').upper()}"


def norm_sumtema(raw: str | None) -> str | None:
    """'Tema 1.037 do STJ' -> 'TEMA 1.037/STJ'; sem tribunal, mantém chave própria.

    O mesmo número de tema existe no STF e no STJ com assuntos diferentes: o
    tribunal faz parte da identidade e não pode ser descartado.
    """
    if not raw:
        return None
    m = _PY["súmula"].fullmatch(raw.strip().rstrip("."))
    if not m:
        return None
    texto = m.group(0).lower()
    if re.match(r"s[úu]mula\s+vinculante", texto):
        tipo = "SÚMULA VINCULANTE"
    elif texto.startswith("s"):
        tipo = "SÚMULA"
    else:
        tipo = "TEMA"
    chave = f"{tipo} {_num(m.group(1))}"
    return f"{chave}/{m.group(2).upper()}" if m.group(2) else chave


def _contexto(antes: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d", "#", antes.lower().replace("|", " "))).strip()


def ocorrencias_sumtema(texto: str | None) -> list[str]:
    """Todas as menções a súmula/tema, inclusive duas no mesmo parágrafo, com contexto local."""
    texto = texto or ""
    return [
        f"{norm_sumtema(m.group(0))}|||{_contexto(texto[max(0, m.start() - 80) : m.start()])}|1"
        for m in _PY["súmula"].finditer(texto)
    ]


def ocorrencia(tipo: str, trecho: str | None, proprio: str | None) -> str | None:
    """'alvo|artigo|dispositivo|contexto|válida' de um trecho (≤120 car. de contexto + citação).

    O contexto vem mascarado (dígitos viram #) para reconhecer frase de modelo repetida.
    """
    achados = list(_PY[tipo].finditer(trecho or ""))
    if not achados:
        return None
    cit = achados[-1]
    antes = (trecho or "")[: cit.start()]
    ctx = _contexto(antes[-80:])
    valida = "1"
    if tipo == "lei":
        n = norm_lei(cit.group(0))
    elif tipo == "precedente":
        n = norm_prec(cit.group(0), proprio)
        if n and re.match(r"\d{7}-", n):
            perto = antes[-120:]
            if _PISTA_ORIGEM.search(perto[-60:]) or not _PISTA_PRECEDENTE.search(perto):
                valida = "0"
        n = n and f"{n}||"
    else:
        n = norm_sumtema(cit.group(0))
        n = n and f"{n}||"
    return n and f"{n}|{ctx}|{valida}"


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


def montar_citacoes(con: duckdb.DuckDBPyConnection) -> int:
    """Cria `cit(id, nr_processo, tipo, alvo, artigo, dispositivo, peso)` a partir de `docs`."""
    from duckdb import list_type as duckdb_list_type  # noqa: PLC0415

    try:
        from duckdb.sqltypes import VARCHAR  # noqa: PLC0415
    except ImportError:  # DuckDB < 1.4
        from duckdb.typing import VARCHAR  # noqa: PLC0415

    con.create_function(
        "ocorrencia", ocorrencia, [VARCHAR, VARCHAR, VARCHAR], VARCHAR, null_handling="special"
    )
    con.create_function(
        "ocorrencias_sumtema", ocorrencias_sumtema, [VARCHAR], duckdb_list_type(VARCHAR)
    )

    def extrair(fonte: str, coluna: str) -> str:
        partes = []
        for tipo, nucleo in NUCLEOS.items():
            if tipo == "súmula":
                filtro = f" WHERE regexp_matches({coluna}, {_sql('(?i)' + nucleo)})"
                partes.append(
                    f"SELECT id, nr_processo, '{tipo}' AS t, unnest(ocorrencias_sumtema({coluna})) r "
                    f"FROM {fonte}{filtro}"
                )
                continue
            padrao = _sql(r"(?i).{0,120}(?:" + nucleo + ")")
            partes.append(f"""SELECT id, nr_processo, '{tipo}' AS t, ocorrencia('{tipo}', m, nr_processo) r
                FROM (SELECT id, nr_processo, unnest(regexp_extract_all({coluna}, {padrao})) m
                      FROM {fonte})""")
        return " UNION ALL ".join(partes)

    con.execute(f"""CREATE TEMP TABLE oc AS SELECT id, nr_processo,
            CASE WHEN t = 'súmula' AND split_part(r, '|', 1) LIKE 'TEMA%' THEN 'tema' ELSE t END AS tipo,
            split_part(r, '|', 1) alvo, split_part(r, '|', 2) artigo, split_part(r, '|', 3) dispositivo,
            split_part(r, '|', 4) ctx, split_part(r, '|', 5) = '1' AS valida
        FROM ({extrair("docs", "texto")}) WHERE r IS NOT NULL""")
    # A identidade completa também vale para o peso da seção curada.
    fonte_sec = (
        f"(SELECT id, nr_processo, regexp_extract(texto, {_sql(SECAO)}) sec "
        "FROM docs WHERE texto ILIKE '%relevante% citad%')"
    )
    con.execute(f"""CREATE TEMP TABLE cur AS SELECT DISTINCT id, split_part(r, '|', 1) alvo,
            split_part(r, '|', 2) artigo FROM ({extrair(fonte_sec, "sec")}) WHERE r IS NOT NULL""")
    con.execute(f"""CREATE TEMP TABLE modelo AS SELECT ctx FROM oc WHERE length(ctx) >= 40
        GROUP BY ctx HAVING count(DISTINCT id) >= {LIMIAR_MODELO}""")
    con.execute("""CREATE TABLE cit AS
        SELECT o.id, any_value(o.nr_processo) nr_processo, o.tipo, o.alvo, o.artigo,
               coalesce(mode(nullif(o.dispositivo, '')), '') dispositivo,
               CASE WHEN bool_or(c.id IS NOT NULL) THEN 3.0
                    WHEN bool_or(o.valida AND (m.ctx IS NULL OR o.tipo = 'precedente')) THEN 1.0
                    WHEN bool_or(o.valida) THEN 0.25 ELSE 0.0 END AS peso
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
