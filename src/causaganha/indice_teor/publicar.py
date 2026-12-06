"""Compacta o índice e o publica no Internet Archive (item ``causaganha-indice-tjro``).

O arquivo tem vários GB: a compressão (zstd, multithread) e o envio são em
streaming, sem carregar o arquivo na memória (o ``_put_object`` do tjro_juris lê
o arquivo inteiro, o que serve para Parquets mensais, não para isto).
"""

from __future__ import annotations

import datetime as dt
import json
from typing import TYPE_CHECKING

import httpx
import structlog
import zstandard
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from causaganha.pipeline import ia_s3


if TYPE_CHECKING:
    from pathlib import Path


log = structlog.get_logger()

ITEM = "causaganha-indice-tjro"
ARQUIVO_INDICE = "indice-tjro.duckdb.zst"
ARQUIVO_MANIFESTO = "manifesto.json"
_METADADOS = {
    "mediatype": "data",
    "subject": "TJRO; jurisprudência; DJEN; índice; citações; CausaGanha",
    "description": (
        "Índice de teor do TJRO (JURIS + DJEN) em DuckDB: texto, índice BM25, etiquetas "
        "(assunto TPU, verbetes de ementa, tese, resultado) e grafo de citações com peso. "
        "Gerado pelo CausaGanha a partir dos itens tjro-juris-* e djen-tjro-*."
    ),
}
_RETENTAVEL = {429, 500, 502, 503, 504}


def comprimir(origem: Path, destino: Path, nivel: int = 6) -> Path:
    """Comprime `origem` em zstd multithread, em streaming."""
    cctx = zstandard.ZstdCompressor(level=nivel, threads=-1)
    with origem.open("rb") as entrada, destino.open("wb") as saida:
        cctx.copy_stream(entrada, saida, read_size=1 << 24, write_size=1 << 24)
    log.info(
        "indice_teor_comprimido", bytes_origem=origem.stat().st_size, bytes=destino.stat().st_size
    )
    return destino


def _retentavel(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in _RETENTAVEL
    return isinstance(exc, httpx.RequestError)


@retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=2, min=5, max=120),
    retry=retry_if_exception(_retentavel),
    reraise=True,
)
def enviar(
    arquivo: Path, nome_remoto: str, item: str = ITEM, *, metadata: dict[str, str] | None = None
) -> None:
    """PUT S3 do arquivo no item, em streaming (Content-Length pelo tamanho do arquivo)."""
    auth = ia_s3.get_ia_s3_auth()
    if not auth:
        msg = "Sem credenciais do IA (IAS3_ACCESS_KEY / IAS3_SECRET_KEY)"
        raise RuntimeError(msg)
    headers = {
        "Authorization": auth,
        "Content-Type": "application/octet-stream",
        "Content-Length": str(arquivo.stat().st_size),
        "x-archive-auto-make-bucket": "1",
        "x-archive-keep-old-version": "0",
        **{f"x-archive-meta-{k}": ia_s3.meta_value(v) for k, v in (metadata or _METADADOS).items()},
    }
    with arquivo.open("rb") as f:
        resp = httpx.put(
            f"https://s3.us.archive.org/{item}/{nome_remoto}",
            content=f,
            headers=headers,
            timeout=httpx.Timeout(60, write=None, read=600),
        )
    resp.raise_for_status()
    log.info("indice_teor_enviado", item=item, arquivo=nome_remoto, bytes=arquivo.stat().st_size)


def publicar(indice: Path, manifesto: dict, pasta: Path) -> dict:
    """Comprime o índice, envia índice e manifesto; devolve o manifesto publicado."""
    zst = comprimir(indice, pasta / ARQUIVO_INDICE)
    manifesto = {
        **manifesto,
        "gerado_em": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "arquivo": ARQUIVO_INDICE,
        "bytes_comprimido": zst.stat().st_size,
        "url": f"https://archive.org/download/{ITEM}/{ARQUIVO_INDICE}",
    }
    enviar(zst, ARQUIVO_INDICE)
    arq_manifesto = pasta / ARQUIVO_MANIFESTO
    arq_manifesto.write_text(json.dumps(manifesto, ensure_ascii=False, indent=2), encoding="utf-8")
    enviar(arq_manifesto, ARQUIVO_MANIFESTO)
    return manifesto
