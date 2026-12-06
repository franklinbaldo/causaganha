"""Build and verify the pinned 2026 DJEN/TJRO Tantivy snapshot."""

from __future__ import annotations

import hashlib
import json
import math
import struct
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import duckdb

from causaganha.indice_teor.piloto_djen import BASE, ITEM, seed
from verify import comparison, digest, measure

HERE = Path(__file__).resolve().parent
MONTHS = tuple(f"2026-{i:02}" for i in range(1, 13))


@dataclass(frozen=True)
class Source:
    name: str
    sha1: str

    def download(self, folder: Path) -> None:
        path = folder / self.name
        if not path.exists():
            subprocess.run(
                [
                    "curl",
                    "-fsSL",
                    "--retry",
                    "4",
                    "--max-time",
                    "120",
                    f"{BASE}/{ITEM}/{self.name}",
                    "-o",
                    str(path),
                ],
                check=True,
            )
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha1").hexdigest()
        if actual != self.sha1:
            path.unlink()
            msg = f"Invalid source digest for {self.name}"
            raise ValueError(msg)


def month_mask(months: tuple[str, ...]) -> int:
    """Return the bitset for a selection in this snapshot."""
    return sum(1 << MONTHS.index(month) for month in months)


def build_index(binary: Path, index: Path, tsv: Path) -> float:
    start = time.perf_counter()
    subprocess.run([binary, "build", index, tsv], check=True)
    return time.perf_counter() - start


def artifact(path: Path) -> dict[str, str | int]:
    return {"file": path.name, "bytes": path.stat().st_size, "sha256": digest(path)}


