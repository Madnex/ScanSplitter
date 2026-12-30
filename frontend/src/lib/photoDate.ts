import type { DatePrecision } from "@/types/projects";

/** The date fields a photo can override. They always replace the scan's date together. */
export interface PhotoDate {
  date: string | null;
  date_precision: DatePrecision | null;
  date_label: string | null;
}

/** What the user has entered so far. "" means the photo uses the scan's date. */
export interface PhotoDateDraft {
  precision: DatePrecision | "";
  day: string;
  year: string;
  month: string;
}

export const NO_PHOTO_DATE: PhotoDate = { date: null, date_precision: null, date_label: null };

export const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
].map((label, index) => ({ value: String(index + 1).padStart(2, "0"), label }));

/** Meteorological seasons, stored as the first month of the season. */
export const SEASONS = [
  { value: "03", label: "Spring" },
  { value: "06", label: "Summer" },
  { value: "09", label: "Autumn" },
  { value: "12", label: "Winter" },
];

export function toDraft(value: PhotoDate): PhotoDateDraft {
  const { date, date_label: label } = value;
  // Wording without a date is as vague as it gets, so show it as circa.
  const precision = value.date_precision ?? (date ? "day" : label ? "circa" : "");
  return { precision, day: date ?? "", year: date?.slice(0, 4) ?? "", month: date?.slice(5, 7) ?? "" };
}

/** Representative ISO date for a draft, or null while it is incomplete. */
export function draftDate({ precision, day, year, month }: PhotoDateDraft): string | null {
  if (precision === "day") return day || null;
  if (!precision || !/^[1-9]\d{3}$/.test(year)) return null;
  if (precision === "year" || precision === "circa") return `${year}-01-01`;
  const choices = precision === "month" ? MONTHS : SEASONS;
  return choices.some((choice) => choice.value === month) ? `${year}-${month}-01` : null;
}

/** Switch precision without inventing detail the previous date did not have. */
export function changePrecision(draft: PhotoDateDraft, precision: PhotoDateDraft["precision"]): PhotoDateDraft {
  const knowsMonth = draft.precision === "day" || draft.precision === "month";
  return {
    precision,
    day: draft.precision === "day" ? draft.day : "",
    year: draft.year,
    month: precision === "month" && knowsMonth ? draft.month : "",
  };
}

/** Short text for a date, preferring the user's own wording. */
export function describeDate(value: PhotoDate): string | null {
  if (value.date_label) return value.date_label;
  if (!value.date) return null;
  const [year, month] = value.date.split("-");
  switch (value.date_precision) {
    case "year": return year;
    case "circa": return `circa ${year}`;
    case "month": return `${MONTHS[Number(month) - 1].label} ${year}`;
    case "season": {
      const season = SEASONS.find((item) => item.value === month);
      return season ? `${season.label} ${year}` : year;
    }
    default: return value.date;
  }
}
