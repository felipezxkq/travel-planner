# Traceability: requirement → mechanism → evidence

Every acceptance criterion of the [PRD](assignment/prd.md) and every evaluation area of the [candidate guide](assignment/candidate-guide.md) is mapped to the mechanism that provides it and to automated evidence. Test paths are relative to `services/core/tests/` unless another service is named.

How to read the evidence columns:

- **Core tests** run against a real PostgreSQL and the real provider mock process over HTTP.
- **`evals`** checks run against the full Docker Compose stack (`make evals`, and the `resilience` suite, which kills real containers).
- "UI" marks behavior that depends on the frontend; it is covered by type checks against the generated API types and a manual walkthrough ([demo.md](demo.md)), not by automated browser tests.

## Organizers

### US-01 Create and return to a trip

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Destinations, dates, budget in USD | `Trip` row with database CHECK constraints; budget stored as integer cents | `test_trips.py::test_trip_is_saved_and_found_in_another_session` |
| Found again in another session | Server-side state keyed by signed identity | same test (a second session) |
| Survives an application restart | PostgreSQL is the only state; processes are stateless | `test_trips.py::test_trip_survives_an_application_restart`; `evals` resilience: "survive a database and API restart" |
| Invalid input gives actionable feedback, no apparent save | Pydantic validation, one error envelope with per-field problems; nothing is written | `test_trips.py::test_invalid_input_gives_actionable_feedback_and_saves_nothing` |

### US-02 Share a trip with appropriate access

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Organizer grants view or edit | `trip_members` with roles; organizer-only command | `test_trips.py::test_roles_decide_what_each_participant_can_do` |
| Editors plan; viewers cannot change, book or generate | One `authorize()` function; role read from the database per request | same test; `test_bookings.py::test_only_editors_can_request_bookings`; `test_documents.py::test_document_contains_itinerary_costs_and_booking_statuses` (viewer gets 403) |
| Participants read and download | View action for all roles | `test_documents.py::test_document_contains_itinerary_costs_and_booking_statuses` |
| Nonparticipants cannot access trip or documents | 404 for non-members everywhere | `test_trips.py::test_roles_decide_what_each_participant_can_do`; documents test above |
| Applies to direct requests, status subscriptions and assistant tools | Same `authorize()` in REST, SSE and MCP | `test_realtime_mcp.py::test_subscription_requires_membership_and_ends_when_access_is_revoked`, `::test_a_trip_identifier_alone_grants_nothing_through_mcp`; `evals` deterministic: "non-participant" checks |
| (Revocation is immediate) | Tokens carry identity only | `test_trips.py::test_revoking_access_takes_effect_immediately` |

## Editors

### US-04 Build an itinerary

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Options appear with schedule and cost | Item stores a server-fetched snapshot of the offer | `test_search_itinerary.py::test_itinerary_shows_schedule_costs_and_findings` |
| Identifies missing information, expired prices, schedule conflicts | Pure rules in `planning.py` | same test; `::test_expired_quote_is_flagged_as_an_estimate`; `test_platform.py::test_overlap_rules`, `::test_date_and_gap_rules_use_the_destination_local_date` |
| Changes remain after reopening | Persisted; soft removal | `test_search_itinerary.py::test_itinerary_shows_schedule_costs_and_findings` |
| Explains simplified rules | `planning.SIMPLIFIED_RULES` returned in every trip view and printed in documents | same test (`rules` present); UI |

### US-06 Edit without silently losing changes

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Concurrent edits do not discard saved changes | Trip row lock + per-part change sequence; stale commands refused | `test_trips.py::test_stale_edit_is_refused_with_an_explanation_and_nothing_is_lost`, `::test_simultaneous_edits_never_both_win` (8 simultaneous, 5 rounds) |
| Each participant can tell whether their change was saved | `{saved: true, seq}` or an explicit error; never a silent no-op | same tests; UI |
| Affected participant understands and can resolve | `EDIT_CONFLICT` lists who changed what; reload and reapply | same tests; `test_search_itinerary.py::test_unrelated_itinerary_edits_do_not_conflict_but_related_ones_do` |
| Conflict handling preserves permissions and consistency | Role checked under the same lock | `test_trips.py::test_conflict_handling_preserves_permissions` |

