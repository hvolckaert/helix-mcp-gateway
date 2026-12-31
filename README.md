# Helix MCP Gateway

[![CI](https://github.com/hvolckaert/helix-mcp-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/hvolckaert/helix-mcp-gateway/actions/workflows/ci.yml)
[![Release](https://github.com/hvolckaert/helix-mcp-gateway/actions/workflows/release.yml/badge.svg)](https://github.com/hvolckaert/helix-mcp-gateway/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Policy-controlled MCP access to BMC Helix through the AR API.**

Helix MCP Gateway is an independent local MCP server that enables authorized
AI agents to interact with BMC Helix through the AR API. It provides bounded
reads, reviewable SQL, and human-approved write workflows across DEV, QA, and
PROD without redistributing proprietary BMC libraries.

The gateway is designed for BMC Helix professionals who already have an
authorized local runtime. It is not a hosted service and does not bypass the
permissions of the Helix account.

A built-in [configuration dashboard](#configuration-dashboard) provides a local
graphical interface for environment access, policies, checks, and updates.

For one agent using both servers, see the
[Knowledge + Gateway agent architecture](https://github.com/hvolckaert/helix-mcp-knowledge/blob/main/docs/agent-architecture.md).
Knowledge supplies documentary evidence; Gateway supplies authorized live
observation and governed actions. They remain separate MCP servers.

## Why it exists

Giving an AI agent direct, unrestricted access to an enterprise service
management platform is unsafe. This gateway places explicit policy and review
boundaries between the agent and Helix:

- every operation selects `dev`, `qa`, or `prod` explicitly;
- form and field access is constrained by policy;
- SQL is read-only, allowlisted, bounded, and executed only after review;
- creates and updates use a mandatory plan/review/apply workflow;
- every environment starts read-only and may enable controlled writes through
  its explicit policy;
- audit, metrics, and public errors exclude arguments and business payloads.

Deletion, attachments, bulk writes, and direct database connections are not
exposed.

## Architecture

```mermaid
flowchart LR
    C[MCP client] --> G[Python MCP gateway<br/>targeting, policy, limits, approval]
    G --> P[(Encrypted temporary plans)]
    G --> O[(Sanitized audit and metrics)]
    G -->|authenticated loopback| J[Local Java bridge]
    J --> K[BMC Helix Client Gateway]
    K --> H[Authorized BMC Helix environment]
```

The Python process communicates with a managed Java bridge over loopback. A
persisted installation derives a domain-separated bridge token from its
private plan key, allowing its local dashboard and MCP processes to reuse the
same authenticated bridge. Stateless instances use an ephemeral token. Bridge
identity is verified with an HMAC challenge before credentials are sent. The
bridge uses the official AR API libraries already installed on the user's
machine. Those proprietary libraries are never copied into this repository,
the wheel, or a GitHub release.

## Why AR API instead of REST only?

The gateway deliberately uses the official BMC AR System Java API as its
integration boundary. This allows it to reuse an authorized local Developer
Studio installation, Client Gateway routing, and the permissions of the
selected Helix account for form metadata, bounded reads, controlled writes,
and administrator-only SQL through AR API.

This is not a claim that REST is unsuitable. It is an architectural choice for
teams that already operate the AR API runtime and need those capabilities
behind one policy and approval layer. The gateway never connects directly to
the database, and the user-supplied proprietary BMC libraries remain local.

## Capabilities

The server exposes 28 MCP tools:

| Area | Tools | External effect |
| --- | --- | --- |
| CMDB instances | `cmdb_get_instance`, `cmdb_plan_create_ci`, `cmdb_plan_create_relationship` | Exact-key SDK reads and reviewable creates for computer systems and dependencies |
| Targets and health | `list_targets`, `health_check` | Local catalog and bounded connectivity probes |
| Form reads | `list_forms`, `list_form_fields`, `get_form_field_definition`, `list_form_views`, `get_form_view_definition`, `get_form_field_selection_values`, `get_form_field_menu_metadata`, `resolve_form_field_menu_values`, `query_form`, `get_entry` | Policy-filtered field and view definitions, PWA display properties, typed defaults and limits, ENUM labels, CHAR menus, and bounded records |
| Database metadata | `list_database_objects`, `list_database_columns`, `describe_database_object` | Administrator-only catalog reads through AR API |
| Read-only SQL | `plan_sql_query`, `get_sql_query_plan`, `execute_sql_query`, `cancel_sql_query_plan` | Reviewable, bounded, single-use SQL execution |
| Controlled writes | `plan_create_entry`, `apply_create_entry`, `plan_update_entry`, `apply_update_entry` | Human-approved single-entry creates and updates |
| Write-plan lifecycle | `get_write_plan`, `cancel_write_plan` | Inspection or cancellation of temporary plans |

See the complete [MCP tool catalog](docs/mcp-tools.md).

Approved updates check both Modified Date and the original requested-field
snapshot before writing. Successful writes include a bounded post-write
comparison identifying matching, differing or unverified fields. These are
optimistic checks and observations, not transaction or rollback guarantees.
See [write verification and limitations](docs/form-writes.md#verification).

All 19 read tools include a required `provenance` block with the environment,
authorized source identifiers, UTC read/acquisition times and fingerprints of
the applied policies. Cached results retain their original acquisition time;
cached metadata used by a fresh read is identified separately. See the
[read provenance contract](docs/mcp-tools.md#read-provenance).

## Configuration dashboard

Guided setup installs and opens a local browser-based Dashboard at
<http://127.0.0.1:8766/>. It remains available independently of the MCP client.

![Gateway configuration dashboard showing DEV, QA and PROD tabs, controlled write access, request limits and a selector with fictional forms](docs/images/configuration-dashboard.png)

*The actual Dashboard interface rendered with fictional demonstration data.
No live Helix connection, private configuration, or credential values were used.*

Use the Dashboard to:

- configure DEV, QA, and PROD credentials independently;
- browse and select allowed forms and fields, including controlled write scope;
- set read and write limits and review configuration changes before saving;
- select local Java and AR API library folders and run readiness and connection
  checks;
- check for updates and explicitly install verified releases with backup and
  rollback support.

These controls manage local Gateway settings. Helix account permissions still
apply, and record changes still require the plan/review/apply workflow.
The Dashboard listens only on loopback and is intended for local use.

See the [Dashboard guide](docs/dashboard.md) for all settings and the
[installation guide](docs/installation.md#local-dashboard) for setup and startup.

## Security model

- The effective BMC permissions always come from the selected Helix account.
- Configuration policies can reduce those permissions but cannot expand them.
- SQL execution and database metadata require an AR System administrator
  account.
- Write plans bind the environment, form, values, reason, and precondition to
  a digest that must be supplied during the later apply call.
- [Native Clear](docs/form-writes.md#clear-one-optional-character-field)
  accepts JSON `null` for one optional CHAR field in an approved update.
  The gateway verifies the stored NULL before reporting success.
- Cancelling a request can leave a write in effect. Check the
  [plan state](docs/form-writes.md#cancellation-during-apply) and reconcile
  uncertain outcomes with an authorized read. The gateway never resends
  an interrupted write automatically.
- Optional persistent plans are encrypted with AES-256-GCM using a separate
  local key.
- Logs and audit records use closed schemas and omit tool arguments, SQL,
  credentials, form values, and returned rows.

Read [SECURITY.md](SECURITY.md) and the
[observability contract](docs/observability.md) before using the gateway with
a real environment.

## Requirements

The gateway uses the official MCP Python SDK `>=2.3.0,<3`. It supports legacy
MCP initialization and the 2026-07-28 protocol through the same 25 tools, over
stdio or authenticated loopback Streamable HTTP. Existing client launchers and
gateway configuration do not need to change. Managed installations receive the
SDK migration when updating to a release containing this change; installing
SDK 2.x into an older gateway runtime is not supported.

- Python 3.12;
- a Java 17 or later JDK with the required compiler modules;
- an authorized BMC Developer Studio / AR System Java API installation;
- a configured local BMC Helix Client Gateway connection to the permitted
  Helix environments;
- an authorized credential for each environment the user intends to enable;
  DEV, QA, and PROD are configured independently.

Only Python is required to create the installation. Guided setup can open the
dashboard while the other runtime requirements remain pending.

GitHub CLI is not a system prerequisite. Guided setup installs a private,
pinned copy for verified managed updates without `sudo`, `gh auth login`, or
changes to the user's `PATH`.

The exact supported setup and its current limitations are documented in
[Installation](docs/installation.md).

## Quick start

Install a verified release wheel in a virtual environment, then run guided
setup and preflight with explicit paths:

```text
python3.12 -m venv /path/to/helix-mcp/venv
/path/to/helix-mcp/venv/bin/python -m pip install /path/to/release.whl
/path/to/helix-mcp/venv/bin/helix-mcp-setup
/path/to/helix-mcp/venv/bin/helix-mcp-check \
  --dotenv /path/returned/by/setup/.env \
  --live \
  --environment dev
```

The setup command generates local configuration and creates the encryption key.
On a fresh install, setup detects AR API and CMDB SDK folders, shows their
versions and links the selected JARs into the Gateway data directory. A single
combination is automatic. With several choices, select one in the terminal
or specify `--arapi-lib-dir` and `--cmdb-sdk` for unattended setup.
When Java and AR API are available, it compiles the Java bridge against the
user's AR API installation. It also attempts to install the project-managed
GitHub CLI used to verify release provenance. Missing runtime dependencies are
reported as `needs_attention`; the dashboard still opens so their folders can
be selected later. Existing credentials and nonempty settings are preserved.
After setup it installs a persistent
per-user dashboard service,
starts it, and opens it in the default browser. Setup also creates stable MCP
and dashboard launchers; clients and the dashboard service keep those commands
while managed updates switch the validated runtime behind them. By default,
setup detects an available OpenClaw command, registers the MCP launcher and
verifies its tool catalog automatically.
Use `--client standalone` when another MCP client will own the integration.

The dashboard remains available on `http://127.0.0.1:8766/` independently of
the MCP process and is restored across supported user-session restarts. It
edits the fixed DEV, QA, and PROD access policies, configures
the loopback AR API bridge, discovers selectable form and field metadata,
replaces credentials without reading them back, and runs sanitized readiness
checks. It can check GitHub releases and, after explicit confirmation, install
a verified release into an isolated runtime with backup and rollback. Saving is
validated and atomic. OpenClaw-managed installations reload their cached MCP
runtime automatically after a save; other clients must reconnect their own
stdio process before using configuration changes.
An environment becomes available only after its own credential is configured.
Missing QA or PROD credentials do not block a configured DEV environment, and
the same rule applies independently to every environment.
Use `helix-mcp-setup --no-dashboard` to keep the dashboard service available
without opening a browser during headless or unattended setup.

When OpenClaw is not selected, register the absolute stable MCP command returned
by setup with the client.
The complete verified workflow is in
[Installation](docs/installation.md).

### MCP client configuration

Setup returns the absolute stable launcher for the installation. A generic
client entry looks like this:

```json
{
  "mcpServers": {
    "helix": {
      "command": "/path/to/per-user/data/helix-mcp/bin/helix-mcp",
      "args": []
    }
  }
}
```

Use the exact launcher returned by setup; native Windows uses its returned
`.cmd` path. The stable launcher keeps client configuration unchanged across
managed updates.

For development from a checkout:

```text
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ".[test]"
.venv/bin/python -m pytest -q
sh arapi-bridge/test.sh
```

Automated tests use fictional in-memory data and do not require access to BMC
Helix. Live tests are opt-in and must use an explicitly authorized target.

## Demonstrations

- [CMDB data-quality analysis](docs/use-cases/cmdb-data-quality.md): discover
  an authorized synthetic model, review a bounded read-only SQL plan, and
  explain relationship and freshness findings without modifying Helix.
- [Integrated Knowledge/Gateway CMDB case](https://github.com/hvolckaert/helix-mcp-knowledge/blob/main/docs/integrated-cmdb-data-quality-case.md):
  combine versioned documentary evidence with the approved synthetic DEV read
  while keeping observations and inferences separate.
- [Controlled form update](docs/use-cases/controlled-form-update.md): stage one
  synthetic DEV update, require approval in a later turn, verify the result,
  and demonstrate a form-level PROD policy boundary.
- [Integrated Knowledge/Gateway controlled update](https://github.com/hvolckaert/helix-mcp-knowledge/blob/main/docs/integrated-controlled-update-case.md):
  establish the official and project authority chain before planning, approving,
  applying, and verifying the same synthetic DEV change.

Short sanitized video versions are planned. The written cases contain the
reproducible prompts, approval boundaries, results, and limitations today.

## Limitations

- Live operation requires user-supplied BMC AR API libraries, Client Gateway
  connectivity, and authorized credentials.
- The complete installation has been validated on Ubuntu under WSL2 and on
  native Windows. macOS is not validated.
- Database metadata and SQL require an AR System administrator account.
- Generic stdio clients must reconnect after configuration changes. Managed
  OpenClaw installations are reloaded automatically by the dashboard.
- Deletion, attachments, bulk writes, direct database access, and autonomous
  remediation are intentionally outside the exposed tool surface.
- The current release is intended for controlled evaluation, not unattended
  production automation.

See the [compatibility matrix](docs/compatibility.md) and the detailed
[installation limitations](docs/installation.md) before adopting the gateway.

## Project status

The project is under active development. The current release line is suitable
for controlled evaluation by qualified BMC Helix professionals. Test the exact
policy against a non-production environment before enabling any write scope.

## Roadmap

- expand public evidence for additional MCP clients and supported platforms;
- publish sanitized recordings of the two reproducible use cases;
- incorporate external feedback while preserving the explicit policy,
  approval, and audit boundaries.

## Documentation

- [Documentation index](docs/README.md)
- [Installation](docs/installation.md)
- [Compatibility matrix](docs/compatibility.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Configuration](docs/configuration-loading.md)
- [Local configuration dashboard](docs/dashboard.md)
- [Operations](docs/operations.md)
- [MCP tools](docs/mcp-tools.md)
- [Form reads](docs/form-query-service.md)
- [Human-approved writes](docs/form-writes.md)
- [SQL through AR API](docs/sql.md)
- [Development and testing](docs/development.md)
- [Controlled external evaluation](docs/evaluation-guide.md)

## Contact and support

- Use [GitHub Issues](https://github.com/hvolckaert/helix-mcp-gateway/issues)
  for sanitized bug reports, feature proposals, and support requests.
- Read [CONTRIBUTING.md](CONTRIBUTING.md) before proposing a significant
  change.
- Report vulnerabilities only through the private process in
  [SECURITY.md](SECURITY.md).
- Maintainer: [Hugo Volckaert](https://github.com/hvolckaert).

Never include credentials, private endpoints, organization names, private form
or field names, SQL, record values, or raw diagnostics in a public issue.

## License and trademarks

Original project code is available under the [MIT License](LICENSE). BMC
software and libraries are not included and are governed by their respective
licenses.

This is an independent project. It is not affiliated with, sponsored by, or
endorsed by BMC Software, Inc. BMC, BMC Helix, and related product names are
trademarks of their respective owners.
