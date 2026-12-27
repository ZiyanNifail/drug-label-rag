// Finds the sentence of a label that a statement in the answer rests on.

const COMMON = new Set("about also and any are been before but can does drug drugs for from has have into its label labels may more must not other should such take taken taking than that the their them these they this use used using was were when which while who will with you your".split(" "));
const words = (text) => new Set((text.toLowerCase().match(/[\p{L}\d][\p{L}\d.%-]*[\p{L}\d%]/gu) ?? [])
  .filter((word) => word.length > 2 && !COMMON.has(word)).map((word) => word.replace(/(?<=\p{L}{4})(?:ing|ed|es|s)$/u, "")));

/** Splits a passage into sentences, lines and the bullets of over-the-counter labels (■). Joined together again they are the whole passage. */
export const sentences = (passage) => passage.match(/[^\n]+?(?:[.!?](?=\s+[^\p{Ll}\s])\s*|\s+(?=■)|\n+|$)/gu) ?? [];

/** The place of the sentence that shares most with the statement, or -1 when none shares enough. The length
 *  counts against a sentence, or the longest one would nearly always win. */
export function closest(passage, statement) {
  const wanted = words(statement);
  let [best, place] = [0, -1];
  for (const [i, sentence] of sentences(passage).entries()) {
    const own = words(sentence);
    const shared = [...own].filter((word) => wanted.has(word)).length;
    const score = shared / Math.sqrt(own.size + 4);
    if (shared >= 2 && score > best) [best, place] = [score, i];
  }
  return place;
}
