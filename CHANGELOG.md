# Changelog

All notable changes to this project are documented here. The project follows
Semantic Versioning.

## Unreleased

## 0.20.0 - 2026-12-31

- Add [Native Clear](docs/form-writes.md#clear-one-optional-character-field).
  Use JSON `null` to clear one optional CHAR field in an approved update.
  Update the Python gateway and Java bridge together, then refresh MCP tool
  discovery. Create requests and mixed-field clears reject `null`.
- Settle cancelled write plans in memory and SQLite before returning
  cancellation. Preserve confirmed IDs, mark interrupted verification as
  unavailable and block repeat sends when the remote outcome is unknown.
  [Cancellation during apply](docs/form-writes.md#cancellation-during-apply)
- Require positive read-back for explicit CHAR clears. Cancelling verification
  leaves the outcome unknown. A failed comparison now reports an unverified
  NULL. Check the stored value before considering a new plan.
- Document and test [client cancellation over stdio](docs/stdio-e2e.md#client-cancellation-during-an-update).
  The tests cover concurrent reads, updates and explicit clears, and verify
  that the same MCP session remains usable.
- Report the first detached dashboard start correctly when a Windows virtual
  environment launches Python through a separate process. Concurrent starts
  now share one dashboard and report its worker PID. Allow up to 15 seconds
  for a cold Windows start under load.
- Match the PyYAML node composer signature across older and newer
  types-PyYAML releases. Keep the existing depth and alias limits.

## 0.19.2 - 2026-11-22

- Discover AR API JARs in Developer Studio and the optional CMDB SDK in the
  AR library folder or BMC Data Integration. Preview the source paths and
  versions with `helix-mcp-setup --dry-run`.
- Select a single combination automatically or choose from a numbered menu.
  Setup offers colocated SDKs and pairs separate folders by exact reported
  version. Unattended installs can use `--arapi-lib-dir` with `--cmdb-sdk`
  or `--arapi-only`.
- Create symbolic links to the selected libraries under `<data-dir>/vendor-lib/`
  and save the folder in `HELIX_ARAPI_LIB_DIR`. Java loads dependencies
  relative to the original vendor JARs. Managed updates reuse the saved folder.
  [Installation guide](docs/installation.md#guided-setup)

## 0.19.1 - 2026-11-21

- Show the JAR name and version for AR API and for the optional CMDB SDK in
  the saved library folder. The folder picker previews both libraries.
- Show whether the running bridge can load its CMDB provider and SDK classes.
  An authenticated local health check reports **Active** or **Inactive**.
  The Dashboard shows **Unconfirmed** when an older bridge omits the
  capability or its response cannot be verified. Detecting the SDK JAR on
  disk is independent of this check. [Dashboard guide](docs/dashboard.md)

## 0.19.0 - 2026-11-21

- Add exact-key SDK reads and supervised create plans for computer systems and dependencies. Both plan tools use the existing approval, cancellation and single-attempt apply workflow.
- Preserve the CMDB instance identity returned to the caller independently of AR join read-back availability. Two SDK creates in DEV matched all requested fields and both relationship endpoints. Historical blank AR join submissions remain unattributed. [Verification evidence](docs/form-writes.md#creating-cmdb-instances-with-the-java-sdk)
- Install the matching CMDB Java SDK alongside the AR library and rebuild the bridge to use the CMDB tools. Existing regular-form operations continue through ARAPI.

## 0.18.1 - 2026-11-21

- Report the AR entry ID returned by a create in subsequent plan inspections.
  Record the native return category and ID presence across the bridge, client
  and MCP result without logging record IDs or field values.
- Check the target's form and field read policy before post-write verification.
  A denied or timed-out read preserves the returned ID and lists unverified
  fields. Replaying the approved plan returns its original result.
- Live create verification remains open for `BMC.CORE:BMC_ComputerSystem`
  and `BMC.CORE:BMC_Dependency`. Each approved DEV call returned a blank
  native ID, so the gateway could not read back either record by its exact AR
  entry ID. [DEV evidence](docs/form-writes.md#cmdb-join-forms)

## 0.18.0 - 2026-11-11

- Bind a bounded, exact fingerprint of the requested original field values into
  update plans and recheck it with Modified Date inside the bridge's update lock.
  Detect planned-field changes even when the timestamp is unchanged; reject
  legacy update plans without this precondition and never fall back to an older
  bridge's unchecked update route.
- Read back the written fields after a successful create/update and return
  `verification` metadata distinguishing matches, differences and unavailable
  verification. Preserve the applied result and its original verification on
  replay, without sending another write or retaining observed business values.
- Preserve explicit nulls and exact decimal strings in original values shown
  for update approval. Document unsupported comparisons, migration and the
  remaining concurrency window; add isolated Java, client, persistence and MCP
  regression coverage.

## 0.17.3 - 2026-11-11

- Renew an expired Dashboard session without reloading the page or discarding
  unsaved controls and replacement credentials. Keep edits and their original
  configuration revision across managed updates, refresh metadata selectors,
  and offer an explicit reconnect action when automatic recovery fails.
  Retry only a request explicitly rejected for an invalid session token,
  once, before any operation was dispatched.
- Run isolated Chromium regression tests for session recovery and form
  selection after a Dashboard update in CI and before publishing releases.

## 0.17.2 - 2026-11-11

- Recover an unavailable AR API bridge before a surviving client's next
  backend request or fresh health probe, including when the original owner
  exits or its Java child dies. Serialize recovery and shutdown within each
  application, preserve authentication, and never replay an operation after
  it has been sent. Record sanitized bridge ownership and recovery events.

## 0.17.1 - 2026-11-11

- Keep checking authenticated bridge readiness when a concurrently started
  Java child exits, so clients can reuse the bridge that won the port bind.
  Preserve the bounded retry window and process ownership, clean up owned
  children when readiness is cancelled, and distinguish child exit from a
  running bridge that never becomes healthy without exposing process output.

## 0.17.0 - 2026-11-11

- Add required, additive `provenance` to all 18 MCP read-tool responses:
  explicit environment, authorized source identity, UTC read/acquisition
  timestamps, cache observations and canonical effective-policy fingerprints.
  Preserve original acquisition times on metadata and health cache hits, and
  distinguish cached metadata dependencies from freshly read data. Local plan
  inspection identifies the Gateway store rather than implying a new Helix read.

## 0.16.0 - 2026-11-11

- Add `list_form_views` and `get_form_view_definition` for view identities,
  shared and view-specific field properties, editing modes, coordinates, and
  supported progressive/PWA layout metadata. Paginate policy-visible fields,
  redact parent references to excluded fields, and identify unsupported values.
- Add `get_form_field_definition` for policy-visible typed defaults, declared
  field permissions, requiredness, create options, and datatype-specific limits.
  Preserve exact decimals and distinguish missing values from unsupported
  metadata without changing the existing lightweight field catalog.

## 0.15.0 - 2026-11-11

- Migrate to MCP Python SDK 2.3+ with the same 22 tools, policy enforcement,
  sanitized errors, and audited approval flows. Preserve stdio and authenticated
  loopback HTTP support for legacy and modern MCP clients.
- Preserve the HTTP binding, stateless JSON responses, and 1 MiB request limit
  using the SDK's new transport configuration API. Resume MCP major-version
  proposals in Dependabot for explicit review.
- Refresh GitHub Actions and Python development dependencies, group routine
  Dependabot updates, and use the project's build-tool pin for releases.

## 0.14.0 - 2026-09-29

- Add the policy-filtered `resolve_form_field_menu_values` read tool so MCP
  clients can expand bounded static or dynamic character-menu values only
  through a menu associated with an allowed form field.

## 0.13.0 - 2026-09-29

- Add the policy-filtered `get_form_field_menu_metadata` read tool so MCP
  clients can identify a character-menu association and its append/overwrite
  style without loading or executing the menu definition.

## 0.12.1 - 2026-09-29

- Refresh OpenClaw's tool filter from the newly installed runtime during
  managed updates so tools introduced by that release are available
  immediately after its automatic reload.

## 0.12.0 - 2026-09-29

- Add the policy-filtered `get_form_field_selection_values` read tool so MCP
  clients can resolve exact regular or custom AR System ENUM numbers to their
  configured labels without bypassing the gateway.

## 0.11.0 - 2026-09-20

- Allow DEV, QA, and PROD credentials to be configured independently. Missing
  credentials now disable only their environment, while target discovery,
  preflight, live checks, capabilities, and the Dashboard report the partial
  availability explicitly.
- Add a controlled external-evaluation guide and sanitized feedback template
  covering release verification, first-use readiness, bounded DEV reads,
  optional human-approved synthetic updates, and safe access revocation.

## 0.10.3 - 2026-09-15

- Keep each environment's last Kaazing Test result across Dashboard refreshes,
  restarts, and unrelated configuration saves, so a successful connection
  check does not return to "not tested" or reopen the setup notice. Label the
  result as the last test rather than a current live check.

## 0.10.2 - 2026-09-15

- Start the owned Java AR API bridge inside a restricted installation runtime
  directory so auxiliary files created by BMC libraries stay out of the MCP
  client's working directory. Reject linked or invalid runtime directories.

## 0.10.1 - 2026-09-15

- Show the compatible JDK detected on PATH directly in the Dashboard's Java
  folder field. It remains an automatic selection until the operator edits or
  chooses the folder, so unrelated saves do not pin Java or rebuild the bridge.

## 0.10.0 - 2026-09-15

- Allow a new installation to finish when AR API libraries, a compatible Java
  JDK, or the bridge build need attention, and report the pending requirements
  for guided setup.
- Detect local AR API and Java folder candidates, show their paths and status in
  the Dashboard, and provide a file-visible folder picker to select and validate
  either dependency before rebuilding the bridge.
- Show Kaazing configuration and connectivity status per environment, with
  separate DEV, QA, and PROD checks.

## 0.9.3 - 2026-09-14

- Provision a pinned, checksum-verified GitHub CLI inside each managed
  installation for release-attestation verification, without requiring
  administrator access, a system `gh` command, GitHub authentication, or a
  `PATH` change.
- Isolate the managed GitHub CLI from GitHub credential and configuration
  environment variables, validate redirects and archive contents, and support
  Linux x86_64, Linux arm64, and native Windows x86_64 assets.
- Remove the Spanish documentation variant and document installation and
  updates exclusively in English.

## 0.9.2 - 2026-09-13

- Isolate Linux and WSL dashboard update workers in independent transient
  systemd user services, restore control-group cleanup for the persistent
  dashboard, and retain detached worker launches on Windows and hosts without
  systemd.
- Pass the dashboard update token through a private one-use file instead of
  process arguments or environment, with safe consumption and failure cleanup.
- Recover interrupted dashboard updates by validating the recorded worker PID,
  tolerating the immediate launch race, recognizing an activated target
  version, and allowing retries after stale state.

## 0.9.1 - 2026-09-13

- Allow managed updates from the public GitHub repository without a GitHub
  login by retrieving public release metadata, assets, and attestation bundles
  anonymously while retaining local cryptographic provenance verification.
- Add a public-safe CMDB data-quality case study demonstrating metadata
  discovery, bounded human-approved SQL, and explainable findings over an
  authorized synthetic dataset.
- Add a controlled form-update case study demonstrating separate planning and
  approval turns, single-use execution, verification, sanitized audit, and a
  form-level PROD policy boundary.
- Restructure the public repository for an international audience with a
  clearer architecture and capability overview, an AR API design rationale,
  realistic limitations and roadmap, a Spanish overview, and safe issue and
  support templates.

## 0.9.0 - 2026-09-11

- Make all non-sensitive create and update fields mandatory when every
  in-scope form is writable, and support independent per-form broad field
  scopes when writable forms are selected explicitly.
- Present the effective write-field dependency directly in the dashboard by
  locking global scopes for all-form writes and moving broad field selection
  into each explicit form card.

## 0.8.0 - 2026-09-10

- Add opt-in broad write scopes for every in-scope form and every
  non-sensitive create or update field while preserving exact allowlists as
  the default.
- Enforce sensitive-field filtering at write runtime and make the documented
  sensitive names and markers the safe configuration defaults.
- Expose the new write scopes in the dashboard with dependent editors,
  validation, and an explicit broad-scope save review.

## 0.7.7 - 2026-09-10

- Stop treating SQLGlot's structural `AND`, `OR`, `CASE`, and `CAST` nodes as
  callable SQL functions, and allow PostgreSQL `STRING_AGG` while retaining
  exact, unquoted, unqualified function-call validation and rejecting casts
  whose target is a user-defined type. Pin SQLGlot to the audited 30.x parser
  contract so later major releases cannot silently change those validation
  semantics.

## 0.7.6 - 2026-09-10

- Align the Gateway dashboard with the shared IntelliAgentia visual and
  interaction contract while preserving its DEV, QA, PROD, and Advanced
  configuration workflow.
- Keep credential readiness in the operational summary and move OpenClaw and
  dashboard-service details into Advanced settings with clear managed,
  manual, unavailable, and stopped states.
- Keep the save bar visible, mark unsaved environment tabs, review changes
  before saving, and confirm update checks with accessible status messages.
- Exclude the ignored local recovery context from source distributions even
  when it exists in a release checkout.

## 0.7.5 - 2026-09-09

- Replace the AR API 21.30-only gate with BMC manifest, required-class, bridge
  compilation, and runtime health validation so compatible 7.x, 21.x, 25.x,
  26.x, and future Java API clients can be selected without a gateway release.
- Discover versioned BMC installation directories such as
  `ARSystem25/DeveloperStudio` while preserving explicit selection when more
  than one valid client is installed.

## 0.7.4 - 2026-09-08

- Restore the dashboard's direct loopback URL while retaining origin checks,
  a process-local mutation token, and a nonce-based content security policy.
- Reject PostgreSQL custom `OPERATOR(...)` expressions in both Python and the
  Java bridge so they cannot bypass the SQL function allowlist.
- Share form-read, SQL-read, and write-apply rate limits across local gateway
  processes through the private plan database.
- Make interrupted-plan recovery explicit to prevent one MCP process from
  changing an active plan owned by another process.
- Upgrade `pip` in each managed runtime, pin release build tooling, and
  normalize source archives for reproducible release artifacts.
- Add Dependabot configuration for Python and GitHub Actions dependencies.

## 0.7.3 - 2026-09-08

- Require bearer authentication for Streamable HTTP and protect dashboard
  state with a private fragment-delivered token.
- Authenticate the managed Java bridge with an installation-scoped token and
  HMAC identity challenge, support safe local bridge reuse, and honor the
  configured bridge host and port.
- Add a real AR System login/logout preflight probe, strict SQL function
  allowlisting, shared form-read rate limiting, qualification/sort field
  enforcement, bounded HTTP streaming, and private credential-file checks.
- Preserve `outcome_unknown` when Helix succeeds but local result persistence
  fails, and tighten terminal plan-state invariants.
- Parse quoted AR qualification tokens, remove `unsafe-inline` from the
  dashboard CSP, enforce an 80% CI coverage floor, pin CI actions by commit,
  and publish and verify GitHub build provenance for managed updates.

## 0.7.2 - 2026-09-07

- Preserve the resolved GitHub CLI path in persistent dashboard supervisors so
  release checks and transactional updates continue to work when systemd or
  current-user startup uses a restricted process environment.

## 0.7.1 - 2026-09-07

- Keep the local dashboard available across supported user-session and WSL
  restarts with a no-admin systemd user service on Linux/WSL, current-user
  startup on Windows, and a detached supervisor fallback.
- Add a stable dashboard launcher, managed port metadata, crash recovery,
  runtime health identity, and visible dashboard-service status.
- Switch and verify both MCP and dashboard launchers during transactional
  updates, restoring the previous managed dashboard when an update fails.
- Migrate schema-v1 managed installations without interrupting an already
  running dashboard.

## 0.7.0 - 2026-09-07

- Add a stable client-facing launcher and managed installation metadata.
- Install verified GitHub releases into isolated versioned runtimes while
  retaining the previous runtime and a configuration/state backup for rollback.
- Rebuild the Java AR API bridge and run package, dependency, setup, and
  readiness checks before activating a new runtime.
- Add dashboard controls to check for and explicitly confirm server updates,
  with a detached worker that relaunches the dashboard afterward.
- Preserve and reload compatible OpenClaw MCP definitions during updates;
  generic MCP clients use the new runtime on their next server session.
- Detect and register OpenClaw automatically during guided setup while keeping
  an explicit standalone mode.
- Reload an OpenClaw-managed MCP runtime after dashboard configuration saves;
  standalone clients continue to receive an explicit restart-required result.
- Refresh OpenClaw's complete public tool filter during managed updates.

## 0.6.8 - 2026-08-28

- Add a complete release-wheel installation path with checksum verification,
  credential setup, expected timings, and MCP client startup.
- Add installation troubleshooting and an evidence-based compatibility
  matrix.
- Expand `helix-mcp-setup --help` without changing setup behavior.

## 0.6.7 - 2026-08-28

- Prevent the opt-in live E2E from issuing an unqualified record query when
  only an approved entry ID is configured.
- Require a live record selector and verify that queried and directly read
  entry IDs match.

## 0.6.6 - 2026-08-28

- Convert public documentation and user-facing metadata to English.
- Remove environment-specific evidence and internal implementation history
  from the public documentation surface.
- Replace environment-specific sample configuration and fixtures with
  fictional examples.
- Correct MCP metadata for reviewable write planning and execution.
- Keep strict type checking compatible across supported `types-PyYAML` stub
  revisions.
- Add a loopback-only administrative dashboard for validated configuration,
  write-only credential replacement, guided per-environment policy editing,
  and sanitized readiness checks. DEV, QA, and PROD own fixed policies that
  start read-only and can independently enable controlled writes. Guided setup
  launches or safely reuses the dashboard as a detached process so
  configuration does not depend on the MCP process lifecycle.
- Keep form reads enabled in dashboard-managed policies, place optional SQL
  activation with its object permissions, and enforce human approval plus a
  non-empty reason for every controlled write.

## 0.6.5 - 2026-08-10

- Normalize every file inside the wheel to mode `0644` without recompressing
  content, making builds reproducible across Linux, Windows, and WSL mounts.
- Verify that source trees with different file modes produce byte-identical
  wheels.

## 0.6.4 - 2026-08-09

- Support AR API metadata containing duplicate field names with distinct field
  IDs.
- Preserve the field ID as the authoritative identity and trim surrounding
  whitespace from names.
- Return `FORM_FIELD_AMBIGUOUS` when an operation attempts to resolve an
  ambiguous field by name.
- Map AR error 286 to `FORM_FIELD_NOT_QUERYABLE` without exposing free-form
  server text.

## 0.6.3 - 2026-08-03

- Define SQL exclusively through AR API and remove direct-database capability
  claims from the MCP contract.
- Make opt-in live read validation reproducible from a release wheel.
- Normalize closed boolean values returned by AR API column metadata.

## 0.6.2 - 2026-08-03

- Allow `COUNT(*) AS alias` while continuing to reject output wildcards.
- Return `DATABASE_QUERY_WILDCARD_NOT_ALLOWED` with a sanitized suggestion.

## 0.6.1 - 2026-08-03

- Distinguish missing SQL aliases from duplicate or unsafe aliases through
  `DATABASE_QUERY_ALIAS_REQUIRED` and `DATABASE_QUERY_ALIAS_INVALID`.
- Add static remediation hints without returning rejected SQL.

## 0.6.0 - 2026-08-03

- Route SQL and database metadata through `ARServerUser.getListSQL()` instead
  of a direct database connection.
- Reuse the selected environment's Helix credential for SQL.
- Return `ARAPI_ADMIN_REQUIRED` only for operations that need administrator
  access.
- Preserve planning, approval, encrypted persistence, allowlists, bounds, rate
  limiting, and explicit environment selection.
- Require explicit unique aliases and reject output wildcards, placeholders,
  comments, multiple statements, and non-read-only SQL.
- Validate positional AR API rows against the approved output aliases.

## 0.5.1 - 2026-08-03

- Add authoritative server UTC time and remaining lifetime to SQL plans.
- Require execution of the exact pending plan reviewed by the user.

## 0.5.0 - 2026-08-03

- Replace direct SQL execution with the persistent
  `plan_sql_query -> review -> execute_sql_query` workflow.
- Add SQL plan inspection and cancellation.
- Encrypt persisted SQL plans with the same AES-256-GCM store used by write
  plans.
- Prevent reuse of executed, cancelled, expired, or digest-mismatched plans.
- Recover an interrupted read plan as pending because an approved read can be
  retried safely.

## 0.4.1 - 2026-08-02

- Map AR API error 303 to `FORM_NOT_FOUND`.
- Return at most three policy-visible form suggestions to the requesting MCP
  client without writing them to logs.

## 0.4.0 - 2026-08-02

- Adopt the MIT License, security policy, contribution guide, and reproducible
  GitHub release workflow.
- Add bounded local metrics, stable error codes, rotated operational logging,
  and asynchronous `operation_id` correlation.
- Add optional AES-256-GCM persistence for write plans with restrictive file
  permissions and tamper detection.
- Add a reproducible MCP-over-stdio E2E using an in-memory Java AR API double.
- Add isolated Java bridge tests and a real Python-to-Java loopback contract.
- Enforce bounded read and approved-write policy examples for DEV, QA, and
  PROD.

## 0.3.0 - 2026-08-02

- Package the Java bridge source and generic configuration template in the
  wheel without proprietary BMC libraries.
- Add guided setup, bridge compilation, sanitized preflight, and managed bridge
  lifecycle.
- Add form discovery, field metadata, bounded queries, direct reads, health,
  and two-phase create/update workflows through AR API.

## Earlier development

- Establish the Python MCP server, explicit environment targeting, policy
  enforcement, audit, tests, and local AR API integration model.
