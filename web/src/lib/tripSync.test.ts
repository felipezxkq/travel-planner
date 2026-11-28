import { describe, expect, it } from "vitest";

import {
  RECYCLE_MIN_INTERVAL_MS,
  connectionLabel,
  initialSyncState,
  isLive,
  parseHintData,
  reconnectDelayMs,
  syncReducer,
} from "./tripSync";
import type { SyncEvent, SyncState } from "./tripSync";

function run(events: SyncEvent[], from: SyncState = initialSyncState): SyncState {
  return events.reduce(syncReducer, from);
}

describe("syncReducer: events are hints, the snapshot is refetched", () => {
  it("starts connecting and has not asked for a refetch", () => {
    expect(initialSyncState.connection).toBe("connecting");
    expect(initialSyncState.refetchToken).toBe(0);
  });

  it("refetches on open and on hello, and becomes live", () => {
    const state = run([{ type: "open" }, { type: "hello", seq: 12 }]);
    expect(state.connection).toBe("live");
    expect(state.refetchToken).toBe(2);
    expect(state.helloSeq).toBe(12);
    expect(state.opens).toBe(1);
  });

  it("refetches on every change hint, whatever its kind (the hint carries no data)", () => {
    const live = run([{ type: "open" }, { type: "hello", seq: 1 }]);
    const state = run(
      [
        { type: "change", kind: "items" },
        { type: "change", kind: "booking" },
        { type: "change", kind: null },
      ],
      live,
    );
    expect(state.refetchToken).toBe(live.refetchToken + 3);
  });

  it("recovers after a disconnect without knowing which hints were missed", () => {
    const live = run([{ type: "open" }, { type: "hello", seq: 3 }]);
    const dropped = syncReducer(live, { type: "error", gaveUp: false });
    expect(dropped.connection).toBe("reconnecting");
    expect(dropped.failures).toBe(1);
    // No refetch is tied to the error itself: the browser is retrying and the timer covers the gap.
    expect(dropped.refetchToken).toBe(live.refetchToken);

    // The reopened stream refetches unconditionally: no hint needs to have been received.
    const reopened = syncReducer(dropped, { type: "open" });
    expect(reopened.connection).toBe("live");
    expect(reopened.failures).toBe(0);
    expect(reopened.opens).toBe(2);
    expect(reopened.refetchToken).toBe(live.refetchToken + 1);
  });

  it("asks the API directly when the stream is refused (the browser gave up)", () => {
    const live = run([{ type: "open" }]);
    const refused = syncReducer(live, { type: "error", gaveUp: true });
    expect(refused.connection).toBe("reconnecting");
    expect(refused.refetchToken).toBe(live.refetchToken + 1);
  });

  it("refetches on window focus and when the network comes back, even while disconnected", () => {
    const dropped = run([{ type: "open" }, { type: "error", gaveUp: false }]);
    const state = run([{ type: "focus" }, { type: "online" }], dropped);
    expect(state.refetchToken).toBe(dropped.refetchToken + 2);
    expect(state.connection).toBe("reconnecting");
  });

  it("revoked is terminal: later events neither refetch nor look live", () => {
    const revoked = run([{ type: "open" }, { type: "revoked" }]);
    expect(revoked.revoked).toBe(true);
    const after = run(
      [{ type: "open" }, { type: "hello", seq: 9 }, { type: "change", kind: "items" }, { type: "focus" }],
      revoked,
    );
    expect(after).toEqual(revoked);
    expect(connectionLabel(after)).toBe("Access ended");
  });

  it("reset starts over after access ended, and refetches", () => {
    const revoked = run([{ type: "open" }, { type: "revoked" }]);
    const reset = syncReducer(revoked, { type: "reset" });
    expect(reset.revoked).toBe(false);
    expect(reset.connection).toBe("connecting");
    expect(reset.refetchToken).toBe(revoked.refetchToken + 1);
  });

  it("replaces a stream that claims to be open while the API is failing, at a bounded rate", () => {
    const live = run([{ type: "open" }, { type: "hello", seq: 3 }]);
    const failed = syncReducer(live, { type: "fetch_failed", at: 100_000 });
    expect(failed.connection).toBe("reconnecting");
    expect(failed.streamEpoch).toBe(live.streamEpoch + 1);
    // It never asks for a refetch itself: that would loop while the API keeps failing.
    expect(failed.refetchToken).toBe(live.refetchToken);

    // The new stream opens, the API fails again right away: no second replacement yet.
    const reopened = syncReducer(failed, { type: "open" });
    const again = syncReducer(reopened, { type: "fetch_failed", at: 100_000 + RECYCLE_MIN_INTERVAL_MS - 1 });
    expect(again.streamEpoch).toBe(failed.streamEpoch);
    const later = syncReducer(reopened, { type: "fetch_failed", at: 100_000 + RECYCLE_MIN_INTERVAL_MS });
    expect(later.streamEpoch).toBe(failed.streamEpoch + 1);
  });

  it("leaves a stream that is already reconnecting alone when a refetch fails", () => {
    const dropped = run([{ type: "open" }, { type: "error", gaveUp: true }]);
    expect(syncReducer(dropped, { type: "fetch_failed", at: 5 })).toBe(dropped);
  });

  it("does not mutate the previous state", () => {
    const before = { ...initialSyncState };
    syncReducer(initialSyncState, { type: "open" });
    expect(initialSyncState).toEqual(before);
  });
});

describe("reconnectDelayMs", () => {
  it("backs off 1 s, 2 s, 4 s, 8 s and stays capped at 15 s", () => {
    expect([0, 1, 2, 3, 4, 5, 6, 50].map(reconnectDelayMs)).toEqual([1000, 1000, 2000, 4000, 8000, 15000, 15000, 15000]);
  });
});

describe("parseHintData", () => {
  it("reads the JSON object of a hint", () => {
    expect(parseHintData('{"seq": 7}')).toEqual({ seq: 7 });
    expect(parseHintData('{"kind":"items"}')).toEqual({ kind: "items" });
  });

  it("ignores malformed data instead of failing: a hint only triggers a refetch", () => {
    expect(parseHintData("not json")).toEqual({});
    expect(parseHintData("[1,2]")).toEqual({});
    expect(parseHintData("")).toEqual({});
    expect(parseHintData(undefined)).toEqual({});
  });
});

describe("connectionLabel", () => {
  it("names each state in words", () => {
    expect(connectionLabel(initialSyncState)).toBe("Connecting…");
    expect(connectionLabel(run([{ type: "open" }]))).toBe("Live");
    expect(connectionLabel(run([{ type: "open" }, { type: "error", gaveUp: false }]))).toBe("Reconnecting…");
  });

  it("is not live when the last refetch failed, even with the stream open", () => {
    const open = run([{ type: "open" }]);
    expect(isLive(open)).toBe(true);
    expect(isLive(open, true)).toBe(false);
    expect(connectionLabel(open, true)).toBe("Reconnecting…");
    expect(isLive(initialSyncState)).toBe(false);
  });
});
