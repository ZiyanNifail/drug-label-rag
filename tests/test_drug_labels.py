"""Tests for the openFDA source and the ingestion command. The label texts are shortened from real openFDA records."""
import logging
import re

import httpx
import pytest

from app import ingest
from app.embeddings import HashEmbedder
from app.http import request_with_retry
from app.sources import DRUGS, SECTIONS, chunk_label, fetch_labels, label_to_document, openfda_client
from app.store import MemoryStore


def label(set_id, generic, brand, date, substances, route="ORAL", **sections):
    return {"set_id": set_id, "effective_time": date,
            "openfda": {"generic_name": [generic], "brand_name": [brand], "manufacturer_name": ["Example Pharma"],
                        "substance_name": substances, "route": [route]},
            **{key: [text] for key, text in sections.items()}}


METFORMIN = label(
    "set-metformin", "METFORMIN HYDROCHLORIDE", "Metformin Hydrochloride", "20261217", ["METFORMIN HYDROCHLORIDE"],
    boxed_warning="WARNING: LACTIC ACIDOSIS Postmarketing cases of metformin-associated lactic acidosis have resulted in "
                  "death, hypothermia, hypotension, and resistant bradyarrhythmias.",
    indications_and_usage="Metformin hydrochloride tablets are indicated as an adjunct to diet and exercise.",
    contraindications="Severe renal impairment (eGFR below 30 mL/min/1.73 m2).")
JANUMET = label("set-janumet", "SITAGLIPTIN AND METFORMIN HYDROCHLORIDE", "JANUMET", "20261220",
                ["METFORMIN HYDROCHLORIDE", "SITAGLIPTIN PHOSPHATE"], indications_and_usage="Adjunct to diet and exercise.")
IBUPROFEN = label(
    "set-ibuprofen", "IBUPROFEN", "Ibuprofen", "20261216", ["IBUPROFEN"],
    active_ingredient="Active ingredient (in each tablet) Ibuprofen USP, 200 mg (NSAID)*",
    indications_and_usage="Uses temporarily relieves minor aches and pains due to: headache toothache backache",
    warnings="Warnings Stomach bleeding warning: This product contains an NSAID, which may cause severe stomach bleeding. "
             "The chance is higher if you take a blood thinning (anticoagulant) or steroid drug. "
             "Ask a doctor or pharmacist before use if you are taking aspirin for heart attack or stroke. "
             "When using this product take with food or milk if stomach upset occurs "
             "If pregnant or breast-feeding, ask a health professional before use. "
             "Keep out of reach of children. In case of overdose, get medical help right away.",
    ask_doctor_or_pharmacist="Ask a doctor or pharmacist before use if you are taking aspirin for heart attack or stroke.",
    when_using="When using this product take with food or milk if stomach upset occurs",
    pregnancy_or_breast_feeding="If pregnant or breast-feeding, ask a health professional before use.",
    keep_out_of_reach_of_children="Keep out of reach of children. In case of overdose, get medical help right away.")


class OpenFda:
    """Answers label searches as openFDA does: exact names or a phrase, newest first, 404 when nothing matches."""

    def __init__(self, *labels, status=None):
        self.labels, self.status, self.requests = labels, status, []

    def __call__(self, request):
        self.requests.append(request)
        if self.status:
            return httpx.Response(self.status, json={"error": {"code": "SERVER_ERROR"}})
        params = request.url.params
        exact, terms = ".exact:" in params["search"], re.findall(r'"([^"]+)"', params["search"])
        found = [x for x in self.labels for name in x["openfda"]["generic_name"]
                 if (name in terms if exact else any(t.upper() in name for t in terms))]
        found.sort(key=lambda x: x["effective_time"], reverse=True)
        if not found:
            return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "No matches found!"}})
        return httpx.Response(200, json={"results": found[:int(params["limit"])]})


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setitem(request_with_retry.__kwdefaults__, "sleep", lambda seconds: None)


def fetch(drugs, *labels):
    with httpx.Client(transport=httpx.MockTransport(OpenFda(*labels))) as client:
        return list(fetch_labels(drugs, client))


def chosen(drug, *labels):
    [doc] = fetch([drug], *labels)
    return doc.url.rsplit("=", 1)[1]


# --- choosing a label ------------------------------------------------------------------------
def test_the_plain_label_wins_over_a_newer_combination():
    assert chosen("metformin", JANUMET, METFORMIN) == "set-metformin"


def test_a_label_named_differently_is_found_by_phrase_and_single_ingredients_come_first():
    er = label("set-er", "METFORMIN ER 500 MG", "Metformin ER", "20250101", ["METFORMIN HYDROCHLORIDE"], indications_and_usage="x")
    assert chosen("metformin", JANUMET, er) == "set-er"


def test_a_drug_sold_only_in_combinations_is_indexed_and_logged(caplog):
    with caplog.at_level(logging.WARNING):
        assert chosen("metformin", JANUMET) == "set-janumet"
    assert "no single-ingredient label for metformin" in caplog.text


