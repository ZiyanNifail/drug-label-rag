# MedLabel RAG: grounded Q&A over FDA drug labels

Ask plain-English questions about official FDA drug labeling and get answers that cite the exact label section they came from. Built for pharmacy, telehealth and health-tech teams that need answers they can audit, not a chatbot that guesses.

> "Can I take ibuprofen with warfarin?" → an answer that quotes the NSAID bleeding warning, with links to both labels on DailyMed.

![stack](https://img.shields.io/badge/FastAPI-Claude-0f766e) ![stack](https://img.shields.io/badge/Supabase-pgvector-3ecf8e) ![license](https://img.shields.io/badge/license-MIT-blue)

## What it shows

| Technique | Where |
|---|---|
| **Section-aware chunking** with contextual headers (`Brand (generic) \| Section`) so chunks never mix a dose with a warning | `app/sources.py` → `chunk_label` |
| **Query-aware metadata filtering**: detects which drugs a question names and retrieves per drug, so interaction questions see both labels | `app/engine.py` → `DrugLabelEngine.retrieve` |
| **Grounded generation with citations** and a prompt-injection guard on retrieved text | `app/rag.py` |
| **Streaming answers** over server-sent events | `POST /api/ask/stream` |
| **Idempotent ingestion** on a schedule in GitHub Actions (openFDA refreshes weekly) | `.github/workflows/ingest.yml` |
| **Swappable infrastructure**: Supabase pgvector by default, Qdrant or in-memory by one env var; any OpenAI-compatible embedding API | `app/store.py`, `app/embeddings.py` |

## Architecture

```mermaid
flowchart LR
    subgraph Ingestion [GitHub Actions, weekly]
        A[openFDA drug label API] --> B[Section-aware chunker]
        B --> C[Embeddings API<br/>Voyage / OpenAI / Gemini]
        C --> D[(Supabase Postgres<br/>pgvector + HNSW)]
    end
    subgraph Serving [Render web service]
        U[Browser UI] --> F[FastAPI]
        F -->|detect drugs, embed query| D
        D -->|top-k chunks| F
        F -->|sources + question| G[Claude]
        G -->|cited answer, streamed| U
    end
```

## Tech stack

Python 3.12 · FastAPI · Anthropic Claude (`claude-sonnet-5-5`, configurable) · Voyage AI embeddings (or OpenAI / Gemini) · Supabase Postgres + pgvector · Docker · Render · GitHub Actions · pytest

## Data source and licence

- **openFDA Drug Labeling API** (`https://api.fda.gov/drug/label.json`), built from the FDA's Structured Product Labeling files.
- openFDA data is dedicated to the public domain under **CC0 1.0** ([open.fda.gov/license](https://open.fda.gov/license/)). Commercial reuse is allowed. This project is not affiliated with or endorsed by the FDA.
- No API key is needed for light use; set `OPENFDA_API_KEY` for higher daily limits.

## Deploy it (all cloud, free tiers)

1. **Database**: create a free [Supabase](https://supabase.com) project. Copy the *transaction pooler* connection string (Project Settings → Database). The app creates the `vector` extension, table and indexes on first run.
2. **Keys**: get an [Anthropic API key](https://console.anthropic.com) and a [Voyage AI](https://www.voyageai.com) key (or use OpenAI / Gemini embeddings, see `.env.example`).
3. **Index the labels**: in your GitHub repo add secrets `EMBED_API_KEY` and `DATABASE_URL`, then run **Actions → Ingest drug labels → Run workflow**. About 40 drugs index in a few minutes.
4. **Serve**: on [Render](https://render.com) choose *New → Blueprint*, pick this repo (it reads `render.yaml`), and fill in `ANTHROPIC_API_KEY`, `EMBED_API_KEY` and `DATABASE_URL`.
5. Open the Render URL and ask away.

The same Docker image also runs on Railway, Fly.io, Google Cloud Run or Azure Container Apps.

## Run locally (optional)

```bash
cp .env.example .env          # fill in keys
pip install -r requirements.txt
python -m app.ingest --drugs metformin,ibuprofen,warfarin
uvicorn app.main:app --reload # http://localhost:8000
```

No keys yet? `EMBED_PROVIDER=hash LLM_PROVIDER=echo VECTOR_STORE=memory` runs the whole pipeline offline (useful for UI work).

## API

| Method | Path | Body | Returns |
|---|---|---|---|
| `POST` | `/api/ask` | `{"question": "...", "filters": {"drug": "warfarin", "section": "Warnings"}}` | `{"answer", "sources": [...]}` |
| `POST` | `/api/ask/stream` | same | SSE events: `sources`, `token`, `done` |
| `GET` | `/api/options/drug` | | indexed drug names |
| `GET` | `/api/stats` | | number of indexed chunks |
| `GET` | `/docs` | | interactive OpenAPI docs |

## Example questions

- What is the boxed warning for metformin?
- Can I take ibuprofen with warfarin?
- What is the maximum daily dose of acetaminophen for adults?
- Which of the indexed drugs should be avoided in severe kidney impairment?

## Configuration

All settings are environment variables; see [`.env.example`](.env.example). Key ones: `CLAUDE_MODEL`, `CLAUDE_EFFORT`, `EMBED_BASE_URL`, `EMBED_MODEL`, `EMBED_DIM`, `VECTOR_STORE`, `DATABASE_URL`, `TOP_K`, `RATE_LIMIT_PER_MINUTE`.

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q                     # offline; set TEST_DATABASE_URL to also test pgvector
```

CI runs the suite against a real pgvector Postgres service on every push.

## Project layout

```
app/
  sources.py     openFDA client + section-aware chunker
  engine.py      drug detection + filtered retrieval
  rag.py         prompt, citations, streaming
  store.py       pgvector / Qdrant / in-memory adapters
  embeddings.py  OpenAI-compatible embeddings client
  llm.py         Claude client (Anthropic SDK)
  web.py, main.py, static/index.html
tests/
```

## Limitations

Labels are summarised by a language model and can be misread. This is a demo of retrieval engineering, **not medical advice**; always confirm with a pharmacist or doctor. Only the latest label per generic name is indexed by default.

## License

MIT for the code. Label data is CC0 from openFDA.
