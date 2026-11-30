/** Display helpers for times. Pure functions; the current time is always passed in. */

const dateTime = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

const timeOnly = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });

/** An instant (UTC timestamp from the API) in the viewer's own time zone. */
export function formatInstant(iso: string | null | undefined): string {
  if (!iso) {
    return "–";
  }
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : dateTime.format(date);
}

export function formatClock(iso: string | null | undefined): string {
  if (!iso) {
    return "–";
  }
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : timeOnly.format(date);
}

/**
 * Offer and itinerary times arrive with the provider's destination-local offset
 * ("2026-06-01T09:00:00+02:00"). They are shown as written, in destination time, instead
 * of being converted to the viewer's zone: "2026-06-01 09:00 (UTC+02:00)".
 */
export function formatLocalOffset(value: string): string {
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/.exec(value);
  if (!match) {
    return value;
  }
  const [, day, time, offset] = match;
  if (!offset) {
    return `${day} ${time}`;
  }
  return `${day} ${time} (${offset === "Z" ? "UTC" : `UTC${offset}`})`;
}

/** "12 s", "3 min", "2 h", "4 d" for a nonnegative number of seconds. */
export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) {
    return `${s} s`;
  }
  if (s < 3600) {
    return `${Math.floor(s / 60)} min`;
  }
  if (s < 86400) {
    return `${Math.floor(s / 3600)} h`;
  }
  return `${Math.floor(s / 86400)} d`;
}

export function formatAge(seconds: number): string {
  return `${formatDuration(seconds)} ago`;
}

/**
 * Age of a server result now, without trusting the browser clock to match the server's:
 * the age the server reported plus the time elapsed locally since the response arrived.
 */
export function currentAgeSeconds(reportedAgeSeconds: number, receivedAtMs: number, nowMs: number): number {
  return Math.max(0, reportedAgeSeconds) + Math.max(0, Math.floor((nowMs - receivedAtMs) / 1000));
}

/** "2026-06-01" -> shown as written; trip dates are calendar dates without a time zone. */
export function formatDateRange(startsOn: string, endsOn: string): string {
  return startsOn === endsOn ? startsOn : `${startsOn} to ${endsOn}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/**
 * Month and day of a date or date-time as written ("2030-06-10T07:40:00+01:00" -> Jun, 10),
 * with no conversion to the viewer's zone. Null when the text does not start with a date.
 */
export function dayParts(value: string): { month: string; day: string } | null {
  const match = /^\d{4}-(\d{2})-(\d{2})/.exec(value);
  const month = match ? MONTHS[Number(match[1]) - 1] : undefined;
  if (!match || !month) {
    return null;
  }
  return { month, day: String(Number(match[2])) };
}
