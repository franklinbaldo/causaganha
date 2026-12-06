"""Freeze two independently buildable monthly corpora and a full-text reference scan."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import duckdb

from causaganha.indice_teor.piloto_djen import Transfer, fetch_month, seed

HERE = Path(__file__).resolve().parent
MONTHS = ("2026-10", "2026-11")


def prepare(work: Path) -> None:
    pins = dict(line.split("  ")[::-1] for line in (HERE / "sources.sha1").read_text().splitlines())
    work.mkdir(parents=True, exist_ok=True)
    manifest = {}
    with duckdb.connect(str(work / "reference.duckdb")) as con:
        con.execute(
            "CREATE OR REPLACE TABLE corpus(month VARCHAR, gid BIGINT, digest VARCHAR, tokens VARCHAR)"
        )
        for month in MONTHS:
            cache = work / month
            fetch_month(cache, Transfer(), month)
            hashes = {
                p.name: hashlib.sha1(p.read_bytes(), usedforsecurity=False).hexdigest()
                for p in sorted(cache.glob("*.zip"))
            }
            if hashes != {k: v for k, v in pins.items() if k.startswith(f"djen-{month}-")}:
                msg = f"Source snapshot changed for {month}"
                raise ValueError(msg)
            seed(cache, month)
            db = str(cache / "local.duckdb").replace("'", "''")
            con.execute(f"ATTACH '{db}' AS m (READ_ONLY)")
            con.execute(
                """INSERT INTO corpus SELECT ?, ('0x' || left(digest, 15))::BIGINT, digest,
                    array_to_string(regexp_extract_all(strip_accents(lower(body)), '[a-z0-9]+'), ' ')
                    FROM m.bodies""",
                [month],
            )
            con.execute(
                """COPY (SELECT gid, tokens FROM corpus WHERE month=$period ORDER BY gid)
                TO $destination (FORMAT CSV, DELIMITER '\t', HEADER FALSE, NULL '')""",
                {"period": month, "destination": str(work / f"{month}.tsv")},
            )
            con.execute(
                """COPY (SELECT ('0x' || left(b.digest, 15))::BIGINT gid, b.digest, p.* EXCLUDE(id)
                    FROM m.pointers p JOIN m.bodies b USING(id) ORDER BY gid,date,communication)
                TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""",
                [str(cache / "pointers.parquet")],
            )
            manifest[month] = json.loads((cache / "coverage.json").read_text())
            manifest[month]["sha1"] = hashes
            con.execute("DETACH m")
        assert con.sql("SELECT count(DISTINCT gid)=count(DISTINCT digest) FROM corpus").fetchone()[
            0
        ]
        assert con.sql(
            "SELECT count(*)=0 FROM corpus WHERE tokens IS NULL OR tokens=''"
        ).fetchone()[0]
        # Lucene has a 32766-byte limit per term. Both backends must see identical tokens.
        longest = con.sql("""SELECT max(list_max(list_transform(
                          string_split(tokens, ' '), t -> length(t)))) FROM corpus""").fetchone()[0]
        assert longest <= 32766
        manifest["max_token_bytes"] = longest
        manifest["distinct_groups"], manifest["monthly_groups"] = con.sql(
            "SELECT count(DISTINCT gid),count(*) FROM corpus"
        ).fetchone()
        for name, condition in (("unique", ""), ("overlap", "HAVING count(*) > 1")):
            con.execute(
                f"""COPY (SELECT gid, first(tokens) FROM corpus GROUP BY gid
                        {condition} ORDER BY gid) TO ?
                        (FORMAT CSV, DELIMITER '\t', HEADER FALSE, NULL '')""",
                [str(work / f"{name}.tsv")],
            )
        reference = {}
        for line in (HERE / "queries.tsv").read_text().splitlines():
            name, expr = line.split("\t")
            clauses = expr.split("|")
            predicate = " AND ".join("contains(' ' || tokens || ' ', ?)" for _ in clauses)
            rows = con.execute(
                f"SELECT DISTINCT gid FROM corpus WHERE {predicate} ORDER BY gid",
                [f" {c} " for c in clauses],
            ).fetchall()
            reference[name] = [str(row[0]) for row in rows]
        (work / "reference.json").write_text(json.dumps(reference))
        (work / "coverage.json").write_text(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
