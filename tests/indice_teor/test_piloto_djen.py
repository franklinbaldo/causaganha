from datetime import date
from pathlib import Path

import duckdb
import pytest

from causaganha.indice_teor.extracao import LEI, macros
from causaganha.indice_teor.piloto_djen import (
    Outcome,
    annual_slice,
    classify,
    clean,
    export,
    search,
)


def test_clean_preserves_order_and_word_boundary() -> None:
    assert clean("prescrição<br>intercorrente&nbsp; agora") == "prescrição intercorrente agora"


def test_disposition_takes_precedence_over_citation() -> None:
    body = "O precedente diz reconheço a prescrição intercorrente. Ante o exposto, rejeito a prescrição intercorrente."
    assert classify(body)[0] == Outcome.REJECTED


def test_view_excludes_a_decision_on_prescription() -> None:
    assert (
        classify("Intime-se a exequente para se manifestar sobre a prescrição intercorrente.")[0]
        == Outcome.NOTICE
    )
    assert classify("A parte alegou prescrição intercorrente.")[0] == Outcome.UNCLEAR


def test_same_document_preserves_first_and_third_provisions() -> None:
    body = "Art. 487, I, do CPC. Fundamentação diversa. Art. 487, III, do CPC."
    with duckdb.connect() as con:
        macros(con)
        rows = con.execute(
            "SELECT cit_lei(raw) FROM (SELECT unnest(regexp_extract_all(?, ?)) AS raw)",
            [body, "(?i)" + LEI],
        ).fetchall()
    assert rows == [("CPC|487|I",), ("CPC|487|III",)]


def test_phrase_requires_order_and_adjacency_and_returns_all_pointers(tmp_path: Path) -> None:
    with duckdb.connect() as con:
        con.execute("""CREATE TABLE postings AS SELECT * FROM (VALUES
            ('prescricao', 1, 1, [2]), ('intercorrente', 1, 1, [3]),
            ('prescricao', 2, 1, [3]), ('intercorrente', 2, 1, [2]),
            ('prescricao', 3, 1, [1]), ('intercorrente', 3, 1, [3])
            ) AS p(term,id,tf,positions)""")
        con.execute("""CREATE TABLE lengths AS SELECT id, 3 AS dl FROM range(1,4) t(id)""")
        con.execute("""CREATE TABLE pointers AS SELECT id, '123' cnj, DATE '2026-11-03' date,
            'TJRO' court, 'Sentença' kind, 'Execução' AS class, 'https://example.org' url,
            n::VARCHAR communication, 'hash' hash FROM (VALUES (1,1),(1,2),(2,3),(3,4)) t(id,n)""")
        for table in ("postings", "lengths", "pointers"):
            export(con, f"SELECT * FROM {table}", tmp_path / f"{table}.parquet")
        result = search(
            con,
            tmp_path.as_posix(),
            [(tmp_path / "postings.parquet").as_posix()],
            '"prescrição intercorrente"',
            limit=20,
            offset=0,
            start="2026-11-01",
            end="2026-11-30",
            court=None,
            kind=None,
        )
    assert [row["id"] for row in result] == [1]
    assert len(result[0]["pointers"]) == 2


def test_annual_slice_reuses_parquet_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    communications = tmp_path / "comunicacoes.parquet"
    bodies = tmp_path / "textos.parquet"
    output = tmp_path / "novembro.parquet"
    with duckdb.connect() as con:
        export(
            con,
            """SELECT id, '00289809420078220010' numero_processo,
             d data_disponibilizacao, 'TJRO' nome_orgao, 'Sentença' tipo_documento, 1 texto_id
             FROM (VALUES (1, DATE '2026-11-12'), (2, DATE '2026-10-30')) src(id,d)""",
            communications,
        )
        export(con, "SELECT 1 id, 'teor' texto", bodies)
    monkeypatch.setattr(
        "causaganha.indice_teor.construir.baixar_fontes",
        lambda *_: ([], [(2026, communications, bodies)]),
    )
    annual_slice(tmp_path, date(2026, 11, 1), date(2026, 11, 30), output)
    with duckdb.connect() as con:
        assert con.execute("SELECT id, texto FROM read_parquet(?)", [str(output)]).fetchall() == [
            (1, "teor")
        ]
