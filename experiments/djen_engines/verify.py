"""Verify every matching group against a text scan and compare exact top-20 score bits."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote
from zipfile import ZIP_DEFLATED, ZipFile

import duckdb

from causaganha.indice_teor.piloto_djen import records

MONTHS = ("2026-10", "2026-11")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def measure(path: Path, reference: dict) -> tuple[dict, dict]:
    top = {}
    samples = []
    times = {}
    checked = []
    for line in path.read_text().splitlines():
        if line.startswith("open\t"):
            times["open_ms"] = int(line.split()[1]) / 1e6
            continue
        rep, name, nanos, data = line.split("\t")
        hits = data.split(",") if data else []
        if rep == "0":
            top[name] = hits
            if name == "fiscal":
                times["first_fiscal_ms"] = int(nanos) / 1e6
        elif rep == "6":
            assert {v.split(":")[0] for v in hits} == set(reference[name]), (path, name)
            assert len(hits) == len(reference[name]), (path, name)
            assert hits[:20] == top[name], (path, name, "cut at 20")
            checked.append(name)
        else:
            assert hits == top[name], (path, name, rep)
            samples.append(int(nanos) / 1e6)
    assert set(checked) == set(reference) == set(top)
    samples.sort()
    for p in (50, 95):
        times[f"p{p}_ms"] = samples[math.ceil(len(samples) * p / 100) - 1]
    times["max_ms"] = samples[-1]
    times["samples"] = len(samples)
    return top, times


def comparison(a: dict, b: dict) -> dict:
    def ids(entries: list[str]) -> list[str]:
        return [e.split(":")[0] for e in entries]

    return {
        "identical_scores_and_order": [q for q in a if a[q] == b[q]],
        "identical_order": [q for q in a if ids(a[q]) == ids(b[q])],
        "common_ids": {q: len(set(ids(a[q])) & set(ids(b[q]))) for q in a},
    }


def package(work: Path, engine: str, layout: str, coverage: dict) -> dict:
    files = {f"index/{p.name}": p for p in (work / engine / layout).iterdir() if p.is_file()}
    index_bytes = sum(p.stat().st_size for p in files.values())
    months = (layout,) if layout in MONTHS else MONTHS
    if layout != "overlap":
        for month in months:
            files[f"{month}/pointers.parquet"] = work / month / "pointers.parquet"
    pointer_bytes = sum(p.stat().st_size for p in files.values() if p.suffix == ".parquet")
    path = work / "packages" / f"{engine}-{layout}.zip"
    with ZipFile(path, "w", compression=ZIP_DEFLATED, compresslevel=3) as bundle:
        for name, source in sorted(files.items()):
            bundle.write(source, name)
        bundle.writestr(
            "manifest.json",
            json.dumps(
                {
                    "engine": engine,
                    "version": {"tantivy": "0.25.0", "lucene": "10.3.1"}[engine],
                    "layout": layout,
                    "tokenizer": "pilot lower/strip_accents/[a-z0-9]+ v1",
                    "coverage": [coverage[m] for m in months],
                    "sha256": {name: digest(source) for name, source in files.items()},
                },
                sort_keys=True,
            ),
        )
    return {
        "index_bytes": index_bytes,
        "pointer_bytes": pointer_bytes,
        "zip_bytes": path.stat().st_size,
        "sha256": digest(path),
    }


def verify_locator(work: Path, gid: str) -> dict:
    paths = [str(work / m / "pointers.parquet") for m in MONTHS]
    with duckdb.connect() as con:
        pointers = con.execute(
            """SELECT digest, cnj, communication, hash, url, date::VARCHAR
                FROM read_parquet(?) WHERE gid=? ORDER BY date, communication""",
            [paths, int(gid)],
        ).fetchall()
    for group_hash, cnj, cid, official_hash, url, day in pointers:
        zipped, member = url.split(".zip/", 1)
        path = work / day[:7] / (zipped.rsplit("/", 1)[1] + ".zip")
        with ZipFile(path) as archive:
            row = next(r for r in records(archive.read(unquote(member))) if str(r["id"]) == cid)
        assert row["hash"] == official_hash and str(row["numero_processo"]) == cnj
        assert (
            hashlib.sha256((cnj + "\0" + str(row.get("texto") or "")).encode()).hexdigest()
            == group_hash
        )
    assert pointers
    return {
        "gid": gid,
        "cnj": pointers[0][1],
        "pointers_verified": len(pointers),
        "days": sorted({p[-1] for p in pointers}),
        "url": pointers[0][4],
        "communication": pointers[0][2],
        "hash": pointers[0][3],
    }


def reopen_packages(work: Path, engine: str, expected: list[str]) -> dict:
    """Time one fresh process and resolve the results from the unpacked delivery alone."""
    with TemporaryDirectory(dir=work) as tmp:
        cache = Path(tmp)
        start = time.perf_counter()
        for layout in (*MONTHS, "overlap"):
            with ZipFile(work / "packages" / f"{engine}-{layout}.zip") as bundle:
                bundle.extractall(cache / layout)
            manifest = json.loads((cache / layout / "manifest.json").read_text())
            for name, checksum in manifest["sha256"].items():
                assert digest(cache / layout / name) == checksum
        unpack = time.perf_counter() - start
        query = cache / "query.tsv"
        query.write_text("fiscal\tprescricao intercorrente|execucao fiscal\n")
        cmd = (
            ["java", "-Xmx2g", "-cp", f"{work}/jars:{work}/jars/*", "LuceneBench"]
            if engine == "lucene"
            else [str(work / "target/release/djen-tantivy-bench")]
        )
        start = time.perf_counter()
        output = subprocess.check_output(
            [
                *cmd,
                "lookup",
                str(query),
                str(cache / "overlap/index"),
                *[str(cache / m / "index") for m in MONTHS],
            ],
            text=True,
        )
        ranked = output.splitlines()[-1].split("\t")[3].split(",")
        assert ranked == expected
        ranked_at = time.perf_counter()
        ids = [int(v.split(":")[0]) for v in ranked]
        paths = [str(cache / m / m / "pointers.parquet") for m in MONTHS]
        with duckdb.connect() as con:
            rows = con.execute(
                """SELECT gid,cnj,date,court,kind,url,communication,hash
                                  FROM read_parquet(?) WHERE gid IN (SELECT unnest(?))""",
                [paths, ids],
            ).fetchall()
        assert set(ids) == {r[0] for r in rows}
        done = time.perf_counter()
        return {
            "unpack_and_verify_s": unpack,
            "new_process_rank_ms": (ranked_at - start) * 1000,
            "rank_and_read_pointers_ms": (done - start) * 1000,
            "groups": len(ids),
            "pointers": len(rows),
        }


def verify(work: Path) -> None:
    results = work / "results"
    coverage = json.loads((work / "coverage.json").read_text())
    reference = json.loads((work / "reference.json").read_text())
    summary = {"hits": {k: len(v) for k, v in reference.items()}, "engines": {}}
    all_top = {}
    for engine in ("lucene", "tantivy"):
        report = {"timings": {}, "packages": {}, "build_seconds": {}}
        layouts = ["mono", "pair", "unique", "corrected"]
        if engine == "tantivy":
            layouts.append("independent")
        for layout in layouts:
            all_top[engine, layout], report["timings"][layout] = measure(
                results / f"{engine}-{layout}.tsv", reference
            )
        for lhs, rhs in (("mono", "pair"), ("unique", "corrected"), ("unique", "pair")):
            report[f"{lhs}_vs_{rhs}"] = comparison(all_top[engine, lhs], all_top[engine, rhs])
        if engine == "tantivy":
            report["pair_vs_independent"] = comparison(
                all_top[engine, "pair"], all_top[engine, "independent"]
            )
        for layout in (*MONTHS, "overlap", "mono", "unique"):
            report["packages"][layout] = package(work, engine, layout, coverage)
            report["build_seconds"][layout] = float(
                (results / f"{engine}-{layout}.build").read_text()
            )
        report["reopened_packages"] = reopen_packages(
            work, engine, all_top[engine, "corrected"]["fiscal"]
        )
        summary["engines"][engine] = report
    summary["cross_engine"] = comparison(
        all_top["lucene", "corrected"], all_top["tantivy", "corrected"]
    )
    with (work / "overlap.tsv").open() as rows:
        duplicate = rows.readline().split("\t")[0]
    summary["originals"] = [verify_locator(work, duplicate)]
    for engine in ("lucene", "tantivy"):
        summary["originals"].append(
            verify_locator(work, all_top[engine, "corrected"]["fiscal"][0].split(":")[0])
        )
    (results / "summary.json").write_text(json.dumps(summary, indent=2))
    for engine in ("lucene", "tantivy"):
        for comparison_name in ("mono_vs_pair", "unique_vs_corrected"):
            same = summary["engines"][engine][comparison_name]["identical_scores_and_order"]
            assert set(same) == set(reference), (engine, comparison_name, same)


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
