# Local configuration dashboard

The administrative dashboard is the normal configuration interface for a local
Helix MCP Gateway installation. `helix-mcp-setup` installs and starts its
persistent per-user runtime manager, opens the browser, and reports the
manager state and URL. It remains independent of the MCP transport and listens
only on loopback:

```text
http://127.0.0.1:8766/
```

On Linux and WSL with a user systemd manager, setup installs and enables
`helix-mcp-dashboard.service`; it requires no administrator privileges. On
native Windows, it registers a current-user startup command under `HKCU` and
runs the same crash-recovering supervisor without Task Scheduler. If neither
manager is available, setup falls back to a detached supervisor for the
current user session. The dashboard's **Dashboard service** card reports which
manager is active.

If setup finds the same managed installation already serving that address, it
reuses it instead of starting a duplicate. A different service, workspace, or
Helix MCP runtime on the port is rejected safely. The supervisor restarts the
dashboard after an unexpected failure; an orderly stop is not treated as a
crash.

When a managed update starts under systemd, the updater runs in its own
transient per-user service. Restarting the persistent dashboard service can
therefore replace its runtime without terminating the update worker. The
persistent service uses normal control-group cleanup, while Windows and hosts
without a user systemd manager retain the detached-process path. The local
request token is passed through a private, one-use file and is removed by the
worker before the dashboard is stopped; it is never placed in the worker
environment or in a systemd unit property.

For manual operation, `helix-mcp-dashboard --dotenv /path/to/.env` starts the
dashboard in the foreground. Use `--port` to select a different loopback port
or `--no-browser` when it must not open a browser automatically. Setup accepts
`--no-dashboard` to install and start the persistent manager without opening a
browser.

## Detached startup

When setup launches a detached dashboard directly, the reported PID belongs
to the Python worker serving the dashboard. On Windows the virtual environment
launcher can have a different PID. Each launch passes a fresh, non-secret
identifier to its worker. The launcher checks the product and installation
before comparing this identifier with the response from `/api/identity`.

The launch that starts the worker reports `reused: false`. A later call or a
competing launch that finds the same installation reports `reused: true`
with the same worker PID and URL. Existing dashboards without a launch
identifier can still be reused. The identifier grants no access to settings.

The launcher polls for readiness for up to 15 seconds on Windows and five
seconds on other platforms. It returns as soon as the worker responds.
An unexpected worker exit ends the wait early. If another worker acquired
the port, the launcher uses the remaining time to verify its identity.

## Editable settings

The dashboard can:

- edit the operational parameters in the fixed DEV, QA, and PROD access
  policies;
- browse the forms and fields visible to each saved environment credential;
- configure the loopback AR API bridge URL, timeout, and pool size;
- browse local folders and files to choose an AR API library folder or a Java
  JDK folder;
- configure bounded cache and write-plan settings;
- replace a DEV, QA, or PROD credential;
- run sanitized installation and live environment checks;
- check for and explicitly install verified stable server releases.

The folder controls are under **Advanced settings → Local AR API bridge**. The
folder explorer lists local subfolders and files, offers detected BMC library
folders and the user's home as shortcuts, and accepts a full path for direct
navigation. It enables AR API selection only for a folder with the required
`arapi`, `arapiext`, and `arlogger` JARs, BMC manifest identity, and Java API
classes. Java selection requires a JDK 17 or later with `jdk.compiler` and
`jdk.jartool`; older JDKs and standalone runtimes are excluded. Saving
updates `HELIX_ARAPI_LIB_DIR` and `HELIX_JAVA_HOME` in the installation `.env`;
when both are available, changing either folder rebuilds the local bridge JAR.
The save review shows both paths. A missing dependency can remain pending while
the other folder is saved. Restart a standalone MCP client after saving, or
allow the connected OpenClaw runtime to reload. Initial setup can open the
dashboard even when Java or AR API is missing; a notice directs the user to
these folder controls. Kaazing is an external connection and is checked with
the environment Test buttons.