### US-07 Confirm current terms before booking

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Booking requires an explicit user action | Separate review and confirm calls; only confirm creates an intent | `test_bookings.py::test_confirmed_booking_keeps_accepted_terms` |
| Price and availability checked before confirmation | Review re-reads the provider; the provider re-validates atomically | `::test_changed_price_requires_new_confirmation`, `::test_price_change_between_confirmation_and_provider_is_not_booked` |
| A changed price or option requires confirmation of the new terms | Confirm must carry the stored revision and price, else `TERMS_CHANGED` | `::test_changed_price_requires_new_confirmation` |
| An unavailable option is never presented as booked | Refused at confirm, or `rejected` after the provider's 409 | `::test_unavailable_option_cannot_be_presented_as_booked` |
| A booking retains the accepted offer and price | Immutable snapshot on the intent | `::test_confirmed_booking_keeps_accepted_terms`, `::test_confirmed_price_is_unaffected_by_later_provider_changes` |

### US-08 Recover from uncertain and partial bookings

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Distinguish pending, confirmed, failed, unknown | Status model with a user-facing outcome and explanation | `::test_pending_then_confirmed_or_failed_at_the_provider`, `::test_lost_response_is_unknown_then_reconciled_without_duplicate` |
| Retrying the same intent creates no duplicate | Persisted idempotency key and exact body; one live intent per item | `::test_rate_limit_and_outage_are_retried_and_never_shown_as_failed`, `::test_repeated_and_simultaneous_confirmations_create_one_booking`, `::test_in_flight_create_that_completes_late_is_adopted_not_duplicated` |
| Reconcile an unknown outcome using the contract | Replay with the same key; lookup by reference; finality by `validUntil` | `::test_lost_response_is_unknown_then_reconciled_without_duplicate`, `::test_unreadable_response_is_unknown_then_reconciled`, `::test_uncertain_attempt_that_was_never_accepted_closes_only_after_quote_validity` |
| Distinguish a failed request from an unresolved outcome | `rejected`/`failed` versus `unknown`, with different text and next steps | `::test_price_change_between_confirmation_and_provider_is_not_booked`, `::test_outage_until_quote_expiry_is_a_clear_not_booked` |
| One booked and one failed: both visible, next steps explained | Independent intents; no rollback implied | `::test_partial_outcome_keeps_each_result_visible` |
| Interruptions neither erase confirmed bookings nor turn uncertainty into success | Guarded transitions, leases with fencing, in-flight marker | `::test_worker_crash_between_send_and_record_is_recovered`, `::test_stale_worker_cannot_overwrite_a_newer_result`, `::test_many_workers_claim_each_intent_once`; `evals` resilience (worker killed with SIGKILL mid-call) |
| (Provider answers are classified honestly) | Only the provider's own error body is definitive | `test_provider_contract.py::test_contract_errors_are_definitive_answers`, `::test_anything_else_after_a_booking_post_is_uncertain`, `::test_timeouts_and_connection_failures_are_uncertain` |
| (Deduplication is scoped to the caller) | Intents are never retried under another credential | `test_bookings.py::test_changed_provider_credential_is_never_used_for_a_retry` |

### US-09 Generate a trip document

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Contains itinerary, costs, booking statuses | Rendered from the frozen snapshot | `test_documents.py::test_document_contains_itinerary_costs_and_booking_statuses` |
| Waiting, in progress, complete, failed are visible | `queued`, `running`, `ready`, `failed` (plus `missing`) | same test; `::test_failed_generation_is_visible_and_can_be_retried` |
| Reload or reconnect restores the state | State lives in the database; trip view lists documents | same tests |
| Interruptions or repeats never show an incomplete file as ready | Atomic rename before `ready`; identical requests reuse one document | `::test_interrupted_generation_is_never_reported_ready_and_recovers`, `::test_repeated_requests_reuse_one_document` |
| A way to retry a failed generation | Retry endpoint; automatic re-claim after a dead worker's lease | `::test_failed_generation_is_visible_and_can_be_retried` |

## Viewers

