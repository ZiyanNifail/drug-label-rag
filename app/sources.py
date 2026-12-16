"""openFDA drug label source (https://open.fda.gov/apis/drug/label/).

openFDA data is dedicated to the public domain under CC0 1.0 (https://open.fda.gov/license/).
No key is needed for light use; set OPENFDA_API_KEY for higher daily limits.
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterable, Iterator

import httpx

from .chunking import clean, split_text
from .pipeline import Document
from .store import Chunk

log = logging.getLogger(__name__)
BASE_URL = "https://api.fda.gov/drug/label.json"

#: label sections we index, in reading order, with human-readable names
SECTIONS: dict[str, str] = {
    "boxed_warning": "Boxed warning",
    "indications_and_usage": "Indications and usage",
    "purpose": "Purpose",
    "dosage_and_administration": "Dosage and administration",
    "dosage_forms_and_strengths": "Dosage forms and strengths",
    "contraindications": "Contraindications",
    "do_not_use": "Do not use",
    "warnings_and_cautions": "Warnings and precautions",
    "warnings": "Warnings",
    "ask_doctor": "Ask a doctor before use",
    "stop_use": "Stop use",
    "adverse_reactions": "Adverse reactions",
    "drug_interactions": "Drug interactions",
    "use_in_specific_populations": "Use in specific populations",
    "pregnancy": "Pregnancy",
    "pediatric_use": "Pediatric use",
    "geriatric_use": "Geriatric use",
    "overdosage": "Overdosage",
    "mechanism_of_action": "Mechanism of action",
    "storage_and_handling": "Storage and handling",
}

#: a starter set of widely prescribed and over-the-counter generics
DEFAULT_DRUGS = [
    "metformin", "atorvastatin", "simvastatin", "rosuvastatin", "lisinopril", "amlodipine", "losartan",
    "hydrochlorothiazide", "metoprolol", "levothyroxine", "omeprazole", "pantoprazole", "esomeprazole",
    "sertraline", "fluoxetine", "escitalopram", "bupropion", "gabapentin", "prednisone", "albuterol",
    "montelukast", "cetirizine", "loratadine", "ibuprofen", "naproxen", "acetaminophen", "aspirin",
    "amoxicillin", "azithromycin", "ciprofloxacin", "doxycycline", "warfarin", "apixaban", "clopidogrel",
    "insulin glargine", "empagliflozin", "sitagliptin", "semaglutide", "tamsulosin", "finasteride",
]


def _first(value) -> str:
    if isinstance(value, list):
        return value[0] if value else ""
    return value or ""


def label_to_document(label: dict) -> Document | None:
    openfda = label.get("openfda", {})
    generic = _first(openfda.get("generic_name")).lower()
    brand = _first(openfda.get("brand_name"))
    set_id = label.get("set_id") or label.get("id")
    if not set_id or not generic:
        return None
    sections = {key: clean("\n\n".join(label[key])) for key in SECTIONS if label.get(key)}
    if not sections:
        return None
    title = f"{brand} ({generic})" if brand and brand.lower() != generic else generic.title()
    return Document(
        id=set_id,
        title=title,
        url=f"https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={set_id}",
        text="",
        metadata={
            "drug": generic,
            "brand": brand,
            "manufacturer": _first(openfda.get("manufacturer_name")),
            "effective_time": label.get("effective_time", ""),
            "sections": sections,
        },
    )


def fetch_labels(drugs: Iterable[str], client: httpx.Client | None = None,
                 per_drug: int = 1, pause: float = 0.3) -> Iterator[Document]:
    """Fetch the most recent label(s) for each generic name."""
    client = client or httpx.Client(timeout=30, headers={"User-Agent": "drug-label-rag/1.0"})
    api_key = os.getenv("OPENFDA_API_KEY")
    for drug in drugs:
        params = {"search": f'openfda.generic_name:"{drug}"', "limit": per_drug, "sort": "effective_time:desc"}
        if api_key:
            params["api_key"] = api_key
        resp = client.get(BASE_URL, params=params)
        if resp.status_code == 404:  # openFDA answers 404 when nothing matches
            log.warning("no label found for %s", drug)
            continue
        resp.raise_for_status()
        for label in resp.json().get("results", []):
            doc = label_to_document(label)
            if doc:
                yield doc
        time.sleep(pause)


def chunk_label(doc: Document) -> list[Chunk]:
    """Section-aware chunking: never mixes sections, and prefixes each chunk with drug + section
    so the embedding knows what the passage is about (a 'contextual chunk header')."""
    meta = doc.metadata
    chunks: list[Chunk] = []
    for key, text in meta["sections"].items():
        section = SECTIONS[key]
        for i, piece in enumerate(split_text(text, max_chars=1100, overlap=120)):
            chunks.append(Chunk(
                id=f"{doc.id}:{key}:{i}",
                text=f"{doc.title} | {section}\n{piece}",
                metadata={"title": doc.title, "url": doc.url, "drug": meta["drug"], "brand": meta["brand"],
                          "manufacturer": meta["manufacturer"], "section": section,
                          "effective_time": meta["effective_time"]},
            ))
    return chunks
