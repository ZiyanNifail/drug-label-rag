"""Ingestion command: `python -m app.ingest [--drugs metformin,ibuprofen]`."""
from __future__ import annotations

import argparse
import logging

import httpx

from .config import get_settings
from .embeddings import Embedder, build_embedder
from .pipeline import run_ingest
from .sources import DRUGS, chunk_label, fetch_labels, openfda_client
from .store import PgStore, Store

log = logging.getLogger("app.ingest")


def update(drugs: list[str], client: httpx.Client, embedder: Embedder, store: Store, *, full: bool) -> dict:
    """Index one label per drug. A `full` run also removes drugs that are no longer in the built-in list."""
    docs = list(fetch_labels(drugs, client))
    missing = sorted(set(drugs) - {doc.id for doc in docs})
    stats = run_ingest(docs, chunk_label, embedder, store, prune=full and not missing)
    if missing:
        raise SystemExit(f"openFDA has no usable label for: {', '.join(missing)}. The other labels were saved, and "
                         "nothing was removed.")
    return stats


def setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for name in ("httpx", "httpcore"):  # they log full request addresses, which can hold keys and account ids
        logging.getLogger(name).setLevel(logging.WARNING)


def main() -> None:
    parser = argparse.ArgumentParser(description="Index FDA drug labels.")
    parser.add_argument("--drugs", help=f"comma-separated generic names (default: the built-in list of {len(DRUGS)})")
    args = parser.parse_args()
    setup_logging()
    chosen = [d.strip().lower() for d in (args.drugs or "").split(",") if d.strip()]
    s = get_settings()
    with openfda_client() as client, PgStore(s.database_url, "drug_label_chunks") as store:
        stats = update(chosen or list(DRUGS), client, build_embedder(s), store, full=not chosen)
    log.info("done: %s", stats)


if __name__ == "__main__":
    main()
