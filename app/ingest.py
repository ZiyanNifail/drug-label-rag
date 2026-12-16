"""Ingestion CLI: `python -m app.ingest [--drugs metformin,ibuprofen]`."""
from __future__ import annotations

import argparse
import logging

from .config import get_settings
from .embeddings import build_embedder
from .pipeline import run_ingest
from .sources import DEFAULT_DRUGS, chunk_label, fetch_labels
from .store import build_store


def main() -> None:
    parser = argparse.ArgumentParser(description="Index FDA drug labels into the vector store.")
    parser.add_argument("--drugs", help="comma-separated generic names (default: built-in list of 40)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    drugs = [d.strip().lower() for d in args.drugs.split(",")] if args.drugs else DEFAULT_DRUGS
    s = get_settings()
    stats = run_ingest(fetch_labels(drugs), chunk_label, build_embedder(s), build_store(s, ("drug", "section")))
    logging.info("done: %s", stats)


if __name__ == "__main__":
    main()
