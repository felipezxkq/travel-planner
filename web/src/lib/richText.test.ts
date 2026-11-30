import { describe, expect, it } from "vitest";

import { richTokens } from "./richText";

describe("richTokens", () => {
  it("marks bold and code and keeps everything else as written", () => {
    expect(richTokens("There are **$450.00 remaining** for `offer-activity-007`.")).toEqual([
      { kind: "text", text: "There are " },
      { kind: "strong", text: "$450.00 remaining" },
      { kind: "text", text: " for " },
      { kind: "code", text: "offer-activity-007" },
      { kind: "text", text: "." },
    ]);
  });

  it("leaves incomplete or multi-line markers untouched", () => {
    expect(richTokens("2 ** 3 and a lone ` tick")).toEqual([{ kind: "text", text: "2 ** 3 and a lone ` tick" }]);
    expect(richTokens("**open\nclose**")).toEqual([{ kind: "text", text: "**open\nclose**" }]);
  });

  it("never produces markup: angle brackets stay text", () => {
    expect(richTokens("**<img src=x onerror=alert(1)>**")).toEqual([
      { kind: "strong", text: "<img src=x onerror=alert(1)>" },
    ]);
  });

  it("returns nothing for empty text", () => {
    expect(richTokens("")).toEqual([]);
  });
});
