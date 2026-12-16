import json

import httpx
from fastapi.testclient import TestClient

from app import engine as engine_mod
from app.embeddings import HashEmbedder
from app.llm import EchoLLM
from app.pipeline import run_ingest
from app.sources import chunk_label, fetch_labels, label_to_document
from app.store import MemoryStore

LABELS = {
    "metformin": {
        "set_id": "set-metformin", "effective_time": "20240115",
        "openfda": {"generic_name": ["METFORMIN HYDROCHLORIDE"], "brand_name": ["Glucophage"],
                    "manufacturer_name": ["Example Pharma"]},
        "boxed_warning": ["WARNING: LACTIC ACIDOSIS. Postmarketing cases of metformin-associated lactic acidosis "
                          "have resulted in death, hypothermia, hypotension, and resistant bradyarrhythmias."],
        "indications_and_usage": ["Metformin is indicated as an adjunct to diet and exercise to improve "
                                  "glycemic control in adults and pediatric patients 10 years and older with "
                                  "type 2 diabetes mellitus."],
        "contraindications": ["Severe renal impairment (eGFR below 30 mL/min/1.73 m2)."],
    },
    "ibuprofen": {
        "set_id": "set-ibuprofen", "effective_time": "20231001",
        "openfda": {"generic_name": ["IBUPROFEN"], "brand_name": ["Advil"], "manufacturer_name": ["Example OTC"]},
        "purpose": ["Pain reliever/fever reducer"],
        "warnings": ["Stomach bleeding warning: This product contains an NSAID, which may cause severe stomach "
                     "bleeding. The chance is higher if you take a blood thinning (anticoagulant) or steroid drug."],
    },
}


def mock_openfda(request: httpx.Request) -> httpx.Response:
    search = request.url.params["search"]
    for name, label in LABELS.items():
        if name in search:
            return httpx.Response(200, json={"meta": {}, "results": [label]})
    return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})


def test_label_to_document_extracts_sections():
    doc = label_to_document(LABELS["metformin"])
    assert doc.title == "Glucophage (metformin hydrochloride)"
    assert set(doc.metadata["sections"]) == {"boxed_warning", "indications_and_usage", "contraindications"}
    assert "setid=set-metformin" in doc.url


def test_chunks_carry_section_header_and_metadata():
    chunks = chunk_label(label_to_document(LABELS["metformin"]))
    boxed = next(c for c in chunks if c.metadata["section"] == "Boxed warning")
    assert boxed.text.startswith("Glucophage (metformin hydrochloride) | Boxed warning")
    assert boxed.id == "set-metformin:boxed_warning:0"


def test_fetch_skips_missing_drugs():
    client = httpx.Client(transport=httpx.MockTransport(mock_openfda))
    docs = list(fetch_labels(["metformin", "unknownium", "ibuprofen"], client=client, pause=0))
    assert [d.metadata["drug"] for d in docs] == ["metformin hydrochloride", "ibuprofen"]


def build_engine():
    store = MemoryStore()
    client = httpx.Client(transport=httpx.MockTransport(mock_openfda))
    stats = run_ingest(fetch_labels(LABELS, client=client, pause=0), chunk_label, HashEmbedder(256), store)
    assert stats["documents"] == 2
    return engine_mod.DrugLabelEngine(HashEmbedder(256), store, EchoLLM(), top_k=4)


def test_engine_filters_to_mentioned_drug():
    eng = build_engine()
    hits = eng.retrieve("Does ibuprofen cause stomach bleeding?")
    assert hits and {h.chunk.metadata["drug"] for h in hits} == {"ibuprofen"}
    both = eng.retrieve("Can I take ibuprofen and metformin together?")
    assert {h.chunk.metadata["drug"] for h in both} == {"ibuprofen", "metformin hydrochloride"}


def test_api_answer_and_stream(monkeypatch):
    eng = build_engine()
    monkeypatch.setattr(engine_mod, "get_engine", lambda: eng)
    from app import main

    monkeypatch.setattr(main, "get_engine", lambda: eng)
    client = TestClient(main.app)
    assert client.get("/health").json() == {"status": "ok"}
    assert "MedLabel RAG" in client.get("/").text
    data = client.post("/api/ask", json={"question": "What is the boxed warning for metformin hydrochloride?"}).json()
    assert data["sources"][0]["drug"] == "metformin hydrochloride"
    assert "[1]" in data["answer"]
    with client.stream("POST", "/api/ask/stream", json={"question": "ibuprofen bleeding"}) as resp:
        events = [json.loads(line[6:]) for line in resp.iter_lines() if line.startswith("data: ")]
    assert events[0]["type"] == "sources" and events[-1]["type"] == "done"
