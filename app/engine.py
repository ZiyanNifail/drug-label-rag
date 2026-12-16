"""Drug-label RAG engine: detects which drugs a question is about and filters retrieval to them."""
from __future__ import annotations

import re
import time
from functools import lru_cache

from .config import get_settings
from .embeddings import build_embedder
from .llm import build_llm
from .rag import RagEngine
from .store import Hit, build_store


class DrugLabelEngine(RagEngine):
    card_fields = ("title", "url", "section", "drug", "manufacturer", "effective_time")
    persona = (
        "You are MedLabel, an assistant that explains official FDA drug labeling in plain English "
        "for pharmacists, clinicians and informed patients. Keep the label's exact doses and warnings. "
        "End every answer with one line: 'Not medical advice: confirm with a pharmacist or doctor.'"
    )
    _drug_cache: tuple[float, list[str]] = (0.0, [])

    def known_drugs(self) -> list[str]:
        ts, drugs = self._drug_cache
        if time.time() - ts > 600 or not drugs:
            drugs = self.store.distinct("drug")
            self._drug_cache = (time.time(), drugs)
        return drugs

    def detect_drugs(self, question: str) -> list[str]:
        """Match a drug by its full generic name or its base name ("metformin hydrochloride" -> "metformin")."""
        q = question.lower()
        found = []
        for drug in self.known_drugs():
            base = drug.split()[0]
            term = base if len(base) >= 5 else drug
            if re.search(rf"\b{re.escape(term)}\b", q):
                found.append(drug)
        return found

    def retrieve(self, question: str, filters: dict | None = None) -> list[Hit]:
        filters = dict(filters or {})
        vector = self.embedder.embed_query(question)
        drugs = [filters.pop("drug")] if filters.get("drug") else self.detect_drugs(question)
        if not drugs:
            return self.store.search(vector, self.top_k, filters)
        # One query per mentioned drug, so "X with Y" interaction questions see both labels.
        per_drug = max(2, self.top_k // len(drugs))
        hits: list[Hit] = []
        for drug in drugs[:4]:
            hits.extend(self.store.search(vector, per_drug, {**filters, "drug": drug}))
        return sorted(hits, key=lambda h: h.score, reverse=True)[: self.top_k + 2]


@lru_cache
def get_engine() -> DrugLabelEngine:
    s = get_settings()
    return DrugLabelEngine(build_embedder(s), build_store(s, ("drug", "section")), build_llm(s), s.top_k)
