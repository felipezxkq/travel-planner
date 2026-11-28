import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { api, unwrap } from "../api/client";
import type { Offer, SearchResult, TripView } from "../api/client";
import { ActionStatus } from "../components/ActionStatus";
import { ErrorNotice } from "../components/ErrorNotice";
import { Field, MoneyInput } from "../components/Field";
import { useNow } from "../components/useNow";
import { NetworkError, describeError, problemsFor } from "../lib/errors";
import { formatUsd } from "../lib/money";
import { SEARCH_FORM_FIELDS, SEARCH_STATUS, toSearchBody, validateSearchForm } from "../lib/search";
import type { SearchFormField, SearchFormValues } from "../lib/search";
import { currentAgeSeconds, formatAge, formatInstant, formatLocalOffset } from "../lib/time";
import { CATEGORY_LABEL } from "./labels";
import { useTripAction } from "./useTripAction";

/** The backend bounds provider calls to a few seconds; this is only the last line of defence. */
const SEARCH_TIMEOUT_MS = 30_000;
const SLOW_AFTER_MS = 4_000;

type SearchState =
  | { name: "idle" }
  | { name: "searching"; startedAt: number }
  | { name: "done"; result: SearchResult; receivedAt: number }
  | { name: "error"; error: unknown };

export function SearchPanel({ trip, canEdit }: { trip: TripView; canEdit: boolean }) {
  const [values, setValues] = useState<SearchFormValues>(() => ({
    category: "accommodation",
    destination: trip.destinations[0] ?? "",
    origin: "",
    starts_on: "",
    ends_on: "",
    travelers: "",
    max_price: "",
    text: "",
    fresh: false,
  }));
  const [submitted, setSubmitted] = useState(false);
  const [state, setState] = useState<SearchState>({ name: "idle" });
  const controller = useRef<AbortController | null>(null);
  const add = useTripAction(trip.id);
  const now = useNow(1000);

  useEffect(() => () => controller.current?.abort(), []);

  const clientProblems = submitted ? validateSearchForm(values) : {};
  const serverFields = state.name === "error" ? describeError(state.error).fields : [];
  const problems = (field: SearchFormField): string[] => {
    const own = clientProblems[field];
    return [...(own ? [own] : []), ...problemsFor(serverFields, field)];
  };
  const set = (field: SearchFormField) => (value: string) => setValues((current) => ({ ...current, [field]: value }));

  function onSubmit(event: FormEvent): void {
    event.preventDefault();
    void runSearch(values);
  }

  async function runSearch(query: SearchFormValues): Promise<void> {
    setSubmitted(true);
    if (Object.keys(validateSearchForm(query)).length > 0) {
      return;
    }
    controller.current?.abort();
    const current = new AbortController();
    controller.current = current;
    let timedOut = false;
    const timer = window.setTimeout(() => {
      timedOut = true;
      current.abort();
    }, SEARCH_TIMEOUT_MS);
    setState({ name: "searching", startedAt: Date.now() });
    add.clear();
    try {
      const result = await unwrap(
        api.POST("/api/trips/{trip_id}/search", {
          params: { path: { trip_id: trip.id } },
          body: toSearchBody(query),
          signal: current.signal,
        }),
      );
      setState({ name: "done", result, receivedAt: Date.now() });
    } catch (error) {
      if (timedOut) {
        setState({
          name: "error",
          error: new NetworkError(
            `The search did not finish within ${SEARCH_TIMEOUT_MS / 1000} seconds and was stopped. ` +
              "Nothing in your trip changed. Try again.",
            { timedOut: true },
          ),
        });
      } else if (!current.signal.aborted) {
        setState({ name: "error", error });
      }
    } finally {
      window.clearTimeout(timer);
    }
  }

  function addOffer(offer: Offer): void {
    void add.run(
      `Adding “${offer.title}” to the itinerary`,
      // Only the offer id is sent. The backend reads the price from the provider itself.
      () => unwrap(api.POST("/api/trips/{trip_id}/items", { params: { path: { trip_id: trip.id } }, body: { offer_id: offer.id } })),
      (saved) =>
        `Saved: “${saved.item.title}” is in the itinerary at ${formatUsd(saved.item.price)} (an estimate, not a booking). ` +
        `The trip is now at version ${saved.seq}.`,
    );
  }

  const searching = state.name === "searching";
  const slow = searching && now - state.startedAt > SLOW_AFTER_MS;
  // "In itinerary" follows the live trip, which is fresher than the flag captured at search time.
  const selected = new Set(trip.items.map((item) => item.offer_id));

  return (
    <section id="search" tabIndex={-1} aria-labelledby="search-title" className="panel">
      <h2 id="search-title">Search options</h2>
      <p className="muted">
        Results come from the travel provider&apos;s suppliers. Every price is an estimate until a booking is confirmed.
      </p>
      <form onSubmit={onSubmit} noValidate>
        <div className="form-grid">
          <Field id="search-category" label="What" problems={problems("category")}>
            <select
              id="search-category"
              value={values.category}
              onChange={(event) => set("category")(event.target.value)}
            >
              <option value="transport">Transport</option>
              <option value="accommodation">Accommodation</option>
              <option value="activity">Activity</option>
            </select>
          </Field>
          <Field id="search-destination" label="Destination" problems={problems("destination")}>
            <input
              id="search-destination"
              type="text"
              list="search-destinations"
              value={values.destination}
              required
              onChange={(event) => set("destination")(event.target.value)}
            />
            <datalist id="search-destinations">
              {trip.destinations.map((destination) => (
                <option key={destination} value={destination} />
              ))}
            </datalist>
          </Field>
          <Field
            id="search-origin"
            label={values.category === "transport" ? "Origin (required for transport)" : "Origin (optional)"}
            problems={problems("origin")}
          >
            <input
              id="search-origin"
              type="text"
              value={values.origin}
              required={values.category === "transport"}
              onChange={(event) => set("origin")(event.target.value)}
            />
          </Field>
          <Field id="search-starts" label="From date" hint="Empty: the trip's start date" problems={problems("starts_on")}>
            <input
              id="search-starts"
              type="date"
              value={values.starts_on}
              aria-describedby="search-starts-hint"
              onChange={(event) => set("starts_on")(event.target.value)}
            />
          </Field>
          <Field id="search-ends" label="To date" hint="Empty: the trip's end date" problems={problems("ends_on")}>
            <input
              id="search-ends"
              type="date"
              value={values.ends_on}
              min={values.starts_on || undefined}
              aria-describedby="search-ends-hint"
              onChange={(event) => set("ends_on")(event.target.value)}
            />
          </Field>
          <Field
            id="search-travelers"
            label="Travelers"
            hint={`Empty: the trip's ${trip.travelers}`}
            problems={problems("travelers")}
          >
            <input
              id="search-travelers"
              type="number"
              inputMode="numeric"
              min={1}
              max={20}
              value={values.travelers}
              aria-describedby="search-travelers-hint"
              onChange={(event) => set("travelers")(event.target.value)}
            />
          </Field>
          <Field id="search-max-price" label="Maximum price (optional)" hint="US dollars, for example 300.00" problems={problems("max_price")}>
            <MoneyInput
              id="search-max-price"
              value={values.max_price}
              onChange={set("max_price")}
              invalid={problems("max_price").length > 0}
            />
          </Field>
          <Field id="search-text" label="Words to look for (optional)" problems={problems("text")}>
            <input
              id="search-text"
              type="text"
              maxLength={200}
              value={values.text}
              onChange={(event) => set("text")(event.target.value)}
            />
          </Field>
        </div>
        <p>
          <label>
            <input
              type="checkbox"
              checked={values.fresh}
              onChange={(event) => setValues((current) => ({ ...current, fresh: event.target.checked }))}
            />{" "}
            Ask the provider again instead of reusing a recent result
          </label>
        </p>
        <button type="submit" className="primary" disabled={searching}>
          {searching ? "Searching…" : "Search"}
        </button>
      </form>

      {searching && (
        <p className="status status-working" role="status">
          Asking the suppliers…{" "}
          {slow
            ? "This is taking longer than usual. Slow suppliers are cut off after a few seconds and reported as missing, so you will get an answer shortly."
            : "This normally takes a few seconds."}
        </p>
      )}
      {state.name === "error" && (
        <ErrorNotice error={state.error} context="Search" shownFields={SEARCH_FORM_FIELDS} />
      )}
      {state.name === "done" && (
        <SearchResults
          result={state.result}
          receivedAt={state.receivedAt}
          now={now}
          selected={selected}
          canEdit={canEdit}
          busy={add.busy}
          onAdd={addOffer}
          onSearchFresh={() => void runSearch({ ...values, fresh: true })}
        />
      )}
      <ActionStatus action={add} />
    </section>
  );
}

