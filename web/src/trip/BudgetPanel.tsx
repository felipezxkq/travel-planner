import type { TripView } from "../api/client";
import { absMoney, formatUsd } from "../lib/money";
import { CATEGORY_LABEL, COST_KIND_LABEL } from "./labels";

/** Itemized costs. Every amount is computed by the backend; this only displays the strings. */
export function BudgetPanel({ trip }: { trip: TripView }) {
  const costs = trip.costs;
  return (
    <section id="budget" tabIndex={-1} aria-labelledby="budget-title" className="panel">
      <h2 id="budget-title">Budget</h2>
      <p className="muted">
        All amounts are in {costs.currency}. Each price covers the whole option for its travelers; it is not per person
        or per night.
      </p>
      {costs.lines.length === 0 ? (
        <p>No costs yet: the itinerary is empty.</p>
      ) : (
        <div className="table-scroll">
          <table className="wide">
            <caption className="visually-hidden">Itemized costs</caption>
            <thead>
              <tr>
                <th scope="col">Option</th>
                <th scope="col">Category</th>
                <th scope="col">Kind</th>
                <th scope="col">Note</th>
                <th scope="col" className="num">
                  Amount (USD)
                </th>
              </tr>
            </thead>
            <tbody>
              {costs.lines.map((line) => (
                <tr key={line.item_id}>
                  <th scope="row">{line.title}</th>
                  <td>{CATEGORY_LABEL[line.category]}</td>
                  <td>
                    <span className={`tag tag-${line.kind}`}>{COST_KIND_LABEL[line.kind]}</span>
                  </td>
                  <td>{line.note}</td>
                  <td className="num">{formatUsd(line.amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <dl className="totals">
        <div>
          <dt>Confirmed bookings</dt>
          <dd>{formatUsd(costs.confirmed)}</dd>
        </div>
        <div>
          <dt>Pending bookings (requested, not confirmed)</dt>
          <dd>{formatUsd(costs.pending)}</dd>
        </div>
        <div>
          <dt>Estimates (not booked, prices can change)</dt>
          <dd>{formatUsd(costs.estimated)}</dd>
        </div>
        <div className="totals-total">
          <dt>Total</dt>
          <dd>{formatUsd(costs.total)}</dd>
        </div>
        <div>
          <dt>Budget</dt>
          <dd>{formatUsd(costs.budget)}</dd>
        </div>
        <div className={costs.over_budget ? "totals-over" : "totals-within"}>
          <dt>{costs.over_budget ? "Over budget by" : "Remaining"}</dt>
          <dd>{formatUsd(costs.over_budget ? absMoney(costs.remaining) : costs.remaining)}</dd>
        </div>
      </dl>
      {costs.over_budget && (
        <p className="notice notice-warning" role="status">
          The plan is over budget by {formatUsd(absMoney(costs.remaining))} ({absMoney(costs.remaining)} USD).
        </p>
      )}
    </section>
  );
}