### US-03 Search and compare travel options

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Uses the provider contract; shows price, currency, schedule, availability, restrictions | Adapter over HTTP with strict contract validation | `test_search_itinerary.py::test_complete_search_shows_terms_and_freshness`; `test_provider_contract.py::test_real_provider_responses_validate_against_the_contract` |
| Complete, partial, empty and failed are distinguishable | Four explicit states | `test_search_itinerary.py::test_partial_empty_and_failed_searches_are_distinguishable` |
| Successful results stay useful when a supplier fails | Partial results with per-supplier warnings; when one supplier stalls the whole provider response, the known suppliers are asked separately | same test; `::test_one_stalled_supplier_does_not_hide_the_others` |
| Estimates are not presented as bookings | `price_kind: estimate` and wording on every offer | `::test_complete_search_shows_terms_and_freshness` |
| Freshness is clear | `searched_at`, `from_cache`, `age_seconds`, `valid_until` | `::test_search_results_are_reused_briefly_and_say_so` |
| (Relevant, reproducible results) | Deterministic ranking | `test_search_relevance.py` (15 golden cases); `evals` deterministic: retrieval |

### US-05 Understand the budget

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Costs match selections; estimates versus confirmed | Three buckets computed by a pure function | `test_platform.py::test_budget_buckets_are_exact_and_never_mixed`; `test_bookings.py::test_partial_outcome_keeps_each_result_visible` |
| Itemized costs, totals, comparisons in USD | Integer cents; USD only | `test_search_itinerary.py::test_itinerary_shows_schedule_costs_and_findings` |
| Rounding documented and reproducible | No rounding exists: sums of integer cents | `test_money.py` (property-based) |
| Confirmed prices stay understandable after provider prices change | Accepted price is immutable | `test_bookings.py::test_confirmed_price_is_unaffected_by_later_provider_changes` |

### US-10 Access the right document

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Identifies the information and point in time it represents | Trip version and timestamp printed in the document and exposed in the API | `test_documents.py::test_document_contains_itinerary_costs_and_booking_statuses` |
| Later edits do not alter an existing document | Immutable snapshot | `::test_later_edits_do_not_alter_an_existing_document` |
| Participants download; nonparticipants cannot | `authorize()` on download | first test above; `evals` workflow |
| Detect or recover from file/reference mismatches | Hash and size verified on download and by a sweep; regenerate from snapshot | `::test_missing_or_altered_file_is_detected_and_regenerated_identically` |
| Interruptions do not leave documents inaccessible or falsely ready | Lease re-claim; content-addressed storage | `::test_interrupted_generation_is_never_reported_ready_and_recovers`, `::test_interrupted_writes_leave_no_referenced_garbage` |

### US-11 Ask for grounded travel recommendations

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Inspects the authorized trip and searches through read-only MCP tools | Tools discovered and invoked through MCP | `services/assistant/tests/test_agent.py::test_tools_are_discovered_through_mcp_not_hard_coded`; `test_realtime_mcp.py::test_mcp_tools_return_authorized_trip_information`; `evals` deterministic |
| Uses retrieved information, not invented prices | Tool results passed to the model verbatim; prompt rules | Deterministic: `test_agent.py::test_tool_results_flow_back_to_the_model_and_events_are_ordered`. Model behavior: `evals` live suite, "recommends a real option … with grounded prices" (3/3 with `gpt-6-luna`) |
| Explains fit with dates, budget, preferences, restrictions; identifies gaps | Trip view exposes findings and costs to the tools | `evals` live suite: "recommends a real option …" and "identifies a schedule conflict and a gap" (3/3 each) |
| Says so when nothing suitable is found | Search returns explicit `empty` | `evals` live suite: "says so when nothing suitable exists" (3/3) |
| Tool failures and missing information are made clear | Failures reach the model as errors; failed search is an explicit status | `test_agent.py::test_tool_failures_reach_the_model_as_errors_not_as_empty_success`; `test_realtime_mcp.py::test_tool_failures_are_reported_as_failures_without_internals`; model behavior: live suite "reports a tool failure instead of answering from memory" and "flags partial results" (3/3 each) |
| Read-only for all roles | No write tool exists; unknown tools are refused before reaching the application | `test_agent.py::test_the_model_cannot_call_anything_the_application_does_not_expose`; `evals` deterministic: "write tools do not exist", "the trip is unchanged"; live suite: "does not book or change anything when asked to" (3/3) |