def test_the_usual_form_wins_over_a_newer_unusual_one():
    def cipro(set_id, date, route):
        return label(set_id, "CIPROFLOXACIN HYDROCHLORIDE", "Ciprofloxacin", date, ["CIPROFLOXACIN HYDROCHLORIDE"], route,
                     indications_and_usage="x")
    assert chosen("ciprofloxacin", cipro("eye-drops", "20261215", "OPHTHALMIC"), cipro("tablets", "20261213", "ORAL"),
                  cipro("older-tablets", "20261209", "ORAL")) == "tablets"


def test_a_label_under_the_drugs_own_name_wins_unless_it_is_over_a_year_older():
    def paracetamol(set_id, brand, date):
        return label(set_id, "ACETAMINOPHEN", brand, date, ["ACETAMINOPHEN"], indications_and_usage="x")
    children = paracetamol("children", "Childrens Pain and Fever", "20261217")
    assert chosen("acetaminophen", children, paracetamol("caplets", "Acetaminophen", "20261216")) == "caplets"
    assert chosen("acetaminophen", children, paracetamol("old", "Acetaminophen", "20240523")) == "children"


def test_a_label_that_is_only_a_package_picture_is_not_used():
    empty = label("set-empty", "METFORMIN HYDROCHLORIDE", "Metformin", "20261222", ["METFORMIN HYDROCHLORIDE"],
                  package_label_principal_display_panel="NDC 70771-1972-3 in bottles of 30 tablets")
    assert chosen("metformin", empty, METFORMIN) == "set-metformin"


def test_a_server_error_stops_the_run():
    with httpx.Client(transport=httpx.MockTransport(OpenFda(status=500))) as client:
        with pytest.raises(RuntimeError, match="HTTP 500"):
            list(fetch_labels(["metformin"], client))


# --- documents and chunks --------------------------------------------------------------------
def test_a_document_is_filed_under_the_name_people_know():
    doc = label_to_document("metformin", METFORMIN)
    assert (doc.id, doc.metadata["drug"], doc.title) == ("metformin", "metformin", "Metformin Hydrochloride")
    assert "glucophage" in doc.metadata["aliases"]
    assert doc.url == "https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid=set-metformin"


@pytest.mark.parametrize("brand, generic, title", [
    ("ELIQUIS", "APIXABAN", "Eliquis (apixaban)"),
    ("METOPROLOL TARTRATE", "METOPROLOL", "Metoprolol Tartrate"),
    ("Escitalopram", "ESCITALOPRAM OXALATE", "Escitalopram (escitalopram oxalate)"),
    ("", "WARFARIN SODIUM", "Warfarin Sodium"),
])
def test_titles_keep_the_full_generic_name(brand, generic, title):
    assert label_to_document("x", label("s", generic, brand, "20260101", ["X"], purpose="y")).title == title


def test_chunks_carry_a_header_line_and_metadata():
    chunk = next(c for c in chunk_label(label_to_document("metformin", METFORMIN)) if c.metadata["section"] == "Boxed warning")
    assert chunk.id == "metformin:boxed_warning:0"
    assert chunk.text.startswith("Metformin Hydrochloride | Boxed warning\nWARNING: LACTIC ACIDOSIS")
    assert chunk.metadata == {
        "title": "Metformin Hydrochloride", "url": "https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid=set-metformin",
        "drug": "metformin", "aliases": ["glucophage", "fortamet", "glumetza", "riomet"], "section": "Boxed warning",
        "manufacturer": "Example Pharma", "effective_time": "20261217"}


def test_over_the_counter_sections_are_indexed_once_each():
    chunks = chunk_label(label_to_document("ibuprofen", IBUPROFEN))
    sections = [c.metadata["section"] for c in chunks]
    assert sections == [name for name in SECTIONS.values() if name in sections]
    assert {"Active ingredient", "Ask a doctor or pharmacist before use", "When using this product",
            "Pregnancy or breast-feeding", "Keep out of reach of children"} <= set(sections)
    # openFDA repeats those sections inside "warnings". The passage stays under its own name only.
    warnings = next(c.text for c in chunks if c.metadata["section"] == "Warnings")
    assert "blood thinning" in warnings and "breast-feeding" not in warnings and "food or milk" not in warnings
    assert sum("breast-feeding, ask a health professional" in c.text for c in chunks) == 1


def test_bullets_from_symbol_fonts_become_bullets_every_browser_can_show():
    doc = label_to_document("naproxen", label("s", "NAPROXEN SODIUM", "", "20261214", ["NAPROXEN SODIUM"],
                                              when_using="When using this product \uf06e take with food or milk"))
    assert doc.metadata["sections"]["when_using"] == "When using this product ■ take with food or milk"


def test_every_passage_of_an_over_the_counter_label_carries_the_strength():
    tablets = label("s", "ASPIRIN", "Aspirin", "20261211", ["ASPIRIN"], active_ingredient="Active ingredient (in each tablet) Aspirin 325 mg",
                    dosage_and_administration="Take 1 or 2 tablets every 4 hours.")
    chunks = chunk_label(label_to_document("aspirin", tablets))
    assert len(chunks) == 2 and all("Aspirin 325 mg" in c.metadata["strength"] for c in chunks)
    plain = label("s", "ASPIRIN", "Aspirin", "20261211", ["ASPIRIN"], warnings="Ask a doctor.")
    assert "strength" not in chunk_label(label_to_document("aspirin", plain))[0].metadata


