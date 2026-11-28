import { describe, expect, it } from "vitest";

import { ApiError, NetworkError, apiErrorFrom, describeError, hasCode, isStatus, problemsFor, unmatchedProblems } from "./errors";

describe("apiErrorFrom", () => {
  it("keeps the backend envelope {code, message, details, request_id}", () => {
    const error = apiErrorFrom(409, {
      code: "TERMS_CHANGED",
      message: "The terms changed since you reviewed them.",
      details: { current_price: "450.00" },
      request_id: "req-123",
    });
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(409);
    expect(error.code).toBe("TERMS_CHANGED");
    expect(error.message).toBe("The terms changed since you reviewed them.");
    expect(error.details).toEqual({ current_price: "450.00" });
    expect(error.requestId).toBe("req-123");
  });

  it("turns a non-envelope body (a proxy's HTML 502) into an understandable error", () => {
    const error = apiErrorFrom(502, "<html>Bad Gateway</html>", "req-9");
    expect(error.code).toBe("HTTP_502");
    expect(error.message).toMatch(/HTTP 502/);
    expect(error.requestId).toBe("req-9");
  });

  it("falls back to the X-Request-Id header when the body has no request id", () => {
    expect(apiErrorFrom(500, { code: "X", message: "m" }, "req-h").requestId).toBe("req-h");
  });
});

describe("describeError", () => {
  it("EDIT_CONFLICT: says the change was not saved and lists who changed what", () => {
    const info = describeError(
      apiErrorFrom(409, {
        code: "EDIT_CONFLICT",
        message: "Your change was not saved: the itinerary order changed after you loaded the trip.",
        details: {
          your_base_seq: 4,
          current_seq: 6,
          changes: [
            { seq: 5, by: "Bea", kind: "item_added", summary: "Added Museum tour", at: "2026-06-01T10:00:00+00:00" },
            { seq: 6, by: "Caio", kind: "reorder", summary: "Reordered the itinerary", at: "2026-06-01T10:01:00+00:00" },
          ],
        },
        request_id: "req-1",
      }),
    );
    expect(info.kind).toBe("conflict");
    expect(info.title).toBe("Your change was not saved");
    expect(info.message).toMatch(/not saved/);
    expect(info.requestId).toBe("req-1");
    expect(info.changes).toEqual([
      { seq: 5, by: "Bea", kind: "item_added", summary: "Added Museum tour", at: "2026-06-01T10:00:00+00:00" },
      { seq: 6, by: "Caio", kind: "reorder", summary: "Reordered the itinerary", at: "2026-06-01T10:01:00+00:00" },
    ]);
    expect(info.retryable).toBe(false);
  });

  it("EDIT_CONFLICT without a change list still renders as a conflict", () => {
    const info = describeError(apiErrorFrom(409, { code: "EDIT_CONFLICT", message: "Removed meanwhile.", details: { current_seq: 9 }, request_id: "r" }));
    expect(info.kind).toBe("conflict");
    expect(info.changes).toEqual([]);
  });

  it("tolerates malformed change entries", () => {
    const info = describeError(
      apiErrorFrom(409, { code: "EDIT_CONFLICT", message: "m", details: { changes: [null, "x", { seq: "7" }] }, request_id: "r" }),
    );
    expect(info.changes).toEqual([{ seq: null, by: "Someone", kind: "change", summary: "", at: null }]);
  });

  it("other 409 codes are not edit conflicts", () => {
    const info = describeError(apiErrorFrom(409, { code: "QUOTE_EXPIRED", message: "The quote you reviewed has expired.", request_id: "r" }));
    expect(info.kind).toBe("other");
    expect(info.message).toBe("The quote you reviewed has expired.");
  });

  it("VALIDATION_ERROR: exposes the per-field problems", () => {
    const info = describeError(
      apiErrorFrom(422, {
        code: "VALIDATION_ERROR",
        message: "Nothing was saved. Fix these and try again: budget: bad",
        details: {
          fields: [
            { field: "budget", problem: "String should match pattern" },
            { field: "destinations.0", problem: "String should have at least 1 character" },
            { field: "request", problem: "ends_on must not be before starts_on" },
          ],
        },
        request_id: "req-2",
      }),
    );
    expect(info.kind).toBe("validation");
    expect(info.title).toBe("Nothing was saved");
    expect(problemsFor(info.fields, "budget")).toEqual(["String should match pattern"]);
    expect(problemsFor(info.fields, "destinations")).toEqual(["String should have at least 1 character"]);
    expect(problemsFor(info.fields, "name")).toEqual([]);
    expect(unmatchedProblems(info.fields, ["budget", "destinations"])).toEqual([
      { field: "request", problem: "ends_on must not be before starts_on" },
    ]);
  });

  it("classifies 401, 403 and 404", () => {
    expect(describeError(apiErrorFrom(401, { code: "UNAUTHENTICATED", message: "Sign in to continue.", request_id: "r" })).kind).toBe("unauthenticated");
    expect(describeError(apiErrorFrom(403, { code: "FORBIDDEN", message: "view-only", request_id: "r" })).kind).toBe("forbidden");
    expect(describeError(apiErrorFrom(404, { code: "NOT_FOUND", message: "Trip not found.", request_id: "r" })).kind).toBe("not_found");
  });

  it("marks provider trouble as something the user may try again, without retrying itself", () => {
    for (const status of [429, 503, 504]) {
      expect(describeError(apiErrorFrom(status, { code: "PROVIDER", message: "m", request_id: "r" })).retryable).toBe(true);
    }
  });

  it("describes a request that got no response", () => {
    const info = describeError(new NetworkError("The server could not be reached."));
    expect(info.kind).toBe("network");
    expect(info.requestId).toBeNull();
    expect(info.message).toBe("The server could not be reached.");
    expect(describeError(new NetworkError("slow", { timedOut: true })).title).toBe("No answer in time");
  });

  it("never throws on unknown values", () => {
    expect(describeError(undefined).kind).toBe("other");
    expect(describeError("boom").message).toMatch(/unexpected/);
    expect(describeError(new Error("bug")).message).toBe("bug");
  });
});

describe("predicates", () => {
  const error = apiErrorFrom(409, { code: "BOOKING_EXISTS", message: "m", request_id: "r" });
  it("isStatus / hasCode", () => {
    expect(isStatus(error, 409)).toBe(true);
    expect(isStatus(error, 404)).toBe(false);
    expect(isStatus(new Error("x"), 409)).toBe(false);
    expect(hasCode(error, "TERMS_CHANGED", "BOOKING_EXISTS")).toBe(true);
    expect(hasCode(error, "QUOTE_EXPIRED")).toBe(false);
  });
});
