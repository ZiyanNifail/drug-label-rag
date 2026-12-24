import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { PGlite } from "@electric-sql/pglite";
import { spec } from "../src/index";
import { database, fakeEnv, insertChunk, route, unit } from "./helpers";

const T = "drug_label_chunks";
const ALIASES: Record<string, string[]> = {
  metformin: ["glucophage"], ibuprofen: ["advil", "motrin"], warfarin: ["coumadin"], acetaminophen: ["tylenol", "paracetamol"],
  aspirin: ["acetylsalicylic acid"], "insulin glargine": ["glargine", "lantus"],
};
let db: PGlite;

/** Six chunks per drug. Every chunk has its own axis, so a question on axis 0 to 5 is closest to metformin. */
beforeAll(async () => {
  db = await database();
  for (const [d, [drug, aliases]] of Object.entries(ALIASES).entries()) {
    for (let i = 0; i < 6; i++) {
      const section = i % 2 ? "Pregnancy" : "Warnings";
      await insertChunk(db, T, `${drug}:${i}`, drug, `${drug} | ${section}\ntext ${i}`, { drug, aliases, section }, unit(d * 6 + i));
    }
  }
});
afterEach(() => vi.restoreAllMocks());

const search = async (question: string, { axis = 0, count = 12, filter = {}, from = db } = {}) =>
  (await from.query<any>(`select * from ${T}_search($1, $2, $3, $4)`, [JSON.stringify(unit(axis)), count, JSON.stringify(filter), question])).rows;
const drugs = (rows: any[]) => [...new Set(rows.map((r) => r.metadata.drug))].sort();
const perDrug = (rows: any[]) => rows.reduce((n, r) => ({ ...n, [r.metadata.drug]: (n[r.metadata.drug] ?? 0) + 1 }), {});

describe("a question that names drugs", () => {
  it.each([
    ["Can I take ibuprofen with warfarin?", ["ibuprofen", "warfarin"]],
    ["can i take Advil/Motrin with COUMADIN", ["ibuprofen", "warfarin"]],
    ["What is Tylenol's daily limit?", ["acetaminophen"]],
    ["Is acetylsalicylic acid safe?", ["aspirin"]],
    ["How do I inject insulin glargine?", ["insulin glargine"]],
    ["Does metformin improve insulin resistance?", ["metformin"]],
    ["ibuprofen和warfarin可以一起吃吗", ["ibuprofen", "warfarin"]],
  ])("%s", async (question, expected) => {
    expect(drugs(await search(question))).toEqual(expected);
  });

  it("gives each drug an equal share, however close the passages of one of them are", async () => {
    expect(perDrug(await search("metformin with warfarin", { count: 8 }))).toEqual({ metformin: 4, warfarin: 4 });
  });

  it("uses the first four when there are more", async () => {
    const rows = await search("Tylenol, aspirin, Lantus, warfarin and metformin");
    expect(drugs(rows)).toEqual(["acetaminophen", "aspirin", "insulin glargine", "warfarin"]);
  });

  it("stays inside the chosen section", async () => {
    const rows = await search("ibuprofen with warfarin", { filter: { section: "Pregnancy" } });
    expect(perDrug(rows)).toEqual({ ibuprofen: 3, warfarin: 3 });
    expect(rows.every((r) => r.metadata.section === "Pregnancy")).toBe(true);
  });

  it("does not override the drug the visitor chose", async () => {
    expect(perDrug(await search("Can I take this with warfarin?", { filter: { drug: "metformin" } }))).toEqual({ metformin: 6 });
  });
});

describe("a question that names no drug", () => {
  it("returns the closest passage first, scored by cosine similarity", async () => {
    const [first] = await search("What about lactic acidosis?", { axis: 3 });
    expect(first).toMatchObject({ id: "metformin:3", content: "metformin | Pregnancy\ntext 3" });
    expect(first.score).toBeCloseTo(1, 3);
  });

  it("covers the whole index, with at most two passages from one drug", async () => {
    const rows = await search("Which drugs in the index are contraindicated in pregnancy?");
    expect(perDrug(rows)).toEqual(Object.fromEntries(Object.keys(ALIASES).map((drug) => [drug, 2])));
  });
});

it("never returns more than 50 rows", async () => {
  const big = await database();
  for (let i = 0; i < 60; i++) await insertChunk(big, T, `c${i}`, "metformin", "text", { drug: "metformin" }, unit(i));
  expect(await search("metformin", { count: 10_000, from: big })).toHaveLength(50);
});

