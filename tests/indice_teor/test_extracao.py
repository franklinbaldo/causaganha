"""Normalização e peso das citações do índice de teor (#1733)."""

from __future__ import annotations

import duckdb
import pytest

from causaganha.indice_teor.extracao import (
    montar_citacoes,
    norm_lei,
    norm_prec,
    norm_sumtema,
    ocorrencia,
)


@pytest.mark.parametrize(
    ("bruto", "esperado"),
    [
        ("art. 6º, XIV, da Lei nº 7.713/88", "LEI 7.713/1988|6|XIV"),
        ("artigo 46 da Lei 9.099/95", "LEI 9.099/1995|46|"),
        ("art. 85, § 11, do CPC", "CPC|85|§ 11"),
        ("art. 85, §2º, do CPC", "CPC|85|§ 2"),
        ("art. 30 da Lei n. 9.250/1995", "LEI 9.250/1995|30|"),
        ("art. 157, I, da Constituição Federal", "CF|157|I"),
        ("art. 20 da Lei Complementar nº 432/2008", "LC 432/2008|20|"),
    ],
)
def test_norm_lei(bruto: str, esperado: str) -> None:
    assert norm_lei(bruto) == esperado


@pytest.mark.parametrize(
    ("bruto", "esperado"),
    [
        ("REsp 1.878.849/TO", "RESP 1878849/TO"),
        ("AgInt no AREsp 1520449/SP", "AGINT NO ARESP 1520449/SP"),
        ("REsp N.º 1499938", "RESP 1499938"),
        ("7004456-23.2021.822.0009", "7004456-23.2021.8.22.0009"),
    ],
)
def test_norm_prec(bruto: str, esperado: str) -> None:
    assert norm_prec(bruto) == esperado


def test_norm_prec_ignora_o_proprio_processo() -> None:
    assert norm_prec("7004456-23.2021.8.22.0009", "70044562320218220009") is None


@pytest.mark.parametrize(
    ("bruto", "esperado"),
    [
        ("Súmula 598/STJ", "SÚMULA 598/STJ"),
        ("Súmula n. 447 do STJ", "SÚMULA 447/STJ"),
        ("Tema Repetitivo 1.037", "TEMA 1.037"),
        ("Súmula Vinculante 13", "SÚMULA VINCULANTE 13"),
        ("Tema 1.037 do STJ", "TEMA 1.037/STJ"),
        ("Tema 1.037 do STF", "TEMA 1.037/STF"),
    ],
)
def test_norm_sumtema(bruto: str, esperado: str) -> None:
    assert norm_sumtema(bruto) == esperado


def test_cnj_em_contexto_de_origem_nao_vale_como_precedente() -> None:
    r = ocorrencia("precedente", "Processo de origem nº 7004456-23.2021.8.22.0009", "")
    assert r is not None
    assert r.endswith("|0")


def test_cnj_citado_como_acordao_vale() -> None:
    trecho = "conforme decidiu este Tribunal na Apelação Cível n. 7004456-23.2021.8.22.0009"
    r = ocorrencia("precedente", trecho, "")
    assert r is not None
    assert r.endswith("|1")


def test_peso_da_secao_curada_e_da_fundamentacao() -> None:
    con = duckdb.connect()
    con.execute("CREATE TABLE docs (id VARCHAR, nr_processo VARCHAR, texto VARCHAR)")
    con.executemany(
        "INSERT INTO docs VALUES (?, ?, ?)",
        [
            ("a", "1", "A isenção do art. 6º, XIV, da Lei 7.713/1988 depende de laudo."),
            (
                "b",
                "2",
                "Ementa ... Dispositivos relevantes citados: Lei nº 7.713/1988, "
                "art. 6º, XIV, da Lei 7.713/1988.",
            ),
        ],
    )
    assert montar_citacoes(con) >= 2
    pesos = dict(
        con.execute(
            "SELECT id, peso FROM cit WHERE alvo = 'LEI 7.713/1988' AND artigo = '6'"
        ).fetchall()
    )
    assert float(pesos["a"]) == 1.0
    assert float(pesos["b"]) == 3.0
