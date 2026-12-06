"""Download a pinned DJEN Tantivy selection and search it from the local cache."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import struct
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import ZipFile

import duckdb

from causaganha.indice_teor.piloto_djen import normalized_terms
from verify import digest


@dataclass(frozen=True)
class Artifact:
    file: str
    bytes: int
    sha256: str

    @classmethod
    def from_entry(cls, entry: dict) -> Artifact:
        """Read a catalog entry and reject unsafe artifact names."""
        name, size, checksum = entry["file"], entry["bytes"], entry["sha256"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", name) or not re.fullmatch(
            r"[a-f0-9]{64}", checksum
        ):
            msg = "Invalid catalog artifact"
            raise ValueError(msg)
        return cls(name, size, checksum)

    def check(self, path: Path) -> None:
        """Check the artifact before exposing it to the reader."""
        if path.stat().st_size != self.bytes or digest(path) != self.sha256:
            msg = f"Archive artifact failed validation: {self.file}"
            raise ValueError(msg)


@dataclass(frozen=True)
class Download:
    requests: int = 0
    bytes: int = 0


@dataclass(frozen=True)
class Selection:
    cache: Path
    root: str
    months: tuple[str, ...]
    mask: int
    packages: tuple[Artifact, ...]
    reader: Artifact

    @classmethod
    def load(cls, cache: Path, root: str, catalog: dict, months: list[str]) -> Selection:
        """Resolve the packages and mask from a single published snapshot."""
        if (
            catalog["version"] != 1
            or catalog["engine"] != "tantivy-0.25.0"
            or catalog["root"] != root
        ):
            msg = "Catalog or engine mismatch"
            raise ValueError(msg)
        available = catalog["months"]
        selected = tuple(sorted(set(months or available)))
        if set(selected) - available.keys() or not selected:
            msg = f"Choose one or more months from {', '.join(available)}"
            raise ValueError(msg)
        packages = [Artifact.from_entry(available[m]["package"]) for m in selected]
        if len(selected) > 1:
            packages.append(Artifact.from_entry(catalog["correction"]))
        mask = sum(1 << (int(m[-2:]) - 1) for m in selected)
        return cls(
            cache,
            root,
            selected,
            mask,
            tuple(packages),
            Artifact.from_entry(catalog["reader_linux_x86_64"]),
        )

    def folder(self, entry: Artifact) -> Path:
        """Locate an installed immutable artifact."""
        return self.cache / f"{entry.file}-{entry.sha256[:16]}"

    def acquire(self, entry: Artifact) -> Download:
        """Download, validate, and atomically install one package or executable."""
        target = self.folder(entry)
        if target.is_dir():
            return Download()
        with TemporaryDirectory(dir=self.cache) as tmp:
            staging = Path(tmp)
            path = staging / entry.file
            measured = download(f"{self.root}/{entry.file}", path)
            entry.check(path)
            installed = staging / "verified"
            installed.mkdir()
            if entry.file.endswith(".zip"):
                with ZipFile(path) as bundle:
                    manifest = json.loads(bundle.read("manifest.json"))
                    assert set(bundle.namelist()) == {"manifest.json", *manifest}
                    for name, checksum in manifest.items():
                        if not re.fullmatch(r"(?:index/)?[a-zA-Z0-9_.-]+", name) or name.endswith(
                            ("/.", "/..")
                        ):
                            msg = f"Invalid ZIP member {name}"
                            raise ValueError(msg)
                        extracted = Path(bundle.extract(name, installed))
                        assert digest(extracted) == checksum, name
            else:
                executable = installed / entry.file
                path.replace(executable)
                executable.chmod(0o755)
            install(installed, target)
        return measured

    def read(
        self, expression: str, binary: Path, offset: int, limit: int
    ) -> tuple[list[dict], dict]:
        """Run the local reader and resolve all selected communication pointers."""
        paths = [self.folder(entry) for entry in self.packages[: len(self.months)]]
        correction = self.folder(self.packages[-1]) / "index" if len(self.months) > 1 else "-"
        with TemporaryDirectory(dir=self.cache) as tmp:
            spec = Path(tmp) / "query.tsv"
            spec.write_text(f"query\t{expression}\n", encoding="utf-8")
            started = time.perf_counter()
            output = subprocess.check_output(
                [
                    binary,
                    "lookup-months",
                    spec,
                    correction,
                    str(self.mask),
                    str(offset + limit),
                    *(p / "index" for p in paths),
                ],
                text=True,
            )
            ranking_ms = (time.perf_counter() - started) * 1000
        hits = output.splitlines()[-1].split("\t")[3]
        ranked = [hit.split(":") for hit in hits.split(",") if hit][offset:]
        ids = [int(gid) for gid, _ in ranked]
        rows_by_id = {gid: [] for gid in ids}
        with duckdb.connect() as con:
            results = con.execute(
                """SELECT gid, cnj, date::VARCHAR, court, kind, communication, hash, url
                FROM read_parquet(?) WHERE gid IN (SELECT unnest(?)) ORDER BY date, communication""",
                [[str(p / "pointers.parquet") for p in paths], ids],
            )
            fields = tuple(col[0] for col in results.description[1:])
            for gid, *row in results.fetchall():
                rows_by_id[gid].append(dict(zip(fields, row, strict=True)))
        assert all(rows_by_id.values())
        rows = [
            {
                "id": gid,
                "score": struct.unpack("!f", int(bits).to_bytes(4, "big"))[0],
                "pointers": rows_by_id[int(gid)],
            }
            for gid, bits in ranked
        ]
        return rows, {
            "process_and_rank_ms": ranking_ms,
            "rank_and_pointers_ms": (time.perf_counter() - started) * 1000,
        }


def install(source: Path, target: Path) -> None:
    """Publish an entry atomically, accepting another worker's completed install."""
    try:
        source.rename(target)
    except OSError:
        if not target.exists():
            raise