The saved folder shows the AR API JAR and its manifest version. If it contains
a single identifiable `cmdbapi*.jar`, the Dashboard also shows the CMDB SDK
JAR and its Maven or manifest version. On fresh installations the installer can assemble
the library folder from separate AR API and CMDB installations. The setup
preview shows the source paths and versions for each choice.
[Selecting BMC libraries during setup](installation.md#guided-setup)

**CMDB support in the running bridge** comes from an authenticated local health
check. **Active** means the bridge loaded its CMDB provider and SDK classes.
**Inactive** means the bridge reported that the provider is unavailable.
**Unconfirmed** covers older bridges that omit the capability and bridges whose
health response could not be verified. Opening the Dashboard reads this status
without starting the bridge or contacting a Helix environment.

The Dashboard keeps the last Kaazing Test result for each environment in its
private state directory, so refreshing the page, restarting the Dashboard, or
saving unrelated settings does not mark a successful test as untested. The
environment tab labels this as the last test; run Test again after changing the
external gateway or when current connectivity matters.
After upgrading from a release that did not save Kaazing results, run Test once
for each environment to establish the remembered statuses.

Each environment owns exactly one policy with the canonical internal name
`dev`, `qa`, or `prod`; the assignment cannot be changed. Older policy names are
migrated to these names on the first successful dashboard save. All three start
with writes disabled (`read_only` internally), but an administrator can enable
the same controlled `read_write` workflow for any environment, including PROD.
The dashboard labels this setting **Write access** because form reads are always
enabled in dashboard-managed policies. Reviewed SQL reads remain optional.
Human approval and a non-empty reason are mandatory whenever writes are
enabled. Write scopes may use exact form and field allowlists or explicit
allow-all modes. The approval and reason guarantees are not exposed as
optional dashboard controls.

The low-level `allow_form_reads` setting remains part of the YAML contract for
specialized headless policies and compatibility. The dashboard does not expose
it and writes `allow_form_reads: true` for DEV, QA, and PROD whenever settings
are saved.

Controls follow their effective policy dependencies in the dashboard:

- read limits and form permissions remain available because form reads are a
  core gateway capability;
- SQL object controls require reviewed SQL reads and a saved credential with
  AR System administrator permission; and
- write rate and write-scope controls require controlled writes.

The environment view groups these dependencies by resource. **Form
permissions** contains the shared form boundary plus separate readable-field
and writable-form subsections; the write subsection appears only when controlled
writes are enabled. **SQL read permissions** is a separate card containing its
own enable switch and shows its object scope only while reviewed SQL reads are
enabled. The form card's status badge exposes the effective write state without
requiring the user to infer it from disabled controls.

Selecting a general `Allow every ...` option hides its redundant allowlist or
mapping editor. Clearing it reveals the editor again with its unsaved
selection still intact. Once a broad mode is saved, the corresponding explicit
allowlist is normalized to empty as required by the configuration contract.

The writable-form `Allow every form` option remains inside the general form
boundary: it means every form already in scope, not a bypass of that boundary.
Because its effective form set may change, enabling it automatically enables
and locks the global create and update options for every non-sensitive field.

With explicit writable forms, those global field options disappear. Each form
card instead lets the administrator choose every non-sensitive field or an
exact field list, independently for create and update. Selecting the per-form
broad option hides that form's redundant field picker. Sensitive-field
protections apply in every mode. New forms or fields can enter a broad scope
automatically, so broad modes are highlighted during save review.

Inactive controls retain their loaded values unless the configuration contract
requires them to be empty. Enabling controlled writes always enables and locks
human approval because it is mandatory.

Form allowlists use searchable multi-select catalogs. After a form is selected,
the dashboard loads its field metadata on demand for readable, creatable, and
updatable field selection. The catalogs query metadata only: they never read
form records or write to Helix. Discovery uses the saved credential for the
selected environment and is intentionally independent of the current access
policy so that an administrator can add a form that is not permitted yet.

Catalog requests are bounded, searchable, cached according to the configured
metadata TTL, and protected by the same loopback and request-token controls as
configuration writes. The dashboard may start the local AR API bridge for
metadata discovery and keeps an owned bridge available until the dashboard
stops. Fields matching the configured sensitive-name protections cannot be
selected.

When SQL reads are enabled, the allowed-object editor provides the same
searchable selection flow using qualified `schema.object` names and object
types. Its fixed metadata query reads only the PostgreSQL catalogs and excludes
system schemas. BMC AR API SQL normally requires an administrative credential;
the dashboard therefore runs a bounded, one-row catalog query to verify that
capability for each saved environment credential. It does not read application
records. While verification is in progress, or after administrator access is
confirmed as unavailable, the SQL enable switch is disabled. A confirmed
non-administrator result is shown explicitly and prevents SQL reads from being
enabled in a save request.

Connectivity, bridge, and credential failures are reported as an unverified
state with a **Retry** action; they are not misreported as missing administrator
permission. Replacing a credential also keeps SQL unavailable until the new
credential is saved and checked. Form reads and controlled form writes remain
independent of this SQL capability check. Existing SQL allowlists remain
preserved when SQL is unavailable.

The dashboard does not expose manual text or JSON editors. Values already in the
configuration remain visible as selected items and are preserved even when the
environment no longer returns them. Advanced cases that cannot be represented
by the metadata selectors can be configured directly in `helix.yaml`. Saving
through the dashboard normalizes the YAML representation; comments in
`helix.yaml` are not retained.

## Sensitive-field protection

Sensitive-field protection is enforced before form and field allowlists. The
comparison is case-insensitive: `sensitive_fields` rejects exact field names,
while `sensitive_field_markers` rejects any field name containing a configured
marker. The default values for every environment are:

```yaml
sensitive_fields:
  - Password
  - Authentication String
  - Access Token
  - Refresh Token
  - API Key
  - Private Key
sensitive_field_markers:
  - password
  - passwd
  - token
  - secret
  - api key
  - private key
  - credential
  - authentication string
```

These controls deliberately do not appear in the dashboard because weakening
them can expose credentials or other secret material through otherwise broad
field permissions. The dashboard preserves each policy's loaded values when it
saves other settings. An administrator who has a justified exceptional case
can edit the corresponding policy directly in `helix.yaml`, then restart the
MCP client; removing a protection should be treated as a security-sensitive
configuration change.

The Client Gateway ports remain fixed at `46000`, `47000`, and `48000` for
DEV, QA, and PROD. The remote destinations reached by those listeners belong
to the authorized external connectivity layer and are outside this dashboard.

## Credential handling

Credentials are write-only in the browser:

- the state API returns only configured, source, and editable flags;
- usernames, passwords, authentication strings, and raw secret references are
  never returned;
- leaving replacement disabled preserves the existing credential;
- credentials supplied by the process environment cannot be replaced by the
  dashboard;
- credentials written to `.env` remain JSON values and the file is forced to
  private permissions on platforms that support POSIX modes.

The dashboard uses the existing per-environment credential contract. Treat
the browser session and local account as administrative access.

Credentials are independent. Each environment becomes available when its own
credential is saved; no credential is required for an environment that the
user does not intend to use. Missing credentials disable only their associated
targets, metadata catalogs, SQL capability check, and live Test button. The
summary therefore reports how many environments are configured rather than
treating three credentials as a global readiness requirement.

## Server updates

The **Server** card in the top summary shows the active release status and
latest stable version, matching the Helix MCP Knowledge dashboard. It checks
automatically when the page opens and also provides an explicit refresh action.
Checking never changes the installation. Installing is a separate, explicitly
confirmed action and is available only after setup has created the stable
launcher.

The update runs in a detached worker because the dashboard's own Python runtime
may be replaced. The page temporarily loses its loopback connection, polls for
the new dashboard process, and renews its session before refreshing metadata.
If there are unsaved changes, the live controls and original configuration
revision stay intact; otherwise the page loads the current saved state. The worker
uses the private GitHub CLI provisioned by setup, verifies the GitHub release
digest and signed build provenance, installs an isolated runtime, backs up
local configuration and state, rebuilds the Java bridge, runs readiness checks,
and switches both stable launchers only after validation. It restarts the
persistent manager and verifies the new dashboard version and workspace before
committing the transaction. Failed updates keep or restore the previous active
runtime and restart its dashboard manager. See [Installation](installation.md)
for the complete transaction and client restart behavior.

For OpenClaw-managed installations, the update reads the exposed-tool catalog
from the newly installed runtime before replacing the OpenClaw definition.
This ensures that tools introduced by the target release are included in the
automatic reload rather than inheriting the previous release's filter.

## Reconnecting without losing edits

When a Dashboard restart or update invalidates the page's token, the page
renews its session for the same installation and retries the rejected request
once. Concurrent rejected requests share one renewal. Only the explicit
`DASHBOARD_TOKEN_INVALID` response permits a retry: the server returns it
before dispatching the operation. Connection failures, lost responses, other
403 responses and configuration conflicts do not replay a save or update.

The connection notice explains recovery and offers **Reconnect without losing
changes** if renewal fails. Keep the page open while retrying. Recovery does
not reload the page or replace dirty controls, so incomplete values, field/form
selections and replacement credentials remain available. Credentials and drafts
are not copied into local storage, session storage, URLs or logs. Closing or
manually reloading the page still discards unsaved edits.
Pages opened on a release predating this recovery code must first load the
updated page; already downloaded browser code cannot gain recovery retroactively.

Managed-update reconnection refreshes visible metadata selectors, including
writable forms, while retaining selections and edits on other tabs. The
original configuration revision is preserved: if saved configuration changed
elsewhere, the existing conflict check prevents an overwrite. Recovery does
not automatically save edits, resolve conflicts or approve a new operation.

## Save transaction

Every state response includes a revision derived from both `helix.yaml` and
`.env`. A save is rejected if either file changed after the page loaded.

For an accepted save, the service:

1. validates the closed browser payload;
2. builds a complete candidate configuration in memory;
3. validates it through `SingleInstanceConfig`;
4. writes same-directory temporary files and replaces the targets atomically;
5. reloads both files through the normal runtime loaders;
6. restores the previous bytes if final validation fails;
7. asks OpenClaw to dispose the cached MCP runtime when this is an
   OpenClaw-managed installation.

The MCP server still loads configuration at process startup. OpenClaw-managed
installations apply a successful save automatically through `mcp reload`; the
next OpenClaw tool request starts a fresh stdio process. A reload failure does
not roll back a valid saved configuration and is reported as requiring manual
reload. Codex, Claude, and other standalone clients must reconnect their own
MCP process. Reconnection discards in-memory clients and caches and causes all
pending plans to be checked again against current policy before application.

## HTTP security boundary

The dashboard:

- binds only to a loopback host;
- validates the `Host` and browser `Origin` headers;
- requires a process-local random token for every POST request and embeds it in
  the loopback-served page, so opening the normal dashboard URL needs no token;
- renews that token through the no-store `/api/session` GET, which requires a
  non-simple reconnect header, validates any supplied Origin, and sends no CORS
  permission; the browser also checks the installation identity before reuse;
- bounds JSON request bodies to 64 KiB;
- serves restrictive CSP, no-store, no-referrer, and anti-framing headers;
- suppresses HTTP request logging;
- returns stable, sanitized errors without rejected values.

The state endpoint contains no paths beyond file names and no secret material.
The embedded token protects browser mutations together with the origin checks;
it is not a boundary against another local process that can access loopback.
Lifecycle endpoints expose a non-secret installation fingerprint only to
distinguish the dashboard from another local installation during startup. The
dashboard is not designed for remote exposure. Do not publish the port through
a reverse proxy, tunnel, or shared network listener.