def package(index: Path, target: Path, pointers: Path | None = None) -> dict[str, str | int]:
    files = {
        f"index/{p.name}": p
        for p in sorted(index.iterdir())
        if p.is_file() and not p.name.endswith(".lock")
    }
    if pointers is not None:
        files["pointers.parquet"] = pointers
    with ZipFile(target, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        for name, file in files.items():
            archive.write(file, name)
        archive.writestr(
            "manifest.json", json.dumps({name: digest(file) for name, file in files.items()})
        )
    return {**artifact(target), "unpacked_bytes": sum(p.stat().st_size for p in files.values())}


def prepare_month(
    con: duckdb.DuckDBPyConnection,
    binary: Path,
    work: Path,
    month: str,
    sources: tuple[Source, ...],
) -> dict:
    folder = work / month
    folder.mkdir()
    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(lambda source: source.download(folder), sources))
    seed(folder, month)
    stage = str(folder / "local.duckdb").replace("'", "''")
    con.execute(f"ATTACH '{stage}' AS stage (READ_ONLY)")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE normalized AS
        SELECT id, ('0x' || left(digest, 15))::BIGINT gid, digest,
               array_to_string(regexp_extract_all(strip_accents(lower(body)), '[a-z0-9]+'), ' ') tokens
        FROM stage.bodies
    """)
    indexed, no_terms = con.sql(
        "SELECT count(*) FILTER (WHERE tokens <> ''), count(*) FILTER (WHERE tokens = '') FROM normalized"
    ).fetchone()
    con.execute(
        """COPY (SELECT gid, digest, tokens, $month_bit::BIGINT month_bit FROM normalized
                         WHERE tokens <> '') TO $path (FORMAT PARQUET, COMPRESSION ZSTD)""",
        {"month_bit": month_mask((month,)), "path": str(folder / "corpus.parquet")},
    )
    pointers = folder / "pointers.parquet"
    con.execute(
        """COPY (SELECT n.gid, n.digest, p.* EXCLUDE(id)
                        FROM stage.pointers p JOIN normalized n USING (id)
                        WHERE n.tokens <> '' ORDER BY n.gid, date, communication)
                   TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""",
        [str(pointers)],
    )
    tsv = folder / "month.tsv"
    con.execute(
        """COPY (SELECT gid, tokens FROM normalized WHERE tokens <> '' ORDER BY gid)
                   TO ? (FORMAT CSV, DELIMITER '\t', HEADER FALSE)""",
        [str(tsv)],
    )
    con.execute("DROP TABLE normalized")
    con.execute("DETACH stage")
    (folder / "local.duckdb").unlink()
    index = folder / "index"
    build = build_index(binary, index, tsv)
    tsv.unlink()
    coverage = json.loads((folder / "coverage.json").read_bytes())
    for day in coverage["days"]:
        day["sha1"] = next(source.sha1 for source in sources if source.name == day["zip"])
    packed = package(index, work / "packages" / f"tantivy-{month}.zip", pointers)
    print(f"{month}: {indexed} groups, {packed['bytes']} bytes", flush=True)
    return {
        **coverage,
        "indexed_groups": indexed,
        "no_terms": no_terms,
        "build_seconds": build,
        "package": packed,
        "pointers_bytes": pointers.stat().st_size,
    }


def registry(con: duckdb.DuckDBPyConnection, folder: Path) -> None:
    pattern = str(folder / "2026-*" / "corpus.parquet").replace("'", "''")
    con.execute(f"CREATE VIEW corpus AS SELECT * FROM read_parquet('{pattern}')")
    con.execute("""CREATE TEMP TABLE groups AS
                   SELECT gid, bit_or(month_bit) mask, min(digest)=max(digest) same_digest
                   FROM corpus GROUP BY gid""")
    assert con.sql("SELECT bool_and(same_digest) FROM groups").fetchone()[0]


def select_corpus(con: duckdb.DuckDBPyConnection, selection: int) -> None:
    con.execute(f"""CREATE OR REPLACE TEMP VIEW selected AS
        SELECT gid, tokens FROM groups JOIN corpus USING(gid)
        WHERE mask & {selection} <> 0
        AND month_bit = ((mask & {selection}) & -(mask & {selection}))""")


def reference(con: duckdb.DuckDBPyConnection) -> dict[str, list[str]]:
    names = []
    filters = []
    params = []
    for line in (HERE / "queries.tsv").read_text().splitlines():
        name, expr = line.split("\t")
        clauses = expr.split("|")
        predicate = " AND ".join("contains(' ' || tokens || ' ', ?)" for _ in clauses)
        names.append(name)
        filters.append(f"list(gid) FILTER (WHERE {predicate})")
        params.extend(f" {c} " for c in clauses)
    (results,) = con.execute(f"SELECT {', '.join(filters)} FROM selected", params).fetchall()
    return {name: [str(gid) for gid in ids or []] for name, ids in zip(names, results, strict=True)}


def verify_selection(
    con: duckdb.DuckDBPyConnection, binary: Path, work: Path, name: str, months: tuple[str, ...]
) -> dict:
    mask = month_mask(months)
    select_corpus(con, mask)
    with TemporaryDirectory(dir=work) as tmp:
        root = Path(tmp)
        tsv = root / "reference.tsv"
        con.execute(
            "COPY (SELECT gid,tokens FROM selected) TO ? (FORMAT CSV, DELIMITER '\t', HEADER FALSE)",
            [str(tsv)],
        )
        build_index(binary, root / "reference", tsv)
        tsv.unlink()
        spec = HERE / "queries.tsv"
        oracle = reference(con)
        ref_path = work / "results" / f"{name}-monolith.tsv"
        with ref_path.open("wb") as output:
            subprocess.run([binary, "search", spec, root / "reference"], stdout=output, check=True)
        merged_path = work / "results" / f"{name}-months.tsv"
        with merged_path.open("wb") as output:
            subprocess.run(
                [
                    binary,
                    "months",
                    spec,
                    work / "recurrence",
                    str(mask),
                    *(work / m / "index" for m in months),
                ],
                stdout=output,
                check=True,
            )
        a, ref_times = measure(ref_path, oracle)
        b, merged_times = measure(merged_path, oracle)
        checks = comparison(a, b)
        # Compare ordered IDs exactly. Float sums can differ in the last bits
        # when Tantivy orders conjunction scorers using per-segment costs.
        assert set(checks["identical_order"]) == set(oracle), (name, checks)

        def value(record: str) -> float:
            return struct.unpack("!f", int(record.split(":")[1]).to_bytes(4, "big"))[0]

        delta = max(abs(value(x) - value(y)) for q in a for x, y in zip(a[q], b[q], strict=True))
        assert all(
            math.isclose(value(x), value(y), rel_tol=2e-7, abs_tol=1e-7)
            for q in a
            for x, y in zip(a[q], b[q], strict=True)
        ), (name, delta)
    return {
        "months": months,
        "groups": con.sql("SELECT count(*) FROM selected").fetchone()[0],
        "hits": {q: len(ids) for q, ids in oracle.items()},
        "comparison": checks,
        "max_score_difference": delta,
        "monolith": ref_times,
        "monthly": merged_times,
    }


def year(work: Path, binary: Path, base: str) -> None:
    (work / "packages").mkdir(parents=True)
    (work / "results").mkdir()
    sources = [
        Source(name, sha)
        for sha, name in (
            line.split("  ") for line in (HERE / "tjro-2026.sha1").read_text().splitlines()
        )
    ]
    with duckdb.connect(
        config={"memory_limit": "3GB", "temp_directory": str(work / "spill")}
    ) as con:
        months = {
            month: prepare_month(
                con,
                binary,
                work,
                month,
                tuple(s for s in sources if s.name.startswith(f"djen-{month}-")),
            )
            for month in MONTHS
        }
        registry(con, work)
        overlap = work / "recurrence.tsv"
        con.execute(
            """COPY (SELECT mask, tokens FROM groups JOIN corpus USING(gid)
                        WHERE bit_count(mask)>1 AND month_bit=(mask & -mask)) TO ?
                    (FORMAT CSV, DELIMITER '\t', HEADER FALSE)""",
            [str(overlap)],
        )
        subprocess.run([binary, "recurrence", work / "recurrence", overlap], check=True)
        overlap.unlink()
        recurring = package(work / "recurrence", work / "packages/recurrence.zip")
        counts = dict(
            con.sql("SELECT bit_count(mask),count(*) FROM groups GROUP BY 1 ORDER BY 1").fetchall()
        )
        catalog = {
            "version": 1,
            "source": ITEM,
            "engine": "tantivy-0.25.0",
            "root": base,
            "months": months,
            "correction": recurring,
            "reader_linux_x86_64": artifact(binary),
            "groups_by_month_count": counts,
        }
        (work / "packages/catalog.json").write_text(json.dumps(catalog, indent=2), encoding="utf-8")
        verification = {}
        for name, selected in (
            ("all", MONTHS),
            ("oct_nov", MONTHS[9:11]),
            ("nonconsecutive", ("2026-01", "2026-06", "2026-11", "2026-12")),
        ):
            verification[name] = verify_selection(con, binary, work, name, selected)
            print(f"{name}: passed all queries", flush=True)
        (work / "results/summary.json").write_text(
            json.dumps({**catalog, "verification": verification}, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    year(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3])
