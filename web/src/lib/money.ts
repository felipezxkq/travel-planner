/**
 * Money helpers. Money on the wire is always a USD string with exactly two decimals
 * (for example "420.00"). The backend computes every total; the frontend only displays
 * and validates. Everything here is string manipulation: a money value is never turned
 * into a number, so no float can ever touch an amount.
 */

/** Contract pattern for a nonnegative amount (same as the backend's `MoneyIn`). */
export const MONEY_PATTERN = /^(0|[1-9][0-9]*)\.[0-9]{2}$/;

/** Output-only pattern for differences such as the remaining budget, which may be negative. */
export const SIGNED_MONEY_PATTERN = /^-?(0|[1-9][0-9]*)\.[0-9]{2}$/;

export function isMoney(value: string): boolean {
  return MONEY_PATTERN.test(value);
}

/**
 * Turn what a person typed into the contract string when the intent is unambiguous:
 * "1500" -> "1500.00", "1500.5" -> "1500.50", "$1,500" -> "1500.00", ".5" -> "0.50".
 * Anything that would need rounding or guessing ("12.345", "1,5", "abc") is returned
 * trimmed but otherwise unchanged, so validation can report it.
 */
export function normalizeMoneyInput(raw: string): string {
  const trimmed = raw.trim();
  let text = trimmed.replace(/^\$\s*/, "").replace(/\s*USD$/i, "");
  // Thousands separators are accepted only in the conventional 1,234,567 grouping.
  if (/^[0-9]{1,3}(,[0-9]{3})+(\.[0-9]*)?$/.test(text)) {
    text = text.replace(/,/g, "");
  }
  const match = /^([0-9]*)(?:\.([0-9]{0,2}))?$/.exec(text);
  if (!match || text === "" || text === ".") {
    return trimmed;
  }
  const whole = (match[1] ?? "").replace(/^0+(?=[0-9])/, "") || "0";
  const cents = (match[2] ?? "").padEnd(2, "0");
  return `${whole}.${cents}`;
}

/** A message that tells the user how to fix the amount, or null when it is valid. */
export function moneyProblem(value: string): string | null {
  const text = value.trim();
  if (text === "") {
    return "Enter an amount in USD, for example 1500.00.";
  }
  if (text.startsWith("-")) {
    return "The amount cannot be negative.";
  }
  if (/^[0-9]+\.[0-9]{3,}$/.test(text)) {
    return "Use at most two decimals, for example 1500.00. Amounts are never rounded for you.";
  }
  if (!isMoney(text)) {
    return "Enter the amount as dollars and cents, for example 1500.00.";
  }
  return null;
}

function group(whole: string): string {
  return whole.replace(/\B(?=([0-9]{3})+$)/g, ",");
}

/** "420.00" -> "$420.00", "1500.00" -> "$1,500.00", "-35.50" -> "-$35.50". Unknown shapes are shown as received. */
export function formatUsd(amount: string): string {
  if (!SIGNED_MONEY_PATTERN.test(amount)) {
    return amount;
  }
  const negative = amount.startsWith("-");
  const [whole = "0", cents = "00"] = (negative ? amount.slice(1) : amount).split(".");
  return `${negative ? "-" : ""}$${group(whole)}.${cents}`;
}

/** "420.00" -> "420.00 USD" (the long form used in tables). */
export function formatUsdLong(amount: string): string {
  return `${amount} USD`;
}

export function isNegativeMoney(amount: string): boolean {
  return amount.startsWith("-") && !/^-0\.00$/.test(amount);
}

/** Drop the sign of a signed amount: "-35.50" -> "35.50". Used for "over budget by $35.50". */
export function absMoney(amount: string): string {
  return amount.startsWith("-") ? amount.slice(1) : amount;
}

function cents(amount: string): bigint | null {
  if (!SIGNED_MONEY_PATTERN.test(amount)) {
    return null;
  }
  return BigInt(amount.replace(".", ""));
}

/**
 * How large `part` is relative to `whole`, as a percentage from 0 to 100 with one decimal,
 * for drawing a bar. It is a proportion, never an amount: no figure shown to the user is
 * derived from it. Integer arithmetic on cents, so the result is exact to the tenth it keeps.
 */
export function moneyShare(part: string, whole: string): number {
  const partCents = cents(part);
  const wholeCents = cents(whole);
  if (partCents === null || wholeCents === null || wholeCents <= 0n || partCents <= 0n) {
    return 0;
  }
  const perMille = (partCents * 1000n) / wholeCents;
  return Number(perMille > 1000n ? 1000n : perMille) / 10;
}

/** The larger of two amounts, as its original string. Unknown shapes lose to known ones. */
export function maxMoney(a: string, b: string): string {
  const aCents = cents(a);
  const bCents = cents(b);
  if (aCents === null) {
    return b;
  }
  if (bCents === null) {
    return a;
  }
  return aCents >= bCents ? a : b;
}
