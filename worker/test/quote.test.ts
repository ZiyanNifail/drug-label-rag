import { describe, expect, it } from "vitest";
import { closest, sentences } from "../public/quote.js";
import { spec } from "../src/index";
import { hit } from "./helpers";

const PASSAGE = "Examples are in Table 3. Because bleeding risk is increased when these drugs are used with warfarin, closely monitor patients.\n\nStore at 25 °C (77 °F). Do not exceed 3.5 mg daily.";

describe("the sentence behind a statement", () => {
  it("splits a passage without losing anything or breaking decimals", () => {
    expect(sentences(PASSAGE).join("")).toBe(PASSAGE);
    expect(sentences(PASSAGE).map((s) => s.trim())).toHaveLength(4);
    expect(sentences("")).toEqual([]);
  });

  it("takes each bullet of a list on its own", () => {
    const list = "The chance is higher if you ■ are age 60 or older ■ take a blood thinning drug";
    expect(sentences(list)).toHaveLength(3);
    expect(closest(list, "Bleeding is likelier with a blood thinning drug [2].")).toBe(2);
  });

  it("finds the closest one", () => {
    expect(closest(PASSAGE, "Warfarin: ibuprofen can increase the bleeding risk, so patients need monitoring [1].")).toBe(1);
    expect(closest(PASSAGE, "The daily limit is 3.5 mg.")).toBe(3);
  });

  it("points at nothing when too little is shared", () => {
    expect(closest(PASSAGE, "Yes, with a doctor's advice.")).toBe(-1);
    expect(closest(PASSAGE, "")).toBe(-1);
  });
});

describe("the source card", () => {
  it("carries the whole passage for the label reader, without its header line", () => {
    const long = "word ".repeat(200).trim();
    expect(spec.card(hit("a", { content: `Warfarin | Warnings\n${long}` }))).toMatchObject({ passage: long });
  });
});