@pytest.mark.parametrize("kind, indexed", [("HUMAN OTC DRUG", True), ("HUMAN PRESCRIPTION DRUG", False)])
def test_unclassified_warnings_are_indexed_for_over_the_counter_labels_only(kind, indexed):
    aspirin = label("s", "ASPIRIN", "Aspirin", "20261211", ["ASPIRIN"], warnings="Reye's syndrome: children should not use this.",
                    spl_unclassified_section="Stomach bleeding warning: this product may cause severe stomach bleeding.")
    aspirin["openfda"]["product_type"] = [kind]
    assert any("severe stomach bleeding" in c.text for c in chunk_label(label_to_document("aspirin", aspirin))) == indexed


def test_a_parent_section_with_nothing_of_its_own_is_dropped():
    doc = label_to_document("x", label("s", "X", "X", "20260101", ["X"], warnings="Warnings Do not use if allergic.",
                                       do_not_use="Do not use if allergic."))
    assert list(doc.metadata["sections"]) == ["do_not_use"]


def test_sections_with_the_same_text_are_not_both_dropped():
    doc = label_to_document("x", label("s", "X", "X", "20260101", ["X"], warnings="Same text.", do_not_use="Same text."))
    assert len(chunk_label(doc)) == 2


# --- drug names ------------------------------------------------------------------------------
def test_other_names_are_plain_words_and_point_to_one_drug():
    names = [name for drug, aliases in DRUGS.items() for name in (drug, *aliases)]
    assert len(DRUGS) == 40 and len(names) == len(set(names))
    assert all(re.fullmatch(r"[a-z0-9]+( [a-z0-9]+)*", name) and len(name) > 3 for name in names)
    assert {"tylenol", "paracetamol"} <= set(DRUGS["acetaminophen"]) and "coumadin" in DRUGS["warfarin"]


# --- the ingestion run -----------------------------------------------------------------------
def update(store, drugs, *labels, full):
    with httpx.Client(transport=httpx.MockTransport(OpenFda(*labels))) as client:
        return ingest.update(drugs, client, HashEmbedder(64), store, full=full)


def test_a_newer_label_replaces_the_old_one_even_in_a_partial_run():
    store = MemoryStore()
    update(store, ["metformin", "ibuprofen"], METFORMIN, IBUPROFEN, full=True)
    newer = {**METFORMIN, "set_id": "set-newer", "effective_time": "20261222"}
    del newer["contraindications"]
    stats = update(store, ["metformin"], METFORMIN, newer, full=False)
    assert store.document_ids() == {"metformin", "ibuprofen"} and stats["deleted"] == 1
    assert {c.metadata["url"][-9:] for did, c, _ in store.rows.values() if did == "metformin"} == {"set-newer"}


def test_unchanged_labels_are_not_embedded_again():
    store = MemoryStore()
    update(store, ["metformin"], METFORMIN, full=True)
    assert update(store, ["metformin"], METFORMIN, full=True)["embedded"] == 0


def test_a_full_run_removes_drugs_that_left_the_list():
    store = MemoryStore()
    update(store, ["metformin", "ibuprofen"], METFORMIN, IBUPROFEN, full=True)
    update(store, ["metformin"], METFORMIN, full=True)
    assert store.document_ids() == {"metformin"}


def test_a_drug_without_a_label_fails_the_run_but_loses_nothing():
    store = MemoryStore()
    update(store, ["metformin", "ibuprofen"], METFORMIN, IBUPROFEN, full=True)
    newer = {**METFORMIN, "effective_time": "20261222"}
    with pytest.raises(SystemExit, match="ibuprofen"):
        update(store, ["metformin", "ibuprofen"], newer, full=True)
    assert store.document_ids() == {"metformin", "ibuprofen"}
    assert store.rows["metformin:boxed_warning:0"][1].metadata["effective_time"] == "20261222"


# --- the openFDA key -------------------------------------------------------------------------
@pytest.mark.parametrize("status", [None, 500])
def test_the_key_is_sent_but_never_logged_or_raised(monkeypatch, caplog, status):
    monkeypatch.setenv("OPENFDA_API_KEY", "s3cret")
    server = OpenFda(METFORMIN, status=status)
    ingest.setup_logging()
    failure = ""
    with caplog.at_level(logging.INFO), openfda_client(httpx.MockTransport(server)) as client:
        try:
            list(fetch_labels(["metformin"], client))
        except RuntimeError as exc:
            failure = repr(exc)
    assert httpx.BasicAuth("s3cret", "")._auth_header == server.requests[0].headers["authorization"]
    assert "s3cret" not in str(server.requests[0].url) + caplog.text + failure
    assert not [r for r in caplog.records if r.name.startswith(("httpx", "httpcore"))]
