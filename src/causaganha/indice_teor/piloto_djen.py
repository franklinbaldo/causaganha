"""Build and query the November 2026 DJEN/TJRO pilot."""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, build_opener, urlopen
from zipfile import ZipFile

import duckdb

from causaganha.consolidate.process_pointer_pb import decode_index, publication_source
from causaganha.indice_teor.extracao import LEI, macros, montar_fts

if TYPE_CHECKING:
    from collections.abc import Iterator

BASE = "https://archive.org/download"
ITEM = "djen-tjro-2026"
PERIOD = "2026-11"
TAGS = re.compile(r"<[^>]+>")
RANK = """SELECT id, fts_main_docs.match_bm25(id, ?, conjunctive := true) score
    FROM docs WHERE score IS NOT NULL ORDER BY score DESC, id LIMIT 20"""


@dataclass
class Transfer:
    """Application HTTP requests, including redirects, and response body bytes."""

    requests: int = 0
    bytes: int = 0

    def fetch(self, url: str) -> bytes:
        """Record one GET and any redirects."""
        handler = HTTPRedirectHandler()
        redirect = handler.redirect_request

        def counted(*args: object) -> object:
            self.requests += 1
            return redirect(*args)

        handler.redirect_request = counted
        self.requests += 1
        with build_opener(handler).open(url, timeout=90) as response:
            data = response.read()
        self.bytes += len(data)
        return data


def fetch_month(directory: Path, transfer: Transfer, period: str = PERIOD) -> None:
    """Download and verify the published daily ZIPs against Archive metadata."""
    directory.mkdir(parents=True, exist_ok=True)
    inventory = json.loads(transfer.fetch(f"https://archive.org/metadata/{ITEM}"))

    def download(file: dict[str, str]) -> Transfer:
        path = directory / file["name"]
        measured = Transfer()
        payload = (
            path.read_bytes() if path.exists() else measured.fetch(f"{BASE}/{ITEM}/{path.name}")
        )
        if hashlib.sha1(payload, usedforsecurity=False).hexdigest() != file["sha1"]:
            msg = f"Archive digest mismatch: {path.name}"
            raise ValueError(msg)
        if not path.exists():
            write_cache(path, payload)
        return measured

    files = [
        file
        for file in inventory["files"]
        if re.fullmatch(rf"djen-{re.escape(period)}-\d{{2}}-TJRO\.zip", file["name"])
    ]
    if not files:
        msg = f"Archive returned no TJRO ZIPs for {period}"
        raise ValueError(msg)
    with ThreadPoolExecutor(max_workers=6) as executor:
        for measured in executor.map(download, files):
            transfer.requests += measured.requests
            transfer.bytes += measured.bytes


def clean(text: str) -> str:
    """Use the same HTML stripping policy for indexing and evidence."""
    return " ".join(html.unescape(TAGS.sub(" ", text)).split())


def records(payload: bytes) -> list[dict[str, object]]:
    """Decode the DJEN daily member envelope."""
    value = json.loads(payload)
    if isinstance(value, list):
        return value
    return [value] if "numero_processo" in value else value["items"]


def original_url(date: str, source: str, member: str) -> str:
    """Resolve the caderno independently of the court encoded in the CNJ."""
    year = date[:4]
    return f"{BASE}/djen-{source}-{year}/djen-{date}-{source.upper()}.zip/{quote(member, safe='/')}"


def source_rows(directory: Path, period: str = PERIOD) -> Iterator[dict[str, object]]:
    """Yield one row per preserved communication, including its original locator."""
    for path in sorted(directory.glob(f"djen-{period}-*-TJRO.zip")):
        date = path.name[5:15]
        with ZipFile(path) as archive:
            for member in archive.namelist():
                if not member.endswith(".json"):
                    continue
                url = original_url(date, "tjro", member)
                for row in records(archive.read(member)):
                    cnj = str(row["numero_processo"])
                    raw = str(row.get("texto") or "")
                    body = clean(raw)
                    yield {
                        "id": hashlib.sha256((cnj + "\0" + raw).encode()).hexdigest(),
                        "cnj": cnj,
                        "date": date,
                        "court": row.get("nomeOrgao"),
                        "kind": row.get("tipoDocumento"),
                        "class": row.get("nomeClasse"),
                        "communication": str(row["id"]),
                        "hash": row["hash"],
                        "url": url,
                        "body": body,
                    }


