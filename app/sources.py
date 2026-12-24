"""openFDA drug label source (https://open.fda.gov/apis/drug/label/).

openFDA data is dedicated to the public domain under CC0 1.0 (https://open.fda.gov/license/).
No key is needed for light use; set OPENFDA_API_KEY for a higher daily limit.
"""
from __future__ import annotations

import logging
import os
import re
import string
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from textwrap import shorten

import httpx

from .chunking import clean, split_text
from .http import request_with_retry
from .pipeline import Document
from .store import Chunk

log = logging.getLogger("app.sources")
BASE_URL = "https://api.fda.gov/drug/label.json"
_SYMBOL_BULLET = re.compile("[\ue000-\uf8ff]")  # bullets typed in a symbol font; browsers show an empty box

#: The label sections we index, in reading order, with the names shown to visitors.
#: Over-the-counter labels use the short ones ("ask_doctor"), prescription labels the long ones. Older
#: prescription labels keep interactions and pregnancy inside "precautions".
SECTIONS: dict[str, str] = {
    "boxed_warning": "Boxed warning",
    "active_ingredient": "Active ingredient",
    "purpose": "Purpose",
    "indications_and_usage": "Indications and usage",
    "dosage_and_administration": "Dosage and administration",
    "dosage_forms_and_strengths": "Dosage forms and strengths",
    "contraindications": "Contraindications",
    "do_not_use": "Do not use",
    "warnings_and_cautions": "Warnings and precautions",
    "warnings": "Warnings",
    "other_safety_information": "Other safety information",
    "spl_unclassified_section": "Other label information",
    "precautions": "Precautions",
    "ask_doctor": "Ask a doctor before use",
    "ask_doctor_or_pharmacist": "Ask a doctor or pharmacist before use",
    "when_using": "When using this product",
    "stop_use": "Stop use",
    "adverse_reactions": "Adverse reactions",
    "drug_interactions": "Drug interactions",
    "use_in_specific_populations": "Use in specific populations",
    "pregnancy": "Pregnancy",
    "pregnancy_or_breast_feeding": "Pregnancy or breast-feeding",
    "nursing_mothers": "Nursing mothers",
    "pediatric_use": "Pediatric use",
    "geriatric_use": "Geriatric use",
    "drug_abuse_and_dependence": "Drug abuse and dependence",
    "overdosage": "Overdosage",
    "keep_out_of_reach_of_children": "Keep out of reach of children",
    "mechanism_of_action": "Mechanism of action",
    "information_for_patients": "Information for patients",
    "how_supplied": "How supplied",
    "storage_and_handling": "Storage and handling",
    "inactive_ingredient": "Inactive ingredients",
}

#: Over-the-counter labels keep warnings here, such as aspirin's stomach bleeding warning. Prescription labels
#: use the same fields for whole leaflets and for headings, so there they are left out.
OTC_ONLY = {"other_safety_information", "spl_unclassified_section"}

#: The built-in list: 40 widely used generics, each with other names people use for it. The names are for
#: recognising a drug in a question, so they are lower case, and a brand is left out if it combines several
#: drugs or is also a company name or an everyday word.
DRUGS: dict[str, tuple[str, ...]] = {
    "metformin": ("glucophage", "fortamet", "glumetza", "riomet"),
    "atorvastatin": ("lipitor",),
    "simvastatin": ("zocor",),
    "rosuvastatin": ("crestor",),
    "lisinopril": ("zestril", "prinivil", "qbrelis"),
    "amlodipine": ("norvasc",),
    "losartan": ("cozaar",),
    "hydrochlorothiazide": ("hctz", "microzide"),
    "metoprolol": ("lopressor", "toprol"),
    "levothyroxine": ("synthroid", "levoxyl", "unithroid", "euthyrox", "tirosint"),
    "omeprazole": ("prilosec", "losec"),
    "pantoprazole": ("protonix",),
    "esomeprazole": ("nexium",),
    "sertraline": ("zoloft",),
    "fluoxetine": ("prozac",),
    "escitalopram": ("lexapro", "cipralex"),
    "bupropion": ("wellbutrin", "zyban"),
    "gabapentin": ("neurontin", "gralise"),
    "prednisone": ("deltasone",),
    "albuterol": ("salbutamol", "ventolin", "proair", "proventil"),
    "montelukast": ("singulair",),
    "cetirizine": ("zyrtec",),
    "loratadine": ("claritin", "alavert"),
    "ibuprofen": ("advil", "motrin", "nurofen"),
    "naproxen": ("aleve", "naprosyn", "anaprox"),
    "acetaminophen": ("tylenol", "paracetamol", "panadol"),
    "aspirin": ("ecotrin", "acetylsalicylic acid"),
    "amoxicillin": ("amoxil",),
    "azithromycin": ("zithromax",),
    "ciprofloxacin": ("cipro",),
    "doxycycline": ("vibramycin", "doryx", "oracea"),
    "warfarin": ("coumadin", "jantoven"),
    "apixaban": ("eliquis",),
    "clopidogrel": ("plavix",),
    "insulin glargine": ("glargine", "lantus", "toujeo", "basaglar", "semglee", "rezvoglar"),
    "empagliflozin": ("jardiance",),
    "sitagliptin": ("januvia",),
    "semaglutide": ("ozempic", "wegovy", "rybelsus"),
    "tamsulosin": ("flomax",),
    "finasteride": ("proscar", "propecia"),
}

