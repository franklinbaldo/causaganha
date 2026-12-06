"""Publish verified Tantivy packages under one immutable Archive item."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from causaganha.indice_teor.publicar import enviar

METADATA = {
    "title": "CausaGanha: DJEN TJRO 2026 (Tantivy lexical index)",
    "mediatype": "data",
    "subject": "DJEN; TJRO; Tantivy; CausaGanha",
    "description": "Monthly full-text search indexes and pointers for the public DJEN/TJRO 2026 snapshot.",
}


def publish(work: Path, item: str) -> None:
    """Upload payloads before making their catalog public."""
    packages = work / "packages"
    manifest = packages / "catalog.json"
    catalog = json.loads(manifest.read_bytes())
    verified = json.loads((work / "results/summary.json").read_bytes())
    assert set(verified["verification"]) == {"all", "oct_nov", "nonconsecutive"}
    assert catalog["root"] == f"https://archive.org/download/{item}"
    for path in [
        *sorted(packages.glob("*.zip")),
        work / "tools" / catalog["reader_linux_x86_64"]["file"],
        manifest,
    ]:
        enviar(path, path.name, item, metadata=METADATA)


if __name__ == "__main__":
    publish(Path(sys.argv[1]), sys.argv[2])
