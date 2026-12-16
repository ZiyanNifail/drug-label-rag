"""HTTP entrypoint: `uvicorn app.main:app`."""
from .engine import get_engine
from .sources import SECTIONS
from .web import create_app

BRANDING = {
    "title": "MedLabel RAG",
    "tagline": "Ask questions about official FDA drug labels and get answers with section-level citations.",
    "accent": "#0f766e",
    "examples": [
        "What is the boxed warning for metformin?",
        "Can I take ibuprofen with warfarin?",
        "What is the maximum daily dose of acetaminophen?",
        "Which drugs in the index are contraindicated in pregnancy?",
    ],
    "filters": [{"key": "drug", "label": "Drug", "options": "/api/options/drug"},
                {"key": "section", "label": "Section", "options": "/api/options/section"}],
    "meta_fields": ["section", "manufacturer", "effective_time"],
    "stream": True,
    "footer": "Data: <a href='https://open.fda.gov/apis/drug/label/'>openFDA drug labeling</a> (CC0). "
              "Not affiliated with or endorsed by the FDA. Not medical advice.",
}

app = create_app(lambda: get_engine(), BRANDING, allowed_filters=("drug", "section"))


@app.get("/api/options/drug")
def drug_options() -> list[str]:
    return get_engine().known_drugs()


@app.get("/api/options/section")
def section_options() -> list[str]:
    return list(SECTIONS.values())
