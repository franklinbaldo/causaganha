"""Export the pilot corpus with normalized lexical tokens for PISA."""

import sys
from pathlib import Path

import duckdb


def export(work: Path) -> None:
    """Write one search-engine record per pilot text group."""
    with duckdb.connect(str(work / "local.duckdb"), read_only=True) as con:
        con.execute(
            """COPY (
                SELECT id::VARCHAR title,
                    array_to_string(regexp_extract_all(strip_accents(lower(body)), '[a-z0-9]+'), ' ') AS content
                FROM bodies ORDER BY id
            ) TO ? (FORMAT JSON)""",
            [str(work / "corpus.jsonl")],
        )


if __name__ == "__main__":
    export(Path(sys.argv[1]))