def download(url: str, destination: Path) -> Download:
    """Count payload bytes and the final redirect chain from curl."""
    output = subprocess.check_output(
        [
            "curl",
            "-fsSL",
            "--retry",
            "2",
            "--connect-timeout",
            "20",
            "--max-time",
            "600",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--write-out",
            "%{num_redirects} %{size_download}",
            "-o",
            str(destination),
            url,
        ],
        text=True,
    )
    redirects, size = map(int, output.split())
    return Download(redirects + 1, size)


def normalize(query: str) -> str:
    """Convert exact phrases and required terms to the reader's query syntax."""
    parts = re.split(r'("[^"]*")', query)
    if query.count('"') % 2:
        msg = "Close the quotation mark in the query"
        raise ValueError(msg)
    with duckdb.connect() as con:
        clauses = [
            clause
            for i, part in enumerate(parts)
            for clause in (
                [" ".join(normalized_terms(con, part))] if i % 2 else normalized_terms(con, part)
            )
        ]
    if not clauses or "" in clauses:
        msg = "Each quoted phrase must contain searchable words"
        raise ValueError(msg)
    return "|".join(dict.fromkeys(clauses))


def main() -> None:
    """Download the chosen months once and print JSON results and timings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--months", nargs="+", metavar="YYYY-MM")
    parser.add_argument("--reader", type=Path)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("query")
    args = parser.parse_args()
    if args.limit < 1 or args.offset < 0:
        parser.error("limit must be positive and offset nonnegative")
    url = urlsplit(args.catalog)
    if (
        url.scheme != "https"
        or url.hostname != "archive.org"
        or not re.fullmatch(r"/download/[a-zA-Z0-9-]+/catalog\.json", url.path)
        or url.query
        or url.fragment
    ):
        parser.error("use the HTTPS catalog.json URL from an Internet Archive item")
    if not args.reader and (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        parser.error("compile the reader on this platform and supply its path with --reader")
    start = time.perf_counter()
    expression = normalize(args.query)
    cache = args.cache.resolve() / hashlib.sha256(args.catalog.encode()).hexdigest()[:16]
    cache.mkdir(parents=True, exist_ok=True)
    manifest = cache / "catalog.json"
    transfer = Download()
    if not manifest.exists():
        with TemporaryDirectory(dir=cache) as tmp:
            staging = Path(tmp) / "catalog.json"
            transfer = download(args.catalog, staging)
            json.loads(staging.read_bytes())
            install(staging, manifest)
    catalog = json.loads(manifest.read_bytes())
    selection = Selection.load(cache, args.catalog.rsplit("/", 1)[0], catalog, args.months)
    entries = selection.packages if args.reader else (*selection.packages, selection.reader)
    with ThreadPoolExecutor(max_workers=4) as pool:
        transfers = [transfer, *pool.map(selection.acquire, entries)]
    local = time.perf_counter()
    binary = (
        args.reader.resolve()
        if args.reader
        else selection.folder(selection.reader) / selection.reader.file
    )
    results, metrics = selection.read(expression, binary, args.offset, args.limit)
    print(
        json.dumps(
            {
                "months": selection.months,
                "coverage": {
                    m: [day["date"] for day in catalog["months"][m]["days"]]
                    for m in selection.months
                },
                "results": results,
                "metrics": {
                    **metrics,
                    "prepare_ms": (local - start) * 1000,
                    "total_ms": (time.perf_counter() - start) * 1000,
                    "requests": sum(t.requests for t in transfers),
                    "bytes": sum(t.bytes for t in transfers),
                },
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
