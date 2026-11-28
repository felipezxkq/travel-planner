/**
 * Error mapping. Every backend error is the envelope `{code, message, details?, request_id}`.
 * `describeError` turns whatever was thrown into one shape the UI can render: the message for
 * the user, the request id for diagnosis, and the structured parts of the two errors that need
 * their own presentation (edit conflicts and field validation).
 */

export interface ErrorBody {
  code: string;
  message: string;
  details?: Record<string, unknown> | null;
  request_id: string;
}

/** An HTTP error response from the application (any non-2xx status). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown> | null;
  readonly requestId: string | null;

  constructor(status: number, body: { code: string; message: string; details?: Record<string, unknown> | null; request_id?: string | null }) {
    super(body.message);
    this.name = "ApiError";
    this.status = status;
    this.code = body.code;
    this.details = body.details ?? null;
    this.requestId = body.request_id ?? null;
  }
}

/** The request never produced an HTTP response (offline, DNS, connection reset, aborted by a timeout). */
export class NetworkError extends Error {
  readonly timedOut: boolean;

  constructor(message: string, options: { timedOut?: boolean } = {}) {
    super(message);
    this.name = "NetworkError";
    this.timedOut = options.timedOut ?? false;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Build an ApiError from a response status and its parsed body. A body that is not the
 * envelope (for example an HTML 502 page from a proxy) still becomes an understandable error.
 */
export function apiErrorFrom(status: number, body: unknown, requestIdHeader: string | null = null): ApiError {
  if (isRecord(body) && typeof body.code === "string" && typeof body.message === "string") {
    return new ApiError(status, {
      code: body.code,
      message: body.message,
      details: isRecord(body.details) ? body.details : null,
      request_id: typeof body.request_id === "string" ? body.request_id : requestIdHeader,
    });
  }
  return new ApiError(status, {
    code: `HTTP_${status}`,
    message:
      status >= 500
        ? `The server could not handle the request (HTTP ${status}). Nothing was confirmed; try again in a moment.`
        : `The request was refused (HTTP ${status}).`,
    request_id: requestIdHeader,
  });
}

export interface ConflictChange {
  seq: number | null;
  by: string;
  kind: string;
  summary: string;
  at: string | null;
}

export interface FieldProblem {
  field: string;
  problem: string;
}

export type ErrorKind = "conflict" | "validation" | "unauthenticated" | "forbidden" | "not_found" | "network" | "other";

export interface ErrorInfo {
  kind: ErrorKind;
  /** Short heading. For a conflict it states plainly that nothing was saved. */
  title: string;
  /** The backend's message, shown verbatim whenever there is one. */
  message: string;
  code: string | null;
  status: number | null;
  requestId: string | null;
  /** EDIT_CONFLICT: what other people changed since the version the user was looking at. */
  changes: ConflictChange[];
  /** VALIDATION_ERROR: problems per field. */
  fields: FieldProblem[];
  /** PROVIDER_RATE_LIMITED and similar: no automatic retry happens; this is only shown. */
  retryable: boolean;
}

function parseChanges(details: Record<string, unknown> | null): ConflictChange[] {
  const raw = details?.changes;
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw.filter(isRecord).map((entry) => ({
    seq: typeof entry.seq === "number" ? entry.seq : null,
    by: typeof entry.by === "string" && entry.by ? entry.by : "Someone",
    kind: typeof entry.kind === "string" ? entry.kind : "change",
    summary: typeof entry.summary === "string" ? entry.summary : "",
    at: typeof entry.at === "string" ? entry.at : null,
  }));
}

function parseFields(details: Record<string, unknown> | null): FieldProblem[] {
  const raw = details?.fields;
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw
    .filter(isRecord)
    .filter((entry) => typeof entry.problem === "string")
    .map((entry) => ({
      field: typeof entry.field === "string" && entry.field ? entry.field : "request",
      problem: entry.problem as string,
    }));
}

const TITLES: Record<number, string> = {
  401: "You are signed out",
  403: "Not allowed",
  404: "Not found",
  409: "This could not be done",
  422: "Nothing was saved",
  429: "The provider is busy",
  503: "The provider is unavailable",
  504: "The provider did not answer in time",
};

export function describeError(error: unknown): ErrorInfo {
  if (error instanceof ApiError) {
    const base = {
      message: error.message,
      code: error.code,
      status: error.status,
      requestId: error.requestId,
      changes: [] as ConflictChange[],
      fields: [] as FieldProblem[],
      retryable: error.status === 429 || error.status === 503 || error.status === 504,
    };
    if (error.code === "EDIT_CONFLICT") {
      return { ...base, kind: "conflict", title: "Your change was not saved", changes: parseChanges(error.details) };
    }
    if (error.status === 422 || error.code === "VALIDATION_ERROR") {
      return { ...base, kind: "validation", title: "Nothing was saved", fields: parseFields(error.details) };
    }
    if (error.status === 401) {
      return { ...base, kind: "unauthenticated", title: TITLES[401] ?? "" };
    }
    if (error.status === 403) {
      return { ...base, kind: "forbidden", title: TITLES[403] ?? "" };
    }
    if (error.status === 404) {
      return { ...base, kind: "not_found", title: TITLES[404] ?? "" };
    }
    return { ...base, kind: "other", title: TITLES[error.status] ?? "Something went wrong" };
  }
  if (error instanceof NetworkError) {
    return {
      kind: "network",
      title: error.timedOut ? "No answer in time" : "Could not reach the server",
      message: error.message,
      code: null,
      status: null,
      requestId: null,
      changes: [],
      fields: [],
      retryable: true,
    };
  }
  return {
    kind: "other",
    title: "Something went wrong",
    message: error instanceof Error && error.message ? error.message : "An unexpected error occurred in the page.",
    code: null,
    status: null,
    requestId: null,
    changes: [],
    fields: [],
    retryable: false,
  };
}

/**
 * Problems for one form field. Backend field paths can be nested ("destinations.0"), so a
 * field matches its own name and anything below it.
 */
export function problemsFor(fields: FieldProblem[], name: string): string[] {
  return fields.filter((f) => f.field === name || f.field.startsWith(`${name}.`)).map((f) => f.problem);
}

/** Problems that belong to none of the named form fields (for example "request"). */
export function unmatchedProblems(fields: FieldProblem[], names: string[]): FieldProblem[] {
  return fields.filter((f) => !names.some((name) => f.field === name || f.field.startsWith(`${name}.`)));
}

export function isStatus(error: unknown, status: number): boolean {
  return error instanceof ApiError && error.status === status;
}

export function hasCode(error: unknown, ...codes: string[]): boolean {
  return error instanceof ApiError && codes.includes(error.code);
}