def seed(directory: Path, period: str = PERIOD) -> None:
    """Stage once so subsequent analyses can reuse the month."""
    staging = directory / "source.jsonl"
    with staging.open("w", encoding="utf-8") as stream:
        for row in source_rows(directory, period):
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    with duckdb.connect(str(directory / "local.duckdb")) as con:
        con.execute(
            "CREATE OR REPLACE TABLE source AS SELECT * FROM read_json_auto(?, columns = {id:'VARCHAR',cnj:'VARCHAR',date:'DATE',court:'VARCHAR',kind:'VARCHAR',class:'VARCHAR',communication:'VARCHAR',hash:'VARCHAR',url:'VARCHAR',body:'VARCHAR'})",
            [str(staging)],
        )
        con.execute("""CREATE OR REPLACE TABLE bodies AS
            SELECT row_number() OVER (ORDER BY first_day, digest)::UINTEGER id,
                digest, body, first_day
            FROM (SELECT id digest, any_value(body) body, min(date) first_day
                  FROM source WHERE body <> '' GROUP BY id)""")
        con.execute("""CREATE OR REPLACE TABLE pointers AS
            SELECT DISTINCT b.id, s.* EXCLUDE (id, body)
            FROM source s LEFT JOIN bodies b ON s.id=b.digest""")
        counts = dict(
            con.execute("SELECT date::VARCHAR, count(*) FROM source GROUP BY 1").fetchall()
        )
        archives = sorted(directory.glob(f"djen-{period}-*-TJRO.zip"))
        manifest = {
            "version": 1,
            "source": ITEM,
            "period": period,
            "days": [
                {
                    "date": path.name[5:15],
                    "zip": path.name,
                    "bytes": path.stat().st_size,
                    "rows": counts.get(path.name[5:15], 0),
                }
                for path in archives
            ],
            "documents": con.execute("SELECT count(*) FROM bodies").fetchone()[0],
        }
        (directory / "coverage.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        con.execute("DROP TABLE source")
    staging.unlink()


def export(con: duckdb.DuckDBPyConnection, query: str, path: Path) -> None:
    """Write a compressed, interoperable artifact."""
    con.execute(f"COPY ({query}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(path)])


def baseline(directory: Path, query: str) -> dict[str, object]:
    """Materialize the FTS schema, remove the text, compact and verify ranking."""
    scratch = directory / "fts-build.duckdb"
    final = directory / "fts.duckdb"
    for path in (scratch, final):
        path.unlink(missing_ok=True)
    with duckdb.connect(str(scratch)) as con:
        con.execute(f"ATTACH {sql_path(directory / 'local.duckdb')} AS local_db (READ_ONLY)")
        con.execute("CREATE TABLE docs AS SELECT id, body FROM local_db.bodies")
        montar_fts(con, coluna="body")
        before = con.execute(RANK, [query]).fetchall()
        con.execute("CHECKPOINT")
        full_bytes = scratch.stat().st_size
        con.execute("ALTER TABLE docs DROP COLUMN body")
        con.execute(f"ATTACH {sql_path(final)} AS slim")
        con.execute('COPY FROM DATABASE "fts-build" TO slim')
    with duckdb.connect(str(final), read_only=True) as con:
        con.execute("LOAD fts")
        after = con.execute(RANK, [query]).fetchall()
        if before != after or not after:
            msg = "FTS ranking changed after removing the body"
            raise RuntimeError(msg)
    scratch.unlink()
    return {
        "fts_full_bytes": full_bytes,
        "fts_slim_bytes": final.stat().st_size,
        "fts_top20": after,
    }


def sql_path(path: Path) -> str:
    """Quote a filesystem path for an ATTACH statement."""
    return "'" + path.as_posix().replace("'", "''") + "'"


def segments(directory: Path) -> None:
    """Build exact positional postings once; daily and monthly share IDs."""
    with duckdb.connect(str(directory / "local.duckdb")) as con:
        macros(con)
        con.execute("""CREATE OR REPLACE TABLE terms AS
            SELECT id, first_day, unnest(words) term, generate_subscripts(words, 1) pos
            FROM (SELECT id, first_day, regexp_extract_all(
                strip_accents(lower(body)), '[a-z0-9]+') words FROM bodies)""")
        con.execute("""CREATE OR REPLACE TABLE lengths AS
            SELECT id, first_day, count(*) AS dl FROM terms GROUP BY ALL""")
        con.execute("""CREATE OR REPLACE TABLE postings AS
            SELECT term, first_day, id, count(*) tf, list(pos ORDER BY pos) positions
            FROM terms GROUP BY ALL""")
        con.execute("DROP TABLE terms")
        con.execute(
            """CREATE OR REPLACE TABLE citations AS
            WITH matches AS (
                SELECT id, unnest(regexp_extract_all(body, ?)) AS raw FROM bodies
            ), parsed AS (
                SELECT id, split_part(cit_lei(raw), '|', 1) AS law,
                    split_part(cit_lei(raw), '|', 2) AS article,
                    split_part(cit_lei(raw), '|', 3) AS provision FROM matches
            )
            SELECT DISTINCT id, law, article, provision FROM parsed WHERE law IS NOT NULL""",
            ["(?i)" + LEI],
        )
        export(
            con,
            "SELECT * FROM pointers ORDER BY id,date,communication",
            directory / "pointers.parquet",
        )
        export(con, "SELECT * FROM lengths ORDER BY id", directory / "lengths.parquet")
        export(
            con,
            "SELECT * FROM citations ORDER BY law,article,provision,id",
            directory / "citations.parquet",
        )
        export(con, "SELECT * FROM postings ORDER BY term,id", directory / "month.parquet")
        daily = directory / "daily"
        daily.mkdir(exist_ok=True)
        for (day,) in con.execute("SELECT DISTINCT first_day FROM postings ORDER BY 1").fetchall():
            export(
                con,
                f"SELECT * FROM postings WHERE first_day = DATE '{day}' ORDER BY term,id",
                daily / f"{day}.parquet",
            )
        con.execute("DROP TABLE postings")
        con.execute("CHECKPOINT")


def package(directory: Path) -> list[Path]:
    """Export addressable term shards and a checksum manifest for public readers."""
    with duckdb.connect() as con, TemporaryDirectory(dir=directory) as staging:
        con.execute(
            """CREATE TABLE postings AS SELECT *,
               ('0x' || left(md5(term),2))::INTEGER % 64 bucket FROM read_parquet(?)""",
            [str(directory / "month.parquet")],
        )
        buckets = [
            bucket for (bucket,) in con.execute("SELECT DISTINCT bucket FROM postings").fetchall()
        ]
        con.execute(
            """COPY (SELECT * FROM postings ORDER BY bucket, term, id) TO ?
            (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY(bucket), PER_THREAD_OUTPUT false)""",
            [staging],
        )
        for bucket in buckets:
            (file,) = (Path(staging) / f"bucket={bucket}").glob("*.parquet")
            file.replace(directory / f"term-{bucket}.parquet")
    paths = [
        directory / name for name in ("lengths.parquet", "pointers.parquet", "citations.parquet")
    ]
    paths.extend(directory / f"term-{bucket}.parquet" for bucket in sorted(buckets))
    path = directory / "coverage.json"
    manifest = json.loads(path.read_bytes())
    manifest["artifacts"] = {
        file.name: {
            "bytes": file.stat().st_size,
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
        }
        for file in paths
    }
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return [*paths, path]


def cache_manifest(root: str, directory: Path, transfer: Transfer) -> dict[str, object]:
    """Cache the immutable generation manifest."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "coverage.json"
    if not path.exists():
        data = transfer.fetch(f"{root}/coverage.json")
        manifest = json.loads(data)
        write_cache(path, data)
        return manifest
    return json.loads(path.read_bytes())


def cache_remote(
    root: str, directory: Path, terms: list[str], transfer: Transfer, *, cite: bool = False
) -> list[str]:
    """Fetch only term shards and small lookup tables, verifying their pins."""
    artifacts = cache_manifest(root, directory, transfer)["artifacts"]
    shards = sorted(
        {
            f"term-{hashlib.md5(term.encode(), usedforsecurity=False).digest()[0] % 64}.parquet"
            for term in terms
        }
        & artifacts.keys()
    )
    if not shards and not cite:
        return []

    def download(name: str) -> Transfer:
        path = directory / name
        measured = Transfer()
        if path.exists():
            return measured
        data = measured.fetch(f"{root}/{name}")
        if hashlib.sha256(data).hexdigest() != artifacts[name]["sha256"]:
            msg = f"Artifact digest mismatch: {name}"
            raise ValueError(msg)
        write_cache(path, data)
        return measured

    names = (
        ["citations.parquet", "pointers.parquet"]
        if cite
        else [*shards, "lengths.parquet", "pointers.parquet"]
    )
    with ThreadPoolExecutor(max_workers=6) as executor:
        for measured in executor.map(download, names):
            transfer.requests += measured.requests
            transfer.bytes += measured.bytes
    return [(directory / name).as_posix() for name in shards]


def write_cache(path: Path, data: bytes) -> None:
    """Expose a complete cache entry atomically, including to concurrent agents."""
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staging = Path(stream.name)
        stream.write(data)
    try:
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def normalized_terms(con: duckdb.DuckDBPyConnection, query: str) -> list[str]:
    """Tokenize query and phrase using the same analyzer as postings."""
    return con.execute(
        "SELECT regexp_extract_all(strip_accents(lower(?)), '[a-z0-9]+')", [query]
    ).fetchone()[0]


def search(
    con: duckdb.DuckDBPyConnection,
    root: str,
    files: list[str],
    query: str,
    *,
    limit: int | None,
    offset: int,
    start: str,
    end: str,
    court: str | None,
    kind: str | None,
) -> list[dict[str, object]]:
    """Apply shared corpus statistics before ranking any segment."""
    terms = sorted(set(normalized_terms(con, query)))
    phrases = [normalized_terms(con, phrase) for phrase in re.findall(r'"([^"]+)"', query)]
    if not terms:
        return []
    if any(not phrase for phrase in phrases):
        msg = "An exact phrase must contain searchable words"
        raise ValueError(msg)
    placeholders = ",".join("?" for _ in terms)
    results = con.execute(
        f"""WITH
      hits AS (SELECT * FROM read_parquet(?) WHERE term IN ({placeholders})),
      stats AS (SELECT count(*) n, avg(dl) av FROM read_parquet(?)),
      df AS (SELECT term, count(*) df FROM hits GROUP BY term),
      scored AS (
        SELECT h.id, sum(ln(1+(n-df+0.5)/(df+0.5)) *
            (tf*2.2)/(tf+1.2*(0.25+0.75*dl/av)) ORDER BY h.term) score,
            map(list(h.term), list(h.positions)) positions
        FROM hits h JOIN df USING(term) JOIN read_parquet(?) USING(id), stats
        GROUP BY h.id HAVING count(*) = ?
      ), verified AS (
        SELECT id, score FROM scored
        WHERE list_count(list_filter(?::VARCHAR[][], phrase ->
            list_count(list_filter(positions[phrase[1]], p ->
                list_count(list_filter(range(1, len(phrase)+1), i ->
                    list_contains(positions[phrase[i]], p+i-1)
                )) = len(phrase)
            )) = 0
        )) = 0
      ), matching AS (
        SELECT DISTINCT id FROM read_parquet(?)
        WHERE date BETWEEN ?::DATE AND ?::DATE
          AND (? IS NULL OR court = ?) AND (? IS NULL OR kind = ?)
      ), page AS (
        SELECT id, score FROM verified JOIN matching USING(id)
        ORDER BY score DESC, id LIMIT ? OFFSET ?
      )
      SELECT page.id, score, list(struct_pack(cnj := p.cnj, date := p.date,
          court := p.court, kind := p.kind, class := p.class, url := p.url,
          communication := p.communication, hash := p.hash)
          ORDER BY p.date, p.communication, p.url) pointers
      FROM page JOIN read_parquet(?) p USING(id) GROUP BY page.id, score
      ORDER BY score DESC, page.id""",
        [
            files,
            *terms,
            f"{root}/lengths.parquet",
            f"{root}/lengths.parquet",
            len(terms),
            phrases,
            f"{root}/pointers.parquet",
            start,
            end,
            court,
            court,
            kind,
            kind,
            limit,
            offset,
            f"{root}/pointers.parquet",
        ],
    )
    return [dict(zip(("id", "score", "pointers"), row, strict=True)) for row in results.fetchall()]


def read_member(url: str) -> bytes:
    """Request only the named member of an Archive ZIP."""
    with urlopen(url, timeout=40) as response:
        return response.read()


def open_original(
    url: str, communication: str, expected_hash: str, transfer: Transfer | None = None
) -> dict[str, object]:
    """Verify the communication and official hash before returning its original JSON."""
    payload = read_member(url) if transfer is None else transfer.fetch(url)
    result = next(
        (
            row
            for row in records(payload)
            if str(row["id"]) == communication and row["hash"] == expected_hash
        ),
        None,
    )
    if result is None:
        msg = f"Communication {communication} with the expected hash is missing from {url}"
        raise ValueError(msg)
    return result


def cnj_lookup(value: str, transfer: Transfer) -> dict[str, object]:
    """Resolve a CNJ through the existing published process-index schema."""
    cnj = re.sub(r"[.\-\s]", "", value)
    if not re.fullmatch(r"[0-9]{20}", cnj) or int(cnj[:7] + cnj[9:] + cnj[7:9]) % 97 != 1:
        msg = "CNJ inválido"
        raise ValueError(msg)
    item = f"causaganha-{cnj[9:13]}-{cnj[13]}-{cnj[14:16]}"
    index = decode_index(transfer.fetch(f"{BASE}/{item}/{cnj[16:]}.zip/{cnj[:9]}.pb"))
    publications = []
    for row in index["publicacoes"]:
        date, member, communication, digest = row[:4]
        source = publication_source(row)
        publications.append(
            {
                "cnj": cnj,
                "date": date,
                "source": source,
                "communication": communication,
                "hash": digest,
                "url": original_url(date, source, member),
            }
        )
    return {"publicacoes": publications, "datajud": index["datajud"]}


class Outcome(StrEnum):
    """Conservative labels for the pilot's candidate review."""

    RECOGNIZED = "reconhecimento"
    REJECTED = "rejeição"
    NOTICE = "abertura de vista"
    UNCLEAR = "inconclusivo"


TOPIC = re.compile(r"\bprescri[cç][aã]o\W+intercorrente\b", re.IGNORECASE)
DISPOSITION = re.compile(r"\b(?:ante o exposto|diante do exposto|pelo exposto|dispositivo)\b", re.I)
RULES = (
    (
        Outcome.RECOGNIZED,
        re.compile(
            r"(?<!não )\b(?:reconheço|declaro|pronuncio|decreto)\s+(?:de ofício[,\s]+)?(?:a\s+)?"
            r"prescrição intercorrente\b|\b(?:extingo|julgo\s+extint[ao])\b[^.!?]{0,180}"
            r"\b(?:em virtude d[ae]|ante a declaração d[ae]|em razão d[ae]|pela)\s+prescrição intercorrente",
            re.I,
        ),
    ),
    (
        Outcome.REJECTED,
        re.compile(
            r"\b(?:rejeito|afasto|não reconheço|deixo de reconhecer)\s+(?:a\s+)?"
            r"(?:(?:alegação|preliminar|tese|arguição)\s+de\s+)?prescrição intercorrente\b",
            re.I,
        ),
    ),
    (
        Outcome.NOTICE,
        re.compile(
            r"\b(?:intime-se|dê-se vista|abra-se vista|cite-se)\b[^.!?]{0,220}"
            r"\b(?:manifest|pronunci)[^.!?]{0,130}\bprescrição intercorrente\b",
            re.I,
        ),
    ),
)


def classify(body: str) -> tuple[Outcome, str]:
    """Return an explicit operative phrase or retain the candidate for human review."""
    markers = list(DISPOSITION.finditer(body))
    tail = body[markers[-1].end() :] if markers else body
    matches = [(label, match.group()) for label, rule in RULES if (match := rule.search(tail))]
    if len(matches) == 1:
        return matches[0]
    topic = TOPIC.search(tail) or TOPIC.search(body)
    if topic is None:
        return Outcome.UNCLEAR, ""
    return Outcome.UNCLEAR, topic.string[max(0, topic.start() - 65) : topic.end() + 90]


def audit(directory: Path, *, fiscal: bool) -> list[dict[str, object]]:
    """Enumerate every local candidate and supply evidence for adjudication."""
    with duckdb.connect(str(directory / "local.duckdb"), read_only=True) as con:
        cursor = con.execute(
            r"""SELECT cnj,date,court,kind,class,url,communication,hash,body
            FROM bodies JOIN pointers USING(id)
            WHERE regexp_matches(strip_accents(lower(body)), 'prescri[cç]ao\W+intercorrente')
            AND (NOT ? OR regexp_matches(strip_accents(lower(coalesce(class,''))), 'execucao fiscal')
                 OR regexp_matches(strip_accents(lower(body)), 'execucao\W+fiscal'))
            ORDER BY date, cnj, communication""",
            [fiscal],
        )
        columns = [column[0] for column in cursor.description][:-1]
        results = []
        for *fields, body in cursor.fetchall():
            outcome, excerpt = classify(body)
            results.append(
                {
                    **dict(zip(columns, fields, strict=True)),
                    "classification": outcome,
                    "excerpt": excerpt,
                }
            )
        return results


def citation(
    con: duckdb.DuckDBPyConnection, root: str, law: str, article: str, provision: str | None
) -> list[dict[str, object]]:
    """Match individual provisions before joining back to all pointers."""
    cursor = con.execute(
        """SELECT DISTINCT p.*, c.provision
        FROM read_parquet(?) c JOIN read_parquet(?) p USING(id)
        WHERE c.law = ? AND c.article = ?
          AND (? IS NULL OR list_contains(string_split(upper(c.provision), ', '), ?))
        ORDER BY p.date, p.cnj, p.communication, c.provision""",
        [
            f"{root}/citations.parquet",
            f"{root}/pointers.parquet",
            law.upper(),
            article,
            provision,
            provision.upper() if provision else None,
        ],
    )
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def annual_slice(directory: Path, start: date, end: date, output: Path) -> dict[str, object]:
    """Reuse the annual source cache and materialize a dated analytical sample."""
    from causaganha.indice_teor.construir import baixar_fontes

    if start > end or start.year != 2026 or end.year != 2026:
        msg = "Use an ordered date range within 2026"
        raise ValueError(msg)
    _, sources = baixar_fontes(directory, [], [2026])
    ((_, communications, bodies),) = sources
    with duckdb.connect() as con:
        con.execute("SET VARIABLE communications = ?", [str(communications)])
        con.execute("SET VARIABLE bodies = ?", [str(bodies)])
        con.execute("SET VARIABLE start = ?", [start])
        con.execute("SET VARIABLE end_date = ?", [end])
        export(
            con,
            """SELECT c.id, c.numero_processo, c.data_disponibilizacao,
                    c.nome_orgao, c.tipo_documento, t.texto
               FROM read_parquet(getvariable('communications')) c
               JOIN read_parquet(getvariable('bodies')) t ON c.texto_id = t.id
               WHERE c.data_disponibilizacao BETWEEN getvariable('start') AND getvariable('end_date')""",
            output,
        )
    return {
        "source_bytes": communications.stat().st_size + bodies.stat().st_size,
        "slice_bytes": output.stat().st_size,
        "output": str(output),
    }


def main() -> None:
    """Expose build, local or remote search, and original lookup."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", required=True, help="artifact directory or public HTTPS download root"
    )
    parser.add_argument("--cache", type=Path, default=Path(".djen-cache"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed")
    commands.add_parser("fetch")
    build = commands.add_parser("build")
    build.add_argument("--segments-only", action="store_true")
    commands.add_parser("package")
    publish = commands.add_parser("publish")
    publish.add_argument("--item", required=True)
    publish.add_argument("--bundle", action="store_true")
    commands.add_parser("coverage")
    annual = commands.add_parser("annual")
    annual.add_argument("--start", type=date.fromisoformat, required=True)
    annual.add_argument("--end", type=date.fromisoformat, required=True)
    annual.add_argument("--output", type=Path, required=True)
    review = commands.add_parser("audit")
    review.add_argument("--fiscal", action="store_true")
    review.add_argument("--csv", action="store_true")
    cite = commands.add_parser("citation")
    cite.add_argument("law")
    cite.add_argument("article")
    cite.add_argument("--provision")
    lookup = commands.add_parser("cnj")
    lookup.add_argument("value")
    original = commands.add_parser("original")
    original.add_argument("url")
    original.add_argument("communication")
    original.add_argument("hash")
    find = commands.add_parser("search")
    find.add_argument("query")
    find.add_argument("--daily", action="store_true")
    find.add_argument("--all", action="store_true")
    find.add_argument("--offset", type=int, default=0)
    find.add_argument("--start", default="2026-11-01")
    find.add_argument("--end", default="2026-11-30")
    find.add_argument("--court")
    find.add_argument("--kind")
    args = parser.parse_args()
    directory = Path(args.root)
    root = args.root.rstrip("/") if args.root.startswith("https://") else directory.as_posix()
    started = time.perf_counter()
    transfer = Transfer()
    if args.command == "fetch":
        fetch_month(directory, transfer)
        result = None
    elif args.command == "seed":
        seed(directory)
        result = None
    elif args.command == "build":
        segments(directory)
        result = None if args.segments_only else baseline(directory, "prescrição intercorrente")
    elif args.command in {"package", "publish"}:
        paths = package(directory)
        if args.command == "publish":
            from causaganha.indice_teor.publicar import enviar

            if args.bundle:
                bundle = directory / "indice.zip"
                with ZipFile(bundle, "w") as archive:
                    for path in paths:
                        archive.write(path, path.name)
                enviar(bundle, bundle.name, args.item)
            else:
                for path in paths:
                    enviar(path, path.name, args.item)
        result = [path.name for path in paths]
    elif args.command == "coverage":
        result = json.loads(
            transfer.fetch(f"{root}/coverage.json")
            if root.startswith("https://")
            else (directory / "coverage.json").read_bytes()
        )
    elif args.command == "audit":
        result = audit(directory, fiscal=args.fiscal)
    elif args.command == "annual":
        result = annual_slice(directory, args.start, args.end, args.output)
    elif args.command == "citation":
        with duckdb.connect() as con:
            if root.startswith("https://"):
                cache = args.cache / hashlib.sha256(root.encode()).hexdigest()
                cache_remote(root, cache, [], transfer, cite=True)
                root = cache.as_posix()
            result = citation(con, root, args.law, args.article, args.provision)
    elif args.command == "cnj":
        result = cnj_lookup(args.value, transfer)
    elif args.command == "original":
        result = open_original(args.url, args.communication, args.hash, transfer)
    else:
        files = [f"{root}/month.parquet"]
        if args.daily:
            files = sorted(path.as_posix() for path in (directory / "daily").glob("*.parquet"))
        with duckdb.connect() as con:
            if root.startswith("https://"):
                # Each public root is immutable. Different roots cannot share artifact files.
                cache = args.cache / hashlib.sha256(root.encode()).hexdigest()
                files = cache_remote(root, cache, normalized_terms(con, args.query), transfer)
                root = cache.as_posix()
            result = (
                search(
                    con,
                    root,
                    files,
                    args.query,
                    limit=None if args.all else 20,
                    offset=args.offset,
                    start=args.start,
                    end=args.end,
                    court=args.court,
                    kind=args.kind,
                )
                if files
                else []
            )
    if args.command == "audit" and args.csv:
        sys.stdout.reconfigure(encoding="utf-8")
        writer = csv.DictWriter(
            sys.stdout,
            fieldnames=[
                "cnj",
                "date",
                "classification",
                "excerpt",
                "url",
                "communication",
                "hash",
                "court",
                "kind",
                "class",
            ],
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(result)
    else:
        print(json.dumps(result, default=str, ensure_ascii=True, allow_nan=False))
    print(
        json.dumps(
            {
                "seconds": round(time.perf_counter() - started, 3),
                "requests": transfer.requests,
                "bytes": transfer.bytes,
            }
        ),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