#: openFDA files most labels under "NAME SALT" in capitals, so the plain drug is one of these exact names.
SALTS = ("HYDROCHLORIDE", "HCL", "SODIUM", "CALCIUM", "POTASSIUM", "MAGNESIUM", "BESYLATE", "TARTRATE", "SUCCINATE",
         "SULFATE", "BISULFATE", "OXALATE", "HYCLATE", "MONOHYDRATE", "DIHYDRATE", "PHOSPHATE")


def openfda_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    # openFDA also accepts the key as a user name, which keeps it out of the URL and so out of logs and errors.
    key = os.getenv("OPENFDA_API_KEY")
    return httpx.Client(timeout=60, headers={"User-Agent": "rag-ingest/1.0"}, auth=(key, "") if key else None,
                        transport=transport)


def fetch_labels(drugs: Iterable[str], client: httpx.Client) -> Iterator[Document]:
    """Yield one label for each drug. A drug without a usable label is logged and skipped."""
    for drug in drugs:
        names = [drug.upper(), *(f"{drug.upper()} {salt}" for salt in SALTS)]
        exact = " ".join(f'"{name}"' for name in names)
        label = (choose_label(_search(client, f"openfda.generic_name.exact:({exact})"), names)
                 or choose_label(_search(client, f'openfda.generic_name:"{drug}"'), names))
        doc = label and label_to_document(drug, label)
        if not doc:
            log.warning("no usable label for %s", drug)
            continue
        if len(label["openfda"].get("substance_name", [])) != 1:
            log.warning("no single-ingredient label for %s, using %s", drug, doc.title)
        yield doc


def _search(client: httpx.Client, query: str) -> list[dict]:
    """The ten newest labels that match."""
    resp = request_with_retry(client, "GET", BASE_URL,
                              params={"search": query, "sort": "effective_time:desc", "limit": 10})
    time.sleep(0.3)  # openFDA allows 240 requests a minute
    if resp.status_code == 404:  # openFDA's way of saying that nothing matches
        return []
    if resp.is_error:
        raise RuntimeError(f"openFDA answered HTTP {resp.status_code}")
    return resp.json()["results"]


def choose_label(labels: list[dict], names: list[str]) -> dict | None:
    """The label that stands for a drug best: a single ingredient, in the form most labels have (tablets rather
    than eye drops), sold under the drug's own name rather than as "Children's Pain and Fever", and new."""
    usable = [x for x in labels if x.get("indications_and_usage")]  # some records only hold a package picture
    if not usable:
        return None
    usual_route = Counter(_first(x, "route") for x in usable).most_common(1)[0][0]
    newest = max(int(x["effective_time"]) for x in usable)

    def rank(label: dict) -> tuple:
        date = int(label["effective_time"])  # yyyymmdd, so 10,000 is one year
        return (len(label["openfda"].get("substance_name", [])) == 1,
                _first(label, "route") == usual_route,
                _first(label, "brand_name").upper() in names and newest - date < 10_000,
                date, label["set_id"])
    return max(usable, key=rank)


def _first(label: dict, field: str) -> str:
    return (label["openfda"].get(field) or [""])[0]


def label_to_document(drug: str, label: dict) -> Document | None:
    """The document id is the drug, not the label's own id: the chosen label changes from week to week, and the
    new one has to replace the old one."""
    over_the_counter = "OTC" in _first(label, "product_type")
    sections = _without_repeats({key: _SYMBOL_BULLET.sub("■", clean("\n\n".join(label[key])))
                                 for key in SECTIONS if label.get(key) and (over_the_counter or key not in OTC_ONLY)})
    if not sections:
        return None
    return Document(
        id=drug,
        title=_title(_first(label, "brand_name"), _first(label, "generic_name")),
        url=f"https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={label['set_id']}",
        text="",
        metadata={
            "drug": drug,
            "aliases": list(DRUGS.get(drug, ())),
            "manufacturer": _first(label, "manufacturer_name"),
            "effective_time": label["effective_time"],
            "sections": sections,
        },
    )


def _title(brand: str, generic: str) -> str:
    if brand in (brand.upper(), brand.lower()):
        brand = string.capwords(brand)
    if not brand:
        return string.capwords(generic)
    return brand if generic.lower() in brand.lower() else f"{brand} ({generic.lower()})"


def _without_repeats(sections: dict[str, str]) -> dict[str, str]:
    """openFDA repeats subsections inside their parent: "pregnancy" is also part of "use_in_specific_populations".
    Keep such a passage once, under its own name, so that search results are not filled with copies."""
    longest_first = sorted(sections.values(), key=len, reverse=True)
    kept = {}
    for key, original in sections.items():
        text = original
        for other in longest_first:
            if other != original:
                text = text.replace(other, "\n\n")
        if text.strip().lower() not in ("", SECTIONS[key].lower()):  # sometimes only the heading is left
            kept[key] = text
    return kept


def chunk_label(doc: Document) -> list[Chunk]:
    """Split each section on its own, so a dose is never mixed with a warning. The first line of every chunk
    names the drug and the section, so its embedding knows what the passage is about."""
    shared = {"title": doc.title, "url": doc.url, **{k: v for k, v in doc.metadata.items() if k != "sections"}}
    # An over-the-counter label counts doses in tablets, which means little without the strength of one.
    if strength := doc.metadata["sections"].get("active_ingredient"):
        shared["strength"] = shorten(strength, 200, placeholder=" ...")
    return [
        Chunk(id=f"{doc.id}:{key}:{i}", text=f"{doc.title} | {SECTIONS[key]}\n{piece}",
              metadata={**shared, "section": SECTIONS[key]})
        for key, text in doc.metadata["sections"].items()
        for i, piece in enumerate(split_text(text, max_chars=1100, overlap=120))
    ]