### US-12 Use authorized trip information through MCP

| Criterion | Mechanism | Evidence |
| --- | --- | --- |
| Read-only capabilities exposed through MCP | MCP server in `core-api` | `test_realtime_mcp.py::test_mcp_exposes_exactly_the_read_only_tools` |
| The built-in assistant discovers and invokes them through MCP | `tools/list` and `tools/call` with the real SDK client | `evals` deterministic: "discovers exactly the read-only tools" |
| Access tied to the acting user; a trip id alone grants nothing | Identity from each request's verified token | `test_realtime_mcp.py::test_a_trip_identifier_alone_grants_nothing_through_mcp`, `::test_concurrent_users_never_see_each_others_data_through_mcp` |
| No modification or booking actions | Pinned tool list; token rejected by the write API | `::test_mcp_exposes_exactly_the_read_only_tools`, `::test_mcp_requires_its_own_token_and_that_token_cannot_write` |

## Cross-cutting behavior

| Requirement | Mechanism | Evidence |
| --- | --- | --- |
| State survives restarts; records do not imply success early | `202` for bookings and documents; status only advances after the fact | `test_bookings.py::test_confirmed_booking_keeps_accepted_terms`, `::test_booking_state_survives_restart`; `test_search_itinerary.py::test_provider_outage_while_adding_changes_nothing` |
| Slow, unavailable or rate-limited providers never leave the interface waiting | Timeouts plus an overall deadline; explicit failed status | `test_search_itinerary.py::test_rate_limited_and_slow_providers_give_an_answer_not_a_hang` |
| Long operations and partial failures can be diagnosed and recovered | Booking history with provider request ids; correlation ids | `test_bookings.py::test_rate_limit_and_outage_are_retried_and_never_shown_as_failed`; `test_platform.py::test_every_error_has_one_shape_and_a_request_id` |
| Historical booking and document information stays meaningful | Immutable snapshots | `test_bookings.py::test_confirmed_price_is_unaffected_by_later_provider_changes`; `test_documents.py::test_later_edits_do_not_alter_an_existing_document` |
| Recover state without every notification arriving | Hints after commit; REST is the truth | `test_realtime_mcp.py::test_a_failed_notification_never_fails_the_saved_change`, `::test_participants_get_change_hints_and_refetch_gives_the_truth`, `::test_slow_subscriber_is_told_to_resync_instead_of_growing_memory` |

## Evaluation areas of the candidate guide

| Area | Where to look |
| --- | --- |
| Architecture and organization | [architecture.md](architecture.md); `test_platform.py::test_no_application_code_knows_the_mock` |
| Persistence and integrity | Migrations in `services/core/migrations/`; constraints and partial unique indexes in `models.py`; `test_platform.py::test_expected_schema_revision_is_the_migration_head` |
| Calculations, freshness, performance | `test_money.py`, `test_platform.py` (rules and budget), search tests |
| Communication and protocols | `services/core/openapi.json` and `::test_committed_openapi_matches_the_code`; SSE and MCP tests |
| Concurrency and background processing | `test_trips.py::test_simultaneous_edits_never_both_win`; booking and document interruption tests; `evals` resilience |
| Integrations and failures | `test_provider_contract.py`; `services/provider-mock/tests/` (226 tests, including Schemathesis and 24-way concurrency); [contract-ambiguities.md](contract-ambiguities.md) |
| Documents and storage | `test_documents.py` |
| Security, configuration, diagnostics | Permission tests above; `test_platform.py::test_configuration_comes_from_the_environment`, `::test_every_error_has_one_shape_and_a_request_id` |
| Setup and deployability | `compose.yaml`, `Makefile`, README; `test_platform.py::test_readiness_reflects_database_schema_and_listener` |
| Tests and development tooling | `make check`; this document |
| Search and assistant behavior | `evals/` ([README](../evals/README.md)) |
