// What MedLabel shows under a source title.
export const details = (source, { date }) => [
  source.section,
  source.manufacturer,
  source.effective_time && `label dated ${date(source.effective_time)}`,
];
