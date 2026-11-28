import { describe, expect, it } from "vitest";

import { parseRoute, tripHref } from "./router";
import { toSearchBody, validateSearchForm } from "./search";
import type { SearchFormValues } from "./search";
import { currentAgeSeconds, formatAge, formatLocalOffset } from "./time";
import { changedDetails, mergeProblems, parseDestinations, toTripDetails, validateTripForm } from "./tripForm";
import type { TripFormValues } from "./tripForm";

const valid: TripFormValues = {
  name: " Lisbon week ",
  destinations: "Lisbon, Porto ,,",
  starts_on: "2026-06-01",
  ends_on: "2026-06-07",
  travelers: "3",
  budget: "1500",
};

describe("trip form", () => {
  it("parses destinations separated by commas", () => {
    expect(parseDestinations("Lisbon, Porto ,,")).toEqual(["Lisbon", "Porto"]);
    expect(parseDestinations(" , ")).toEqual([]);
  });

  it("accepts a complete form and builds the API body with a contract money string", () => {
    expect(validateTripForm(valid)).toEqual({});
    expect(toTripDetails(valid)).toEqual({
      name: "Lisbon week",
      destinations: ["Lisbon", "Porto"],
      starts_on: "2026-06-01",
      ends_on: "2026-06-07",
      travelers: 3,
      budget: "1500.00",
    });
  });

  it("reports every incomplete or invalid input instead of sending it", () => {
    const problems = validateTripForm({ name: " ", destinations: "", starts_on: "", ends_on: "", travelers: "0", budget: "12.345" });
    expect(Object.keys(problems).sort()).toEqual(["budget", "destinations", "ends_on", "name", "starts_on", "travelers"]);
  });

  it("rejects an end date before the start date and out-of-range travelers", () => {
    expect(validateTripForm({ ...valid, ends_on: "2026-05-31" }).ends_on).toMatch(/before the start/);
    expect(validateTripForm({ ...valid, travelers: "21" }).travelers).toBeDefined();
    expect(validateTripForm({ ...valid, travelers: "2.5" }).travelers).toBeDefined();
  });

  it("sends only the fields the user changed", () => {
    const base = toTripDetails(valid);
    expect(changedDetails(base, base)).toEqual({});
    expect(changedDetails(base, { ...base, budget: "1600.00", destinations: ["Lisbon"] })).toEqual({
      budget: "1600.00",
      destinations: ["Lisbon"],
    });
  });

  it("merges client and server problems per field, including nested server paths", () => {
    const merged = mergeProblems({ budget: "Enter the amount" }, [
      { field: "destinations.0", problem: "too short" },
      { field: "budget", problem: "String should match pattern" },
      { field: "request", problem: "something else" },
    ]);
    expect(merged).toEqual({
      destinations: ["too short"],
      budget: ["Enter the amount", "String should match pattern"],
    });
  });
});

describe("search form", () => {
  const base: SearchFormValues = {
    category: "accommodation",
    destination: " Lisbon ",
    origin: "",
    starts_on: "",
    ends_on: "",
    travelers: "",
    max_price: "",
    text: "",
    fresh: false,
  };

  it("reuses recent results unless the user asked to bypass the cache", () => {
    expect(toSearchBody(base).fresh).toBe(false);
    expect(toSearchBody({ ...base, fresh: true }).fresh).toBe(true);
  });

  it("requires an origin for transport only", () => {
    expect(validateSearchForm(base)).toEqual({});
    expect(validateSearchForm({ ...base, category: "transport" }).origin).toMatch(/origin/);
    expect(validateSearchForm({ ...base, category: "transport", origin: "Madrid" })).toEqual({});
  });

  it("omits empty optional fields so the backend applies the trip's defaults", () => {
    expect(toSearchBody(base)).toEqual({ category: "accommodation", destination: "Lisbon", fresh: false });
    expect(toSearchBody({ ...base, travelers: "2", max_price: "300", text: " pool ", starts_on: "2026-06-01" })).toEqual({
      category: "accommodation",
      destination: "Lisbon",
      fresh: false,
      travelers: 2,
      max_price: "300.00",
      text: "pool",
      starts_on: "2026-06-01",
    });
  });

  it("validates the optional maximum price as money", () => {
    expect(validateSearchForm({ ...base, max_price: "12.345" }).max_price).toBeDefined();
    expect(validateSearchForm({ ...base, max_price: "300" }).max_price).toBeUndefined();
  });
});

describe("routing and time helpers", () => {
  it("parses the two routes", () => {
    expect(parseRoute("")).toEqual({ name: "trips" });
    expect(parseRoute("#/")).toEqual({ name: "trips" });
    expect(parseRoute("#/trips/abc-123")).toEqual({ name: "trip", tripId: "abc-123" });
    expect(parseRoute(tripHref("a b"))).toEqual({ name: "trip", tripId: "a b" });
    expect(parseRoute("#/trips/%E0%A4%A")).toEqual({ name: "trips" });
  });

  it("shows offer times in destination time, as written by the provider", () => {
    expect(formatLocalOffset("2026-06-01T09:00:00+02:00")).toBe("2026-06-01 09:00 (UTC+02:00)");
    expect(formatLocalOffset("2026-06-01T09:00:00Z")).toBe("2026-06-01 09:00 (UTC)");
    expect(formatLocalOffset("2026-06-01T09:00:00.000-0300")).toBe("2026-06-01 09:00 (UTC-0300)");
    expect(formatLocalOffset("tomorrow")).toBe("tomorrow");
  });

  it("ages a result from the server-reported age plus local elapsed time", () => {
    expect(currentAgeSeconds(12, 1_000_000, 1_000_000)).toBe(12);
    expect(currentAgeSeconds(12, 1_000_000, 1_030_500)).toBe(42);
    expect(currentAgeSeconds(12, 1_000_000, 999_000)).toBe(12);
    expect(formatAge(12)).toBe("12 s ago");
    expect(formatAge(185)).toBe("3 min ago");
    expect(formatAge(7300)).toBe("2 h ago");
  });
});
