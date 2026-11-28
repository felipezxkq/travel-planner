import type { ReactNode } from "react";

import { moneyProblem, normalizeMoneyInput } from "../lib/money";

interface FieldProps {
  id: string;
  label: string;
  hint?: string;
  problems?: string[];
  children: ReactNode;
}

/** A labelled form control with its hint and its problems right below it. */
export function Field({ id, label, hint, problems = [], children }: FieldProps) {
  return (
    <div className={problems.length > 0 ? "field field-invalid" : "field"}>
      <label htmlFor={id}>{label}</label>
      {children}
      {hint && (
        <small id={`${id}-hint`} className="muted">
          {hint}
        </small>
      )}
      {problems.map((problem, index) => (
        <small key={index} className="field-problem" role="alert">
          {problem}
        </small>
      ))}
    </div>
  );
}

interface MoneyInputProps {
  id: string;
  value: string;
  onChange: (value: string) => void;
  required?: boolean;
  invalid?: boolean;
  disabled?: boolean;
}

/**
 * Text input for a USD amount. The value stays a string end to end: on blur "1500" becomes
 * "1500.00" by string manipulation, and nothing is ever parsed into a number or rounded.
 */
export function MoneyInput({ id, value, onChange, required, invalid, disabled }: MoneyInputProps) {
  return (
    <span className="money-input">
      <span aria-hidden="true">$</span>
      <input
        id={id}
        type="text"
        inputMode="decimal"
        autoComplete="off"
        placeholder="0.00"
        value={value}
        required={required}
        disabled={disabled}
        aria-invalid={invalid || undefined}
        aria-describedby={`${id}-hint`}
        onChange={(event) => onChange(event.target.value)}
        onBlur={(event) => onChange(normalizeMoneyInput(event.target.value))}
      />
      <span aria-hidden="true">USD</span>
    </span>
  );
}

/** Problem with a money field as typed (after the same normalisation blur applies), or null. */
export function moneyFieldProblem(value: string, required: boolean): string | null {
  if (!required && value.trim() === "") {
    return null;
  }
  return moneyProblem(normalizeMoneyInput(value));
}
