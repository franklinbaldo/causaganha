"""Compare Fightin' Words signatures against lexical neighbors and random controls."""

from __future__ import annotations

import argparse
import gzip
import json
import random
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter

import duckdb
import numpy as np
from fightin_words import weighted_log_odds_dirichlet
from sklearn.feature_extraction.text import CountVectorizer

from causaganha.indice_teor.piloto_djen import audit, sql_path

TASK_A = ("795326538", "779033810", "784306045", "795442562", "775870175")
SEED = 1733
WIDTHS = (16, 32, 64)


@dataclass(frozen=True)
class Document:
    """Pilot ID and normalized identity, separate from evaluation labels."""

    id: int
    cnj: str
    body: str


@dataclass(frozen=True)
class Comparison:
    """One anchor and the outputs of two matched-size comparisons."""

    id: int
    cnj: str
    communication: str
    classification: str
    original_url: str
    original_hash: str
    neighbors: list[int]
    controls: list[int]
    neighbor_scores: list[tuple[str, float]]
    control_scores: list[tuple[str, float]]
    diagnostic_terms: list[str]
    neighbor_absent: int
    control_absent: int
    neighbor_query_hits: dict[int, bool]
    control_query_hits: dict[int, bool]


def vectorizer() -> CountVectorizer:
    """Extract alphabetic unigrams through trigrams without legal labels."""
    return CountVectorizer(
        strip_accents="unicode",
        token_pattern=r"(?u)\b[^\W\d_]{2,}\b",
        ngram_range=(1, 3),
    )


def signature(
    anchor: Document,
    reference: list[Document],
    background: Counter[str] | None,
) -> list[tuple[str, float]]:
    """Rank differential n-grams with the upstream implementation."""
    first, second = [anchor.body], [doc.body for doc in reference]
    counter = vectorizer()
    prior = 0.05
    if background is not None:
        counter.fit(first + second)
        weights = np.array(
            [1 + background[term] for term in counter.get_feature_names_out()], dtype=float
        )
        prior = weights * (0.05 * len(weights) / weights.sum())
        counter.set_params(vocabulary=counter.vocabulary_)
    scores = weighted_log_odds_dirichlet(first, second, prior=prior, cv=counter)
    return [(term, round(float(score), 4)) for term, score in reversed(scores) if score > 0][
        : max(WIDTHS)
    ]


def sample(root: Path) -> list[dict[str, object]]:
    """Pick five confirmed fiscal examples and six rows per audit label."""
    rows = audit(root, fiscal=False)
    rng = random.Random(SEED)
    pinned = [next(row for row in rows if row["communication"] == key) for key in TASK_A]
    seen = {row["cnj"] for row in pinned}
    selected = list(pinned)
    for label in ("reconhecimento", "rejeição", "abertura de vista", "inconclusivo"):
        candidates = [row for row in rows if row["classification"] == label]
        rng.shuffle(candidates)
        for row in candidates:
            if row["cnj"] in seen:
                continue
            selected.append(row)
            seen.add(row["cnj"])
            if sum(item["classification"] == label for item in selected[len(pinned) :]) == 6:
                break
    return selected


def prepare(con: duckdb.DuckDBPyConnection, root: Path) -> None:
    """Expose the complete month and compute shared BM25 statistics once."""
    con.read_parquet(str(root / "month.parquet")).create_view("postings")
    con.read_parquet(str(root / "lengths.parquet")).create_view("lengths")
    con.execute("""CREATE TEMP TABLE corpus AS
        SELECT count(*) n, avg(dl) av FROM lengths""")
    con.execute("""CREATE TEMP TABLE df AS SELECT term, count(*) df FROM postings GROUP BY term""")
    con.execute("""CREATE TEMP TABLE identity AS
        SELECT id, min(cnj) cnj FROM pointers WHERE id IS NOT NULL GROUP BY id""")


def neighbors(con: duckdb.DuckDBPyConnection, anchor: Document) -> list[Document]:
    """Find other-CNJ documents with a BM25 query derived from anchor terms."""
    terms = con.execute(
        """SELECT p.term FROM postings p JOIN df USING(term), corpus
        WHERE p.id = ? AND df >= 5 AND regexp_full_match(p.term, '[a-z]{3,}')
        ORDER BY ln(1+tf) * ln(n/df) DESC, term LIMIT 24""",
        [anchor.id],
    ).fetchall()
    placeholders = ",".join("?" for _ in terms)
    rows = con.execute(
        f"""WITH ranked AS (
            SELECT p.id, sum(ln(1+(n-df+0.5)/(df+0.5)) *
                (tf*2.2)/(tf+1.2*(0.25+0.75*dl/av))) score
            FROM postings p JOIN df USING(term) JOIN lengths USING(id)
            JOIN identity USING(id), corpus
            WHERE p.term IN ({placeholders}) AND cnj <> ?
            GROUP BY p.id ORDER BY score DESC, p.id LIMIT 40
        )
        SELECT r.id, i.cnj, b.body FROM ranked r JOIN bodies b USING(id)
        JOIN identity i USING(id) ORDER BY r.score DESC, r.id""",
        [*(term for (term,) in terms), anchor.cnj],
    ).fetchall()
    found = []
    seen = {anchor.body}
    for row in rows:
        doc = Document(*row)
        if doc.body in seen:
            continue
        found.append(doc)
        seen.add(doc.body)
        if len(found) == 3:
            return found
    msg = f"Fewer than three distinct neighbors for {anchor.id}"
    raise ValueError(msg)


