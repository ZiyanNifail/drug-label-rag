// What only MedLabel's page does: the label reader beside the answer.
import { closest, sentences } from "./quote.js";
export { splitLead as shape } from "./markdown.js";

export const details = (source, { date }) => [
  source.section,
  source.manufacturer,
  source.effective_time && `label dated ${date(source.effective_time)}`,
];

let kit;
let sources = [];
let shown = 0; // the id of the passage in the reader
let chosen = false; // whether the visitor opened it

export function setup(tools) {
  kit = tools;
}

/** Before the first question the reader is a shelf of labels. A label on it sets the drug filter. */
export function meta({ facets }) {
  const { $, el } = kit;
  const drugs = facets.drug ?? [];
  const pick = $("ask").querySelector("[name=drug]");
  const buttons = drugs.map((drug) => el("button", { type: "button", onclick: () => {
    pick.value = pick.value === drug ? "" : drug;
    press();
    $("question").focus();
  } }, drug));
  const press = () => buttons.forEach((button) => button.setAttribute("aria-pressed", String(button.textContent === pick.value)));
  pick.addEventListener("change", press);
  press();
  $("shelf").querySelector("ul").replaceChildren(...buttons.map((button) => el("li", {}, button)));
  $("shelf").hidden = drugs.length === 0 || sources.length > 0;
}

export function asked() {
  [sources, shown, chosen] = [[], 0, false];
  kit.$("shelf").hidden = true;
  kit.$("contents").hidden = true;
  kit.$("sheet").hidden = true;
}

export function reset() {
  asked();
  kit.$("shelf").hidden = !kit.$("shelf").querySelector("li");
}

export function changed(state, { done }) {
  const fresh = state.sources ?? [];
  if (fresh !== sources) {
    sources = fresh;
    drawContents();
  }
  if (done && !sources.length) kit.$("shelf").hidden = !kit.$("shelf").querySelector("li"); // nothing was found: back to the shelf
  if (!sources.length || chosen) return;
  // The passage that the answer cites first. Until there is one, the best match.
  const first = kit.$("answer").querySelector(".cite");
  const id = Number(first?.dataset.source ?? sources[0].id);
  if (id !== shown || done) show(id, first);
}

export const extra = (source, { el }) => [
  el("button", { type: "button", className: "quiet read", onclick: ({ currentTarget }) => {
    const cited = kit.$("answer").querySelector(`.cite[data-source="${source.id}"]`);
    openFrom(source.id, cited, currentTarget);
  } }, "Read this passage"),
];

export function open(id, from) {
  openFrom(id, from, from);
  return true;
}

function openFrom(id, cited, back) {
  chosen = true;
  show(id, cited, back);
  kit.$("sheet").focus({ preventScroll: true });
  kit.$("sheet").scrollIntoView({ block: "nearest" });
}

/** One heading for each label that was found, with its sections below it. */
function drawContents() {
  const { $, el, date } = kit;
  const labels = Map.groupBy(sources, (s) => s.title);
  $("contents").hidden = sources.length === 0;
  $("contents").replaceChildren(...[...labels].map(([title, passages]) => el("div", { className: "label" },
    el("h2", {}, title),
    el("p", {}, [passages[0].manufacturer, passages[0].effective_time && date(passages[0].effective_time)].filter(Boolean).join(", ")),
    el("ul", {}, ...passages.map((s) => {
      const button = el("button", { type: "button", onclick: ({ currentTarget }) =>
        openFrom(s.id, $("answer").querySelector(`.cite[data-source="${s.id}"]`), currentTarget) }, s.section ?? "Passage", el("span", {}, `[${s.id}]`));
      button.dataset.passage = s.id;
      return el("li", {}, button);
    })))));
}

function show(id, cited, back) {
  const { $, el, link } = kit;
  const source = sources.find((s) => s.id === id);
  if (!source) return;
  shown = id;
  for (const button of $("contents").querySelectorAll("button")) {
    const on = Number(button.dataset.passage) === id;
    button.toggleAttribute("aria-current", on);
    // Only the list itself moves. scrollIntoView would move the page too, away from the answer.
    if (on) $("contents").scrollTop = button.offsetTop - $("contents").clientHeight / 2;
  }
  const passage = source.passage ?? source.snippet ?? "";
  const statement = cited?.closest("p, li, td")?.textContent ?? "";
  const place = closest(passage, statement);
  $("sheet").hidden = false;
  $("sheet").scrollTop = 0;
  $("sheet").replaceChildren(
    el("p", { className: "of" }, source.title),
    el("h2", {}, source.section ?? "Label"),
    el("div", { className: "passage" }, ...sentences(passage).map((sentence, i) => (i === place ? el("mark", {}, sentence.trimEnd()) : sentence))
      .flatMap((part, i) => (i === place + 1 && place >= 0 ? [" ", part] : [part]))),
    el("p", { className: "key" }, place >= 0 ? "Highlighted: the sentence closest to the answer." : "One passage of this section."),
    el("p", {}, link(source.url, "Read the full label on DailyMed")),
    ...(back?.isConnected ? [el("button", { type: "button", className: "quiet back", onclick: () => { back.focus(); back.scrollIntoView({ block: "center" }); } }, "Back to the answer")] : []));
}
