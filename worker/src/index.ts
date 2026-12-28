import { handle } from "./core/ask";
import { relevant, rpc, vectorText } from "./core/db";
import { embedTexts } from "./core/embed";
import type { AppSpec, Env, Hit, Stats } from "./core/types";

const TABLE = "drug_label_chunks";
const PASSAGES = 12;
/** Lowest cosine similarity worth showing. On the real labels, unrelated questions stay
 *  under 0.32, while an over-the-counter label asked about by brand name can score as low as 0.37. */
const RELEVANCE_FLOOR = 0.35;

export const spec: AppSpec = {
  persona: `You are MedLabel. You explain official FDA drug labels in plain English to pharmacists, clinicians and patients.
Keep the label's exact doses, limits and warnings. Name the drug each statement is about.
When a label counts a dose in tablets, caplets or capsules, always give the strength of one as well, and say that other products of the same drug can have a different strength and limit.
The sources are the passages that match the question best, not every label in the index. When asked which drugs share a property, say that the list covers only the labels you were given.
End with this line on its own, translated when the question is not in English: "This is not medical advice. Check with a pharmacist or doctor."`,
  filters: ["drug", "section"],
  daily: { name: "medlabel", visitor: 15, site: 80 },
  async retrieve(env, question, filters) {
    const [vector] = await embedTexts(env, [question]);
    // The SQL function also reads the question, to find the drugs it names.
    const hits = await rpc<Hit[]>(env, `${TABLE}_search`, {
      query_embedding: vectorText(vector!), match_count: PASSAGES, filter: filters, question,
    });
    return relevant(hits, RELEVANCE_FLOOR);
  },
  /** The page shows the whole passage in its label reader, without the header line that helps search. */
  card: ({ content, metadata: m }) => ({
    drug: m.drug, section: m.section, manufacturer: m.manufacturer, effective_time: m.effective_time,
    passage: content.slice(content.indexOf("\n") + 1).trim(),
  }),
  /** People ask about Advil; the label says ibuprofen. */
  context: ({ content, metadata: { drug, aliases, strength } }) => [
    content,
    Array.isArray(aliases) && aliases.length && `(${aliases.join(", ")}: brand names of ${drug})`,
    strength && `(The product on this label: ${strength})`,
  ].filter(Boolean).join("\n"),
  facets: (env) => rpc<Record<string, string[]>>(env, `${TABLE}_facets`, {}),
  stats: (env) => rpc<Stats>(env, `${TABLE}_stats`, {}),
};

export default {
  fetch: (request, env, ctx) => handle(spec, request, env, ctx),
} satisfies ExportedHandler<Env>;
