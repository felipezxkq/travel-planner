import { describe, expect, it } from "vitest";

import { absMoney, formatUsd, formatUsdLong, isMoney, isNegativeMoney, moneyProblem, normalizeMoneyInput } from "./money";

describe("isMoney (contract pattern ^(0|[1-9][0-9]*)\\.[0-9]{2}$)", () => {
  it.each(["0.00", "420.00", "1500.05", "999999999999999999.99"])("accepts %s", (value) => {
    expect(isMoney(value)).toBe(true);
  });

  it.each(["420", "420.0", "420.000", "01.00", ".50", "-1.00", "1,500.00", "$1.00", "1e3", " 1.00", ""])(
    "rejects %s",
    (value) => {
      expect(isMoney(value)).toBe(false);
    },
  );
});

describe("normalizeMoneyInput", () => {
  it.each([
    ["1500", "1500.00"],
    ["1500.", "1500.00"],
    ["1500.5", "1500.50"],
    ["1500.50", "1500.50"],
    [".5", "0.50"],
    ["0", "0.00"],
    ["007", "7.00"],
    ["  42  ", "42.00"],
    ["$1,500", "1500.00"],
    ["$ 1,234,567.8", "1234567.80"],
    ["420.00 USD", "420.00"],
  ])("turns %j into %j", (input, expected) => {
    expect(normalizeMoneyInput(input)).toBe(expected);
  });

  it.each(["12.345", "1,5", "1,50.00", "abc", "-5", "1e3", "", "."])(
    "leaves %j alone instead of guessing or rounding",
    (input) => {
      expect(normalizeMoneyInput(input)).toBe(input.trim());
      expect(isMoney(normalizeMoneyInput(input))).toBe(false);
    },
  );

  it("keeps amounts too large for a float exact, because it never converts to a number", () => {
    expect(normalizeMoneyInput("90071992547409931234567.1")).toBe("90071992547409931234567.10");
    // The classic float trap: 0.1 + 0.2. Nothing here adds; the digits are passed through.
    expect(normalizeMoneyInput("0.3")).toBe("0.30");
  });
});

describe("moneyProblem", () => {
  it("accepts a contract amount", () => {
    expect(moneyProblem("1500.00")).toBeNull();
  });

  it("explains each kind of mistake", () => {
    expect(moneyProblem("")).toMatch(/Enter an amount/);
    expect(moneyProblem("-5.00")).toMatch(/negative/);
    expect(moneyProblem("12.345")).toMatch(/two decimals/);
    expect(moneyProblem("abc")).toMatch(/dollars and cents/);
  });
});

describe("display", () => {
  it("formats by string manipulation only", () => {
    expect(formatUsd("420.00")).toBe("$420.00");
    expect(formatUsd("0.05")).toBe("$0.05");
    expect(formatUsd("1500.00")).toBe("$1,500.00");
    expect(formatUsd("1234567.89")).toBe("$1,234,567.89");
    expect(formatUsd("-35.50")).toBe("-$35.50");
    expect(formatUsd("90071992547409931234567.10")).toBe("$90,071,992,547,409,931,234,567.10");
    expect(formatUsdLong("420.00")).toBe("420.00 USD");
  });

  it("shows an unexpected value as received instead of inventing a number", () => {
    expect(formatUsd("n/a")).toBe("n/a");
    expect(formatUsd("420")).toBe("420");
  });

  it("handles the sign of a remaining budget", () => {
    expect(absMoney("-35.50")).toBe("35.50");
    expect(absMoney("35.50")).toBe("35.50");
    expect(isNegativeMoney("-35.50")).toBe(true);
    expect(isNegativeMoney("35.50")).toBe(false);
    expect(isNegativeMoney("-0.00")).toBe(false);
  });
});
