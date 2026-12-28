# MedLabel: ask FDA drug labels

Ask a question about a medicine and get an answer from its official FDA label, with a link to the label and the exact section each statement came from.

**Live:** https://medlabel.nifail-rag.workers.dev

It covers 40 widely used generics, prescription and over the counter. Questions to try:

- What is the boxed warning for metformin?
- Can I take ibuprofen with warfarin?
- What is the maximum daily dose of acetaminophen?
- Which drugs in the index are contraindicated in pregnancy?

This is a demo of retrieval over public documents. It is **not medical advice**: check with a pharmacist or doctor.

## How it works

```mermaid
flowchart LR
    subgraph weekly [GitHub Actions, weekly, Python]
        A[openFDA drug label API] --> B[Split by label section] --> C[Embed with bge-m3]
    end
    C --> D[(Postgres with pgvector)]
    subgraph worker [Cloudflare Worker, TypeScript]
        U[Page] --> W[Embed the question] --> S[One SQL search] --> M[Hosted language model] --> U
    end
    S <--> D
```

- **One label per drug.** openFDA holds hundreds of labels for a common generic. Ingestion takes the ten newest under the drug's exact name and picks a single-ingredient label, in the form most of them have (tablets rather than eye drops), sold under the drug's own name where a recent one exists.
- **One section at a time.** A passage never mixes a dose with a warning, and starts with the drug and section it belongs to. Text that openFDA repeats in a parent section is indexed once.
- **Drugs are recognised by name.** "Can I take Advil with Coumadin?" searches the ibuprofen and warfarin labels, with an equal share of passages from each, for up to four drugs. The other names come from a hand-written list in `app/sources.py`.
- **Questions about the whole index** ("Which drugs...") get at most two passages from any one drug, so the answer can draw on many labels.
- **Search runs inside Postgres**, in the function `drug_label_chunks_search`. The Worker calls it once per question and drops passages that are too far from the question. If nothing is left, the page says so and no answer is written.
- **Answers** come from low-cost hosted models on Cloudflare Workers AI and are streamed. They are told to use only the passages found and to cite each one.
- **The label opens beside the answer.** Each source carries its whole passage, and the page highlights the sentence that shares most with the statement citing it. That match is made by counting words, not by the model.

## Data source and licence

- [openFDA drug labeling API](https://open.fda.gov/apis/drug/label/), built from the FDA's Structured Product Labeling files. Source links go to [DailyMed](https://dailymed.nlm.nih.gov/).
- openFDA data is dedicated to the public domain under [CC0 1.0](https://open.fda.gov/license/). This project is not affiliated with or endorsed by the FDA.
- No key is needed. An `OPENFDA_API_KEY` raises the daily limit.

## Set it up yourself

You need a [Supabase](https://supabase.com) project, a [Cloudflare](https://dash.cloudflare.com) account and Node 24.

1. **Database.** Run `db/schema.sql` in the Supabase SQL editor. It creates the table, the read functions the site uses, a daily count of questions, and a role named `rag_ingest` that can write to this table only. Give that role a login and a password of your own:
   `alter role rag_ingest login password '...';`
2. **Index.** Add these repository secrets on GitHub, then run the workflow "Update the index" from the Actions tab. It also runs every Monday at 03:00 UTC. GitHub pauses scheduled workflows in a public repository after 60 days without a commit; the Actions tab then shows a button to turn them on again.
   - `DATABASE_URL`: the session pooler connection string (port 5432) for `rag_ingest`, in the form `postgresql://rag_ingest.<project-ref>:<password>@<pooler host>:5432/postgres`
   - `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`: the token needs the permissions "Workers AI: Read" and, to deploy from GitHub, "Workers Scripts: Edit" and "Account Settings: Read"
   - `CLOUDFLARE_AI_TOKEN`: optional, a second token with only "Workers AI: Read". The workflow then uses it instead, so that a job that installs Python packages cannot deploy
   - `OPENFDA_API_KEY`: optional
3. **Site.** Put your project's address in `SUPABASE_URL` in `worker/wrangler.jsonc`, then:

   ```bash
   cd worker
   npm ci
   npx wrangler secret put SUPABASE_KEY   # the publishable key, not the secret one
   npm run deploy
   ```

   After this first time, a merge into `main` that changes `worker/` puts the site live by itself. Pull requests get no public preview, because an old version would stay reachable on its link.

To run it on your own machine, copy `.env.example` to `.env` for ingestion and `worker/.dev.vars.example` to `worker/.dev.vars` for the site:

```bash
pip install -r requirements.txt
python -m app.ingest --drugs metformin,ibuprofen,warfarin
cd worker && npm run dev   # uses your Cloudflare account for the models
```

A run with `--drugs` adds or refreshes those drugs only. A full run makes the index match the list in `app/sources.py`, so a drug that is not in the list is removed again: add it there to keep it. If openFDA has no usable label for a drug, the run saves the others, removes nothing and fails with the drug's name.

Python packages are pinned with their hashes. To change or update them, edit `requirements.in`, then run:

```bash
uv pip compile --universal --python-version 3.12 --generate-hashes --upgrade requirements.in -o requirements.txt
uv pip compile --universal --python-version 3.12 --generate-hashes --upgrade requirements-dev.in -o requirements-dev.txt
```

## Limits

Each visitor can ask five questions a minute and 15 a day, and the site answers 80 questions a day in total. The numbers are in `worker/wrangler.jsonc` and `daily` in `worker/src/index.ts`. A day starts at midnight UTC, when the free allowance of Workers AI does. The database counts the questions under a keyed hash of the visitor's address that changes every day, and does not store the address.

## Tests

```bash
pip install -r requirements-dev.txt && pytest -q
cd worker && npm ci && npm run check && npm test
```

Both run offline. The Worker tests apply `db/schema.sql` to an in-memory Postgres and search it. Set `TEST_DATABASE_URL` to an empty Postgres with pgvector to test the Python storage code against a real one, as CI does.

## Limits

- Answers are written by a small language model and can be wrong or leave something out. Read the linked label section before relying on one.
- Each drug has one label, usually a recent one from a generic maker or repackager. Other strengths, forms and brands can differ, and for drugs sold both ways the label may be the over-the-counter or the prescription one.
- Answers to questions about the whole index rest on the closest passages, not on a check of every label.
- A drug is recognised by its generic name or a listed brand, spelled correctly. Brands that combine several drugs are not in the list.
- A question that names a drug searches that drug's label only. "Which drugs interact with warfarin?" is answered from the warfarin label.
- Clinical studies, pharmacokinetics (such as half-life) and package pictures are not indexed.

## Licence

MIT for the code. The fonts in `worker/public/fonts` have their own licence, included there. Label data is CC0 from openFDA.
