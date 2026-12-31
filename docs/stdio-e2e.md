# MCP end-to-end validation over stdio

The project has two real-transport validation levels: a reproducible local E2E
used in CI and an opt-in live check against an authorized environment.

## Reproducible local E2E

`tests/e2e/test_stdio_local.py` builds an isolated temporary stack:

1. compile the production `ArapiBridge.java` against minimal AR API doubles;
2. create fictional JAR manifests, policy, and credentials;
3. start `python -m helix_mcp.server` as a fresh process;
4. connect an MCP `ClientSession` through `stdio`;
5. let the normal lifespan manage the temporary Java bridge.

It does not read the user's `.env`, use BMC JARs, or connect to an external
service. Records live only in the test Java process.

```text
HELIX_LOCAL_E2E_TESTS=1 \
python -m pytest -q -s -m local_e2e tests/e2e/test_stdio_local.py
```

The suite checks the full tool catalog, explicit targeting, bridge health,
form metadata, ENUM selection labels, bounded CHAR menu expansion, queries,
direct reads, policy errors, SQL planning/execution,
create/update plan application, cancellation, idempotency, persistence across
restart, optimistic conflicts, PROD write rejection, closed-schema audit, and
clean process shutdown.

## Client cancellation during an update

Run the four cases locally with the same prerequisites as the full stdio
suite. Each cancellation target is tested with a text update and a Native
Clear. The CI and release jobs already run these cases.

```sh
HELIX_LOCAL_E2E_TESTS=1 python -m pytest -q -m local_e2e \
  tests/e2e/test_stdio_local.py::test_client_cancels_only_selected_request
```

1. Keep one MCP `ClientSession` open. Start exactly one update in a client
   task. The local AR API double stores the change and holds its response.
   Check that the plan is `applying`. Start an independent read in the same
   session and wait for the double to signal that both calls are in flight.
2. Cancel only the client task awaiting the selected `session.call_tool(...)`
   and await its `CancelledError`. The SDK sends `notifications/cancelled`.
   Match its `requestId` to the JSON-RPC ID of that call. The plan ID and the
   request ID serve different purposes. Keep the server task, session and
   transport running. Directly cancelling the server handler can terminate
   the whole stdio session. `cancel_write_plan` applies only to pending plans.
3. If the update was cancelled, poll `get_write_plan` with a deadline while
   the status is `applying`. Client cancellation can finish before the
   Gateway saves its decision. Expect `outcome_unknown` while the response
   is withheld. Release the read and check that it succeeds.
4. In the control case, cancel the read. The update stays `applying` until
   the double releases its response, then finishes as `applied`.
5. In both cases, use the same session for another read and a final plan
   lookup. Verify one update at the double, one matching cancellation on
   the wire and one cancelled tool in the audit log. The fictional record
   contains the new value even when the update response was lost.

The barriers exist only in the Java test double. A manual acceptance run
with a separately approved real write must use a passive signal after the
request body has been sent and before the reply is read. Signal the client
controller and let it cancel its pending call. If the reply wins the race,
record the actual result and mark the cancellation timing as unverified.
Never resubmit the write to force a particular result. Reconcile with an
authorized independent read and follow the
[write cancellation rules](form-writes.md#cancellation-during-apply).

## Opt-in live E2E

`tests/e2e/test_stdio_live.py` is skipped unless `HELIX_LIVE_TESTS=1`. It
requires the authorized local AR API runtime and network connectivity.

The default live flow calls `list_targets`, `health_check`, `list_forms`,
`list_form_fields`, `query_form`, and `get_entry`. Exact field-selection,
character-menu metadata, and bounded menu-value tools are exercised separately
with explicitly approved fields. Optional environment
variables enable database metadata discovery and create/cancel a write plan,
but the automated live test never invokes an `apply_*` tool.

Use only a form, record selector, and fields explicitly approved for testing.
Set `HELIX_LIVE_QUALIFICATION`, `HELIX_LIVE_ENTRY_ID`, or both. With only an
entry ID, the test derives an exact qualification from the core field ID 1;
with both selectors, the queried record must match the entry ID. The test
rejects an unqualified record read. Do not publish the values supplied through
`HELIX_LIVE_*` variables or the returned data.

Real writes remain manual, use a designated non-production test record, and
require review and explicit approval of the exact plan. Automated or manual
tests must never write to PROD.
