"""indice-teor — monta e publica o índice de teor do TJRO (JURIS + DJEN).

    uv run indice-teor construir --pasta /mnt/indice                    # monta
    uv run indice-teor construir --pasta /mnt/indice --publicar         # monta e publica no IA

Publica em https://archive.org/details/causaganha-indice-tjro o arquivo
``indice-tjro.duckdb.zst`` e o ``manifesto.json`` (anos, contagens, versão do
DuckDB). Ver #1733.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from causaganha.indice_teor.construir import construir as _construir
from causaganha.indice_teor.publicar import publicar as _publicar


app = App(name="indice-teor", help="Índice de teor do TJRO (JURIS + DJEN): montagem e publicação.")


@app.command
def construir(
    *,
    pasta: Path = Path("data/indice-teor"),
    anos_juris: Annotated[list[int] | None, Parameter(consume_multiple=True)] = None,
    anos_djen: Annotated[list[int] | None, Parameter(consume_multiple=True)] = None,
    publicar: bool = False,
) -> int:
    """Baixa as fontes, monta o índice e, com --publicar, envia ao Internet Archive.

    Parameters
    ----------
    pasta
        diretório de trabalho (fontes, índice, arquivos temporários); precisa de
        dezenas de GB livres para os anos recentes do DJEN.
    anos_juris
        anos do JURIS (padrão: os três últimos).
    anos_djen
        anos do DJEN do TJRO (padrão: o corrente e o anterior).
    publicar
        comprime e envia ao item causaganha-indice-tjro (credenciais IAS3_*).
    """
    hoje = dt.datetime.now(dt.UTC).year
    pasta.mkdir(parents=True, exist_ok=True)
    indice = pasta / "indice-tjro.duckdb"
    manifesto = _construir(
        pasta,
        indice,
        anos_juris or [hoje - 2, hoje - 1, hoje],
        anos_djen or [hoje - 1, hoje],
    )
    if publicar:
        manifesto = _publicar(indice, manifesto, pasta)
    print(json.dumps(manifesto, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    app()