interface ResultsProps {
  result: SearchResult;
  receivedAt: number;
  now: number;
  selected: Set<string>;
  canEdit: boolean;
  busy: boolean;
  onAdd: (offer: Offer) => void;
  onSearchFresh: () => void;
}

function SearchResults({ result, receivedAt, now, selected, canEdit, busy, onAdd, onSearchFresh }: ResultsProps) {
  const view = SEARCH_STATUS[result.status];
  const age = result.age_seconds === null ? null : currentAgeSeconds(result.age_seconds, receivedAt, now);
  const hidden = result.total_before_filters - result.offers.length;
  return (
    <div className="results">
      <div className={`notice search-${result.status} tone-${view.tone}`} role="status">
        <p className="notice-title">
          <span aria-hidden="true">{view.symbol} </span>
          {view.label}
          {result.status !== "failed" && result.status !== "empty" ? `: ${result.offers.length} option${result.offers.length === 1 ? "" : "s"}` : ""}
        </p>
        <p>{result.message}</p>
        <p className="muted">{view.meaning}</p>
        {result.warnings.length > 0 && (
          <>
            <p>Suppliers that did not answer:</p>
            <ul>
              {result.warnings.map((warning, index) => (
                <li key={`${warning.provider_id}-${index}`}>
                  <strong>{warning.provider_id}</strong>: {warning.message} <span className="code">{warning.code}</span>
                </li>
              ))}
            </ul>
          </>
        )}
        {result.retry_after_seconds != null && <p>The provider asks to wait {result.retry_after_seconds} s before searching again.</p>}
        {result.failure_code && <p className="request-id">Failure code {result.failure_code}</p>}
        <p className="freshness">
          {result.searched_at ? (
            <>
              Searched {age !== null ? formatAge(age) : ""} (provider time {formatInstant(result.searched_at)}) ·{" "}
              {result.from_cache
                ? "served from the application's cache, not a new provider search"
                : "fresh from the provider"}
            </>
          ) : (
            "No provider results, so there is nothing to date."
          )}
        </p>
        {result.from_cache && (
          <button type="button" onClick={onSearchFresh}>
            Search the provider again now
          </button>
        )}
        {hidden > 0 && (
          <p className="muted">
            {hidden} more option{hidden === 1 ? "" : "s"} matched before your price or text filter.
          </p>
        )}
      </div>

      {result.offers.length > 0 && (
        <ul className="cards">
          {result.offers.map((offer) => {
            const inItinerary = selected.has(offer.id);
            return (
              <li key={offer.id} className="card">
                <div className="row row-spread">
                  <h3>{offer.title}</h3>
                  <p className="price">
                    {formatUsd(offer.price)} <span className="muted">{offer.currency}</span>{" "}
                    <span className="tag tag-estimate">Estimate, not a booking</span>
                  </p>
                </div>
                <p>{offer.description}</p>
                <dl className="facts">
                  <div>
                    <dt>Type</dt>
                    <dd>
                      {CATEGORY_LABEL[offer.category]} · supplier {offer.provider_id}
                    </dd>
                  </div>
                  <div>
                    <dt>Where</dt>
                    <dd>{offer.origin ? `${offer.origin} → ${offer.destination}` : offer.destination}</dd>
                  </div>
                  <div>
                    <dt>When (destination time)</dt>
                    <dd>
                      {formatLocalOffset(offer.starts_at)} to {formatLocalOffset(offer.ends_at)}
                    </dd>
                  </div>
                  <div>
                    <dt>Price covers</dt>
                    <dd>
                      The whole option for {offer.travelers} traveler{offer.travelers === 1 ? "" : "s"}
                    </dd>
                  </div>
                  <div>
                    <dt>Price valid until</dt>
                    <dd>
                      {formatInstant(offer.valid_until)}{" "}
                      {offer.price_expired && <strong className="tag tag-expired">Expired: search again</strong>}
                    </dd>
                  </div>
                  <div>
                    <dt>Availability</dt>
                    <dd>{offer.available ? "Available at search time" : <strong>Not available</strong>}</dd>
                  </div>
                  <div>
                    <dt>Restrictions</dt>
                    <dd>{offer.restrictions.length > 0 ? offer.restrictions.join("; ") : "None stated"}</dd>
                  </div>
                  <div>
                    <dt>Budget</dt>
                    <dd>
                      {offer.fits_budget === null
                        ? "Unknown whether it fits the budget"
                        : offer.fits_budget
                          ? "Fits the remaining budget"
                          : "Would put the trip over budget"}
                    </dd>
                  </div>
                </dl>
                <div className="row">
                  {inItinerary ? (
                    <span className="tag tag-neutral">In the itinerary</span>
                  ) : canEdit ? (
                    <button
                      type="button"
                      onClick={() => onAdd(offer)}
                      disabled={busy}
                      aria-label={`Add “${offer.title}” to the itinerary`}
                    >
                      Add to itinerary
                    </button>
                  ) : (
                    <span className="muted">View only: an editor can add this to the itinerary.</span>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
