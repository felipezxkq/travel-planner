import { describe, expect, it } from "vitest";

import { dayParts } from "./time";

describe("dayParts", () => {
  it("reads the date as written, without moving it to the viewer's zone", () => {
    expect(dayParts("2030-06-10T23:40:00-11:00")).toEqual({ month: "Jun", day: "10" });
    expect(dayParts("2030-12-01")).toEqual({ month: "Dec", day: "1" });
  });

  it("returns null for text that is not a date", () => {
    expect(dayParts("soon")).toBeNull();
    expect(dayParts("2030-13-01")).toBeNull();
  });
});
