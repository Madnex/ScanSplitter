import { describe, expect, it } from "vitest";
import { changePrecision, describeDate, draftDate, toDraft } from "@/lib/photoDate";

const draft = (over = {}) => ({ precision: "year" as const, day: "", year: "1952", month: "", ...over });

describe("photo dates", () => {
  it("stores the representative date for each precision", () => {
    expect(draftDate(draft())).toBe("1952-01-01");
    expect(draftDate(draft({ precision: "circa" }))).toBe("1952-01-01");
    expect(draftDate(draft({ precision: "month", month: "06" }))).toBe("1952-06-01");
    expect(draftDate(draft({ precision: "season", month: "12" }))).toBe("1952-12-01");
    expect(draftDate(draft({ precision: "day", day: "1952-06-14" }))).toBe("1952-06-14");
  });

  it("does not produce a date from unfinished input", () => {
    expect(draftDate(draft({ year: "195" }))).toBeNull();
    expect(draftDate(draft({ precision: "month" }))).toBeNull();
    expect(draftDate(draft({ precision: "season", month: "07" }))).toBeNull();
    expect(draftDate(draft({ precision: "" }))).toBeNull();
  });

  it("never turns a vague date into a precise one", () => {
    const year = toDraft({ date: "1952-01-01", date_precision: "year", date_label: null });
    expect(draftDate(changePrecision(year, "day"))).toBeNull();
    expect(draftDate(changePrecision(year, "month"))).toBeNull();
    const day = toDraft({ date: "1952-06-14", date_precision: "day", date_label: null });
    expect(draftDate(changePrecision(day, "month"))).toBe("1952-06-01");
    expect(draftDate(changePrecision(day, "year"))).toBe("1952-01-01");
  });

  it("describes dates at their own precision", () => {
    expect(describeDate({ date: "1975-06-01", date_precision: "season", date_label: null })).toBe("Summer 1975");
    expect(describeDate({ date: "1975-06-01", date_precision: "month", date_label: null })).toBe("June 1975");
    expect(describeDate({ date: "1980-01-01", date_precision: "circa", date_label: "around 1980" })).toBe("around 1980");
    expect(describeDate({ date: null, date_precision: null, date_label: null })).toBeNull();
  });
});