def query_hits(scores: list[tuple[str, float]]) -> dict[int, bool]:
    """Measure a lexical AND on the signature, without claiming phrase matching."""
    target = {"prescricao", "intercorrente", "execucao", "fiscal"}
    return {
        k: target.issubset(word for term, _ in scores[:k] for word in term.split()) for k in WIDTHS
    }


def compare(
    con: duckdb.DuckDBPyConnection,
    row: dict[str, object],
    controls_pool: list[Document],
    background: Counter[str] | None,
) -> Comparison:
    """Compare with three nearest and three randomly chosen non-neighbors."""
    anchor = Document(
        *con.execute(
            """SELECT b.id, p.cnj, b.body FROM bodies b JOIN pointers p USING(id)
                         WHERE p.communication = ? LIMIT 1""",
            [row["communication"]],
        ).fetchone()
    )
    nearest = neighbors(con, anchor)
    excluded = {anchor.cnj, *(doc.cnj for doc in nearest)}
    eligible = [doc for doc in controls_pool if doc.cnj not in excluded]
    controls = random.Random(SEED + anchor.id).sample(eligible, 3)
    near_scores = signature(anchor, nearest, background)
    control_scores = signature(anchor, controls, background)
    analyzer = vectorizer().build_analyzer()
    local_terms = {term for doc in nearest for term in analyzer(doc.body)}
    evidence_terms = set(analyzer(str(row["excerpt"])))
    return Comparison(
        id=anchor.id,
        cnj=anchor.cnj,
        communication=str(row["communication"]),
        classification=str(row["classification"]),
        original_url=str(row["url"]),
        original_hash=str(row["hash"]),
        neighbors=[doc.id for doc in nearest],
        controls=[doc.id for doc in controls],
        neighbor_scores=near_scores,
        control_scores=control_scores,
        diagnostic_terms=[term for term, _ in near_scores[:16] if term in evidence_terms],
        neighbor_absent=sum(term not in local_terms for term, _ in near_scores[:16]),
        control_absent=sum(term not in local_terms for term, _ in control_scores[:16]),
        neighbor_query_hits=query_hits(near_scores),
        control_query_hits=query_hits(control_scores),
    )


def serialized_size(rows: object) -> int:
    """Measure a compressed JSON representation without metadata overhead."""
    return len(
        gzip.compress(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0)
    )


def run(root: Path, output: Path, *, informative: bool) -> None:
    """Run the within-anchor comparison and record the full sample."""
    started = perf_counter()
    anchors = sample(root)
    with duckdb.connect() as con:
        con.execute(f"ATTACH {sql_path(root / 'local.duckdb')} AS source (READ_ONLY)")
        con.execute("CREATE TEMP VIEW bodies AS SELECT * FROM source.bodies")
        con.execute("CREATE TEMP VIEW pointers AS SELECT * FROM source.pointers")
        prepare(con, root)
        pool = [
            Document(*row)
            for row in con.execute(
                """SELECT b.id, i.cnj, b.body FROM bodies b JOIN identity i USING(id)
                   WHERE length(b.body)>100 ORDER BY md5(b.id::VARCHAR) LIMIT 128"""
            ).fetchall()
        ]
        analyzer = vectorizer().build_analyzer()
        background = (
            Counter(term for doc in pool for term in analyzer(doc.body)) if informative else None
        )
        compared = []
        for row in anchors:
            compared.append(compare(con, row, pool, background))
            print(f"{len(compared)}/{len(anchors)}", flush=True)
        bodies = con.execute(
            "SELECT body FROM bodies WHERE id IN (SELECT unnest(?)) ORDER BY id",
            [[row.id for row in compared]],
        ).fetchall()
    task_a = [row for row in compared if row.communication in TASK_A]
    results = {
        "sample_size": len(compared),
        "prior": "128-document background" if informative else "symmetric",
        "seconds": round(perf_counter() - started, 3),
        "mean_absent_among_top16": {
            "neighbors": sum(row.neighbor_absent for row in compared) / len(compared),
            "random": sum(row.control_absent for row in compared) / len(compared),
        },
        "task_a_hits": {
            "neighbors": {k: sum(row.neighbor_query_hits[k] for row in task_a) for k in WIDTHS},
            "random": {k: sum(row.control_query_hits[k] for row in task_a) for k in WIDTHS},
        },
        "gzip_bytes": {
            "bodies": serialized_size(bodies),
            "neighbors": {
                k: serialized_size([r.neighbor_scores[:k] for r in compared]) for k in WIDTHS
            },
            "random": {
                k: serialized_size([r.control_scores[:k] for r in compared]) for k in WIDTHS
            },
        },
        "rows": [asdict(row) for row in compared],
    }
    output.write_text(
        json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--informative", action="store_true")
    args = parser.parse_args()
    run(args.root, args.output, informative=args.informative)