describe("facets and stats", () => {
  it("summarise the table", async () => {
    expect((await db.query<any>(`select ${T}_facets() f`)).rows[0].f).toEqual({ drug: Object.keys(ALIASES).sort(), section: ["Pregnancy", "Warnings"] });
    expect((await db.query<any>(`select ${T}_stats() s`)).rows[0].s).toMatchObject({ chunks: 36, documents: 6 });
  });

  it("work on an empty table", async () => {
    const empty = await database();
    expect((await empty.query<any>(`select ${T}_facets() f`)).rows[0].f).toEqual({ drug: [], section: [] });
    expect((await empty.query<any>(`select ${T}_stats() s`)).rows[0].s).toEqual({ chunks: 0, documents: 0, updated_at: null });
    expect(await search("What about warfarin?", { from: empty })).toEqual([]);
  });
});

describe("the public key", () => {
  const as = async (role: string, sql: string) => {
    await db.exec(`set role ${role}`);
    try { return await db.query<any>(sql); } finally { await db.exec("reset role"); }
  };

  it("can run the read functions and nothing else", async () => {
    expect((await as("anon", `select ${T}_stats() s`)).rows[0].s.chunks).toBe(36);
    await expect(as("anon", `select * from rag.${T}`)).rejects.toThrow(/permission denied/);
    await expect(as("anon", `delete from rag.${T}`)).rejects.toThrow(/permission denied/);
  });

  it("is separate from the ingestion role, which can write", async () => {
    await as("rag_ingest", `update rag.${T} set content = 'changed' where id = 'aspirin:0'`);
    expect((await db.query<any>(`select content from rag.${T} where id = 'aspirin:0'`)).rows[0].content).toBe("changed");
  });
});

describe("retrieval in the Worker", () => {
  /** Stands in for the Supabase REST API: named JSON arguments in, rows out. */
  const supabase = () => route({
    "db.test": async (request) => {
      const args = Object.entries((await request.json()) as object);
      const call = args.map(([name], i) => `${name} => $${i + 1}`).join(", ");
      const values = args.map(([, value]) => (typeof value === "object" ? JSON.stringify(value) : value));
      return Response.json((await db.query(`select * from ${new URL(request.url).pathname.split("/").pop()}(${call})`, values)).rows);
    },
  });
  const embedded = (vector: number[]) => fakeEnv({ AI: { run: async () => ({ data: [vector] }) } as any });

  it("finds the label of every drug named, with one call to the database", async () => {
    const fetch = supabase();
    vi.stubGlobal("fetch", fetch);
    const three = unit(0).map((x, i) => (x + unit(6)[i]! + unit(12)[i]!) / Math.sqrt(3)); // equally close to three drugs
    const hits = await spec.retrieve(embedded(three), "Can I take Advil with Coumadin?", {});
    expect(hits.map((h) => h.id).sort()).toEqual(["ibuprofen:0", "warfarin:0"]);
    expect(fetch.calls).toHaveLength(1);
  });

  it("tells the model which brand names a drug has", () => {
    const hit = { id: "ibuprofen:0", content: "Ibuprofen | Warnings\nAsk a doctor.", score: 0.5 };
    expect(spec.context!({ ...hit, metadata: { drug: "ibuprofen", aliases: ["Advil", "Motrin"] } }))
      .toBe("Ibuprofen | Warnings\nAsk a doctor.\n(Advil, Motrin: brand names of ibuprofen)");
    expect(spec.context!({ ...hit, metadata: { drug: "ibuprofen", aliases: [] } })).toBe(hit.content);
  });

  it("tells the model the strength of the product, because labels count doses in tablets", () => {
    const hit = { id: "ibuprofen:0", content: "Ibuprofen | Dosage\nTake 1 tablet.", score: 0.5 };
    expect(spec.context!({ ...hit, metadata: { drug: "ibuprofen", strength: "in each tablet: 200 mg" } }))
      .toBe("Ibuprofen | Dosage\nTake 1 tablet.\n(The product on this label: in each tablet: 200 mg)");
  });

  it("returns nothing when no passage is close to the question", async () => {
    vi.stubGlobal("fetch", supabase());
    expect(await spec.retrieve(embedded(unit(1000)), "How do I fix a carburetor?", {})).toEqual([]);
  });
});
