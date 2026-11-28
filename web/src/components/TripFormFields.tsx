import { Field, MoneyInput } from "./Field";
import type { TripFormField, TripFormValues } from "../lib/tripForm";

interface Props {
  idPrefix: string;
  values: TripFormValues;
  onChange: (values: TripFormValues) => void;
  /** Problems per field: client-side checks and the server's 422 details, already merged. */
  problems: Partial<Record<TripFormField, string[]>>;
  disabled?: boolean;
}

/** The inputs shared by "New trip" and "Edit details". */
export function TripFormFields({ idPrefix, values, onChange, problems, disabled }: Props) {
  const set = (field: TripFormField) => (value: string) => onChange({ ...values, [field]: value });
  const id = (field: TripFormField) => `${idPrefix}-${field}`;
  return (
    <div className="form-grid">
      <Field id={id("name")} label="Trip name" problems={problems.name}>
        <input
          id={id("name")}
          type="text"
          value={values.name}
          maxLength={200}
          required
          disabled={disabled}
          onChange={(event) => set("name")(event.target.value)}
        />
      </Field>
      <Field
        id={id("destinations")}
        label="Destinations"
        hint="One or more, separated by commas. Example: Lisbon, Porto"
        problems={problems.destinations}
      >
        <input
          id={id("destinations")}
          type="text"
          value={values.destinations}
          required
          disabled={disabled}
          aria-describedby={`${id("destinations")}-hint`}
          onChange={(event) => set("destinations")(event.target.value)}
        />
      </Field>
      <Field id={id("starts_on")} label="Start date" problems={problems.starts_on}>
        <input
          id={id("starts_on")}
          type="date"
          value={values.starts_on}
          required
          disabled={disabled}
          onChange={(event) => set("starts_on")(event.target.value)}
        />
      </Field>
      <Field id={id("ends_on")} label="End date" problems={problems.ends_on}>
        <input
          id={id("ends_on")}
          type="date"
          value={values.ends_on}
          min={values.starts_on || undefined}
          required
          disabled={disabled}
          onChange={(event) => set("ends_on")(event.target.value)}
        />
      </Field>
      <Field id={id("travelers")} label="Travelers" hint="1 to 20" problems={problems.travelers}>
        <input
          id={id("travelers")}
          type="number"
          inputMode="numeric"
          min={1}
          max={20}
          step={1}
          value={values.travelers}
          required
          disabled={disabled}
          aria-describedby={`${id("travelers")}-hint`}
          onChange={(event) => set("travelers")(event.target.value)}
        />
      </Field>
      <Field
        id={id("budget")}
        label="Budget for the whole trip"
        hint="US dollars with two decimals, for example 1500.00"
        problems={problems.budget}
      >
        <MoneyInput
          id={id("budget")}
          value={values.budget}
          onChange={set("budget")}
          required
          disabled={disabled}
          invalid={(problems.budget?.length ?? 0) > 0}
        />
      </Field>
    </div>
  );
}
