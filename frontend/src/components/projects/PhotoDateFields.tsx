import { useState } from "react";
import {
  changePrecision, describeDate, draftDate, MONTHS, NO_PHOTO_DATE, SEASONS, toDraft,
  type PhotoDate, type PhotoDateDraft,
} from "@/lib/photoDate";

const field = "mt-1 h-8 w-full rounded border bg-background px-2 text-sm";

interface PhotoDateFieldsProps {
  value: PhotoDate;
  scanDate: PhotoDate;
  onChange: (value: PhotoDate) => void;
  /** Called when focus leaves the whole group, so saving never interrupts entry. */
  onCommit: () => void;
}

/** Date for one photo. Mount with a key per photo: unfinished input is local state. */
export function PhotoDateFields({ value, scanDate, onChange, onCommit }: PhotoDateFieldsProps) {
  const [draft, setDraft] = useState(() => toDraft(value));
  const incomplete = draft.precision !== "" && !draftDate(draft);

  const update = (next: PhotoDateDraft) => {
    setDraft(next);
    if (!next.precision) return onChange(NO_PHOTO_DATE);
    const date = draftDate(next);
    onChange({ date, date_precision: date ? next.precision : null, date_label: value.date_label });
  };

  return (
    <fieldset
      className="mt-2 text-xs font-medium"
      onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) onCommit(); }}
    >
      <label className="block">
        Date taken
        <select
          className={field}
          value={draft.precision}
          onChange={(event) => update(changePrecision(draft, event.target.value as PhotoDateDraft["precision"]))}
        >
          <option value="">Same as scan ({describeDate(scanDate) ?? "no date"})</option>
          <option value="day">Exact day</option>
          <option value="month">Month</option>
          <option value="season">Season</option>
          <option value="year">Year</option>
          <option value="circa">Circa</option>
        </select>
      </label>
      {draft.precision && (
        <>
          <div className="mt-2 flex gap-2">
            {draft.precision === "day" ? (
              <label className="flex-1">
                Day
                <input
                  type="date"
                  className={field}
                  value={draft.day}
                  onChange={(event) => {
                    const day = event.target.value;
                    update({ ...draft, day, year: day.slice(0, 4), month: day.slice(5, 7) });
                  }}
                />
              </label>
            ) : (
              <>
                {(draft.precision === "month" || draft.precision === "season") && (
                  <label className="flex-1">
                    {draft.precision === "month" ? "Month" : "Season"}
                    <select className={field} value={draft.month} onChange={(event) => update({ ...draft, month: event.target.value })}>
                      <option value="">Choose…</option>
                      {(draft.precision === "month" ? MONTHS : SEASONS).map((item) => (
                        <option key={item.value} value={item.value}>{item.label}</option>
                      ))}
                    </select>
                  </label>
                )}
                <label className="flex-1">
                  Year
                  <input
                    className={field}
                    inputMode="numeric"
                    maxLength={4}
                    placeholder="1952"
                    value={draft.year}
                    onChange={(event) => update({ ...draft, year: event.target.value.trim() })}
                  />
                </label>
              </>
            )}
          </div>
          <label className="mt-2 block">
            Date wording (optional)
            <input
              className={field}
              maxLength={200}
              placeholder="e.g. summer holidays 1952"
              value={value.date_label ?? ""}
              onChange={(event) => onChange({ ...value, date_label: event.target.value || null })}
            />
          </label>
          {incomplete && (
            <p role="status" className="mt-1 font-normal text-amber-700 dark:text-amber-300">
              {value.date_label
                ? "Only the wording is saved until the date is complete."
                : "Complete the date to save it. Until then the scan's date is used."}
            </p>
          )}
        </>
      )}
    </fieldset>
  );
}
