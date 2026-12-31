"""Reproducible MCP stdio E2E with a managed Java bridge test double."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from anyio.abc import ObjectSendStream
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.shared.message import SessionMessage

from tests.support.java_bridge import available_port, build_test_runtime

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOCAL_E2E_ENABLED = os.environ.get("HELIX_LOCAL_E2E_TESTS") == "1"

FORM = "Sample:Form"
ENTRY_ID = "000000000000001"
CREATED_ENTRY_ID = "000000000000999|000000000000007"
USERNAME = "java-bridge-user"
PASSWORD = "java-bridge-password-never-expose"
FIELDS = ("Request ID", "Name", "Count", "Enabled", "Description")
EXPECTED_TOOLS = {
    "apply_create_entry",
    "apply_update_entry",
    "cancel_sql_query_plan",
    "cancel_write_plan",
    "describe_database_object",
    "get_entry",
    "get_form_field_menu_metadata",
    "get_form_field_definition",
    "list_form_views",
    "get_form_view_definition",
    "get_form_field_selection_values",
    "get_sql_query_plan",
    "get_write_plan",
    "health_check",
    "list_database_columns",
    "list_database_objects",
    "list_form_fields",
    "list_forms",
    "list_targets",
    "cmdb_get_instance",
    "cmdb_plan_create_ci",
    "cmdb_plan_create_relationship",
    "plan_create_entry",
    "plan_sql_query",
    "plan_update_entry",
    "query_form",
    "resolve_form_field_menu_values",
    "execute_sql_query",
}

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.local_e2e,
    pytest.mark.skipif(
        not LOCAL_E2E_ENABLED,
        reason="set HELIX_LOCAL_E2E_TESTS=1 for the local stdio E2E",
    ),
]


def test_reproducible_stdio_read_write_flow(tmp_path: Path) -> None:
    """Exercise the real MCP process without external Helix dependencies."""

    bridge_jar, library_dir = build_test_runtime(tmp_path)
    bridge_port = available_port()
    config_path = tmp_path / "helix.yaml"
    dotenv_path = tmp_path / ".env"
    _write_config(config_path, bridge_port)
    with tempfile.TemporaryDirectory(
        prefix="helix-mcp-e2e-state-",
        dir="/tmp",
    ) as state_directory:
        state_path = Path(state_directory)
        audit_path = state_path / "audit.jsonl"
        _write_dotenv(
            dotenv_path,
            config_path=config_path,
            bridge_jar=bridge_jar,
            library_dir=library_dir,
            audit_path=audit_path,
            write_plan_db=state_path / "write-plans.sqlite3",
            write_plan_key=_write_plan_key(state_path),
        )

        asyncio.run(
            _reproducible_stdio_read_write_flow(
                dotenv_path=dotenv_path,
                audit_path=audit_path,
                bridge_port=bridge_port,
            )
        )


class _ClientTrace(ObjectSendStream[SessionMessage]):
    """Forward stdio traffic unchanged and retain only correlation IDs."""

    def __init__(self, stream: ObjectSendStream[SessionMessage]) -> None:
        self.stream = stream
        self.requests: dict[str, list[str | int]] = {}
        self.cancellations: list[str | int] = []

    async def send(self, item: SessionMessage) -> None:
        await self.stream.send(item)
        message = item.message
        if isinstance(message, types.JSONRPCRequest):
            if message.method == "tools/call" and message.params:
                name = message.params["name"]
                self.requests.setdefault(name, []).append(message.id)
        elif (
            isinstance(message, types.JSONRPCNotification)
            and message.method == "notifications/cancelled"
        ):
            assert message.params
            self.cancellations.append(message.params["requestId"])

    async def aclose(self) -> None:
        await self.stream.aclose()


@pytest.mark.parametrize(
    "description", ["updated through local E2E", None], ids=["set", "clear"]
)
@pytest.mark.parametrize("cancel_tool", ["apply_update_entry", "get_entry"])
def test_client_cancels_only_selected_request(
    tmp_path: Path, cancel_tool: str, description: str | None
) -> None:
    """Interrupt one of two simultaneous calls and reuse the same session."""
    jar, libraries = build_test_runtime(tmp_path)
    port = available_port()
    config = tmp_path / "helix.yaml"
    dotenv = tmp_path / ".env"
    audit = tmp_path / "audit.jsonl"
    _write_config(config, port, request_timeout=30)
    _write_dotenv(
        dotenv,
        config_path=config,
        bridge_jar=jar,
        library_dir=libraries,
        audit_path=audit,
        write_plan_db=tmp_path / "write-plans.sqlite3",
        write_plan_key=_write_plan_key(tmp_path),
    )
    params = _stdio_parameters(dotenv, port)
    assert params.env is not None
    params.env["HELIX_ARAPI_TEST_BARRIERS"] = str(tmp_path)

    async def scenario() -> None:
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log:
            async with (
                asyncio.timeout(45),
                stdio_client(params, errlog=log) as (reader, writer),
            ):
                trace = _ClientTrace(writer)
                async with ClientSession(reader, trace) as session:
                    await session.initialize()
                    await _cancel_from_client(
                        session, tmp_path, cancel_tool, description
                    )
                assert len(trace.requests["apply_update_entry"]) == 1
                assert trace.cancellations == [trace.requests[cancel_tool][0]]
            await _wait_until_port_closed(port)
            log.seek(0)
            _assert_no_business_data(log.read())

    asyncio.run(scenario())
    assert (tmp_path / "updates").read_text() == "1"
    text = audit.read_text(encoding="utf-8")
    _assert_no_business_data(text)
    events = [json.loads(line) for line in text.splitlines()]
    assert [e["tool"] for e in events if e["outcome"] == "cancelled"] == [
        cancel_tool
    ]


async def _cancel_from_client(
    session: ClientSession,
    root: Path,
    cancel_tool: str,
    description: str | None,
) -> None:
    cancel_update = cancel_tool == "apply_update_entry"

    async def wait_for_response(operation: str) -> None:
        async with asyncio.timeout(10):
            while not (root / f"{operation}.waiting").exists():
                await asyncio.sleep(0.01)

    values = {"Description": description}
    plan = await _plan_update(
        session, values=values, reason="exercise client cancellation"
    )
    assert plan["current_values"] == {"Description": "initial description"}
    assert plan["proposed_values"] == values

    async def inspect() -> dict[str, Any]:
        result = await session.call_tool(
            "get_write_plan",
            {"environment": "dev", "plan_id": plan["plan_id"]},
        )
        assert not result.is_error
        saved = result.structured_content
        assert saved["plan_id"] == plan["plan_id"]
        assert saved["plan_digest"] == plan["plan_digest"]
        return saved

    update_hold = root / "update.hold"
    read_hold = root / "read.hold"
    update_hold.touch()
    async with asyncio.TaskGroup() as tasks:
        try:
            update = tasks.create_task(_apply_update(session, plan))
            await wait_for_response("update")
            assert (await inspect())["status"] == "applying"
            # Arm the read only after the update's own preflight reads.
            read_hold.touch()
            read = tasks.create_task(_get_entry(session, ENTRY_ID))
            await wait_for_response("read")
            target, sibling = (
                (update, read) if cancel_update else (read, update)
            )
            target.cancel()
            with pytest.raises(asyncio.CancelledError):
                await target
            assert target.cancelled()

            # The SDK can return to the client before G1 finishes saving.
            if cancel_update:
                async with asyncio.timeout(10):
                    while (saved := await inspect())["status"] == "applying":
                        await asyncio.sleep(0.01)
                assert saved["status"] == "outcome_unknown"
                assert (
                    not saved["proposed_values"]
                    and not saved["current_values"]
                )
                assert (
                    not saved["reason"] and saved.get("precondition") is None
                )
            else:
                assert (await inspect())["status"] == "applying"
            assert not sibling.done()
        finally:
            read_hold.unlink(missing_ok=True)
            update_hold.unlink(missing_ok=True)

    # The double stored the update before withholding the response.
    observed = await _get_entry(session, ENTRY_ID)
    assert observed["Description"] == values["Description"]
    if cancel_update:
        assert read.result() == observed
        assert (await inspect())["status"] == "outcome_unknown"
    else:
        assert not update.result().is_error
        receipt = update.result().structured_content
        assert receipt["status"] == "applied"
        assert receipt["verification"]["status"] == "matched"
        assert (await inspect())["status"] == "applied"


def test_write_plan_survives_complete_stdio_restart(tmp_path: Path) -> None:
    """Persist one pending plan across two independent MCP processes."""

    bridge_jar, library_dir = build_test_runtime(tmp_path)
    bridge_port = available_port()
    config_path = tmp_path / "helix.yaml"
    dotenv_path = tmp_path / ".env"
    _write_config(config_path, bridge_port)
    with tempfile.TemporaryDirectory(
        prefix="helix-mcp-e2e-state-",
        dir="/tmp",
    ) as state_directory:
        state_path = Path(state_directory)
        _write_dotenv(
            dotenv_path,
            config_path=config_path,
            bridge_jar=bridge_jar,
            library_dir=library_dir,
            audit_path=state_path / "audit.jsonl",
            write_plan_db=state_path / "write-plans.sqlite3",
            write_plan_key=_write_plan_key(state_path),
        )

        asyncio.run(
            _write_plan_restart_flow(
                dotenv_path=dotenv_path,
                bridge_port=bridge_port,
            )
        )


@pytest.mark.parametrize("recover_with_health_check", (False, True))
def test_surviving_stdio_client_recovers_after_bridge_owner_closes(
    tmp_path: Path,
    recover_with_health_check: bool,
) -> None:
    """Keep one real MCP process connected after the bridge owner exits."""
    bridge_jar, library_dir = build_test_runtime(tmp_path)
    bridge_port = available_port()
    config_path = tmp_path / "helix.yaml"
    dotenv_path = tmp_path / ".env"
    _write_config(config_path, bridge_port)
    _write_dotenv(
        dotenv_path,
        config_path=config_path,
        bridge_jar=bridge_jar,
        library_dir=library_dir,
        audit_path=tmp_path / "audit.jsonl",
        write_plan_db=tmp_path / "write-plans.sqlite3",
        write_plan_key=_write_plan_key(tmp_path),
    )

    async def scenario() -> None:
        ready = asyncio.Event()
        stop_owner = asyncio.Event()
        parameters = _stdio_parameters(dotenv_path, bridge_port)

        async def owner() -> None:
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log:
                async with (
                    stdio_client(parameters, errlog=log) as streams,
                    ClientSession(*streams) as session,
                ):
                    await session.initialize()
                    ready.set()
                    await stop_owner.wait()

        owner_task = asyncio.create_task(owner())
        try:
            async with asyncio.timeout(45):
                await ready.wait()
                with tempfile.TemporaryFile(
                    mode="w+", encoding="utf-8"
                ) as log:
                    async with (
                        stdio_client(parameters, errlog=log) as streams,
                        ClientSession(*streams) as session,
                    ):
                        await session.initialize()
                        before = await _get_entry(session, ENTRY_ID)
                        stop_owner.set()
                        await owner_task
                        await _wait_until_port_closed(bridge_port)
                        if recover_with_health_check:
                            await session.call_tool(
                                "health_check",
                                {"environment": "dev", "force_refresh": True},
                            )
                        # This request uses the existing MCP session and its
                        # existing HTTP client, with no dashboard restart.
                        after = await _get_entry(session, ENTRY_ID)
                        assert after == before
                        health = await session.call_tool(
                            "health_check",
                            {"environment": "dev", "force_refresh": True},
                        )
                        assert health.is_error is False
                        assert (
                            next(
                                check
                                for check in health.structured_content[
                                    "checks"
                                ]
                                if check["component"] == "arapi_bridge"
                            )["status"]
                            == "healthy"
                        )
                await _wait_until_port_closed(bridge_port)
        finally:
            stop_owner.set()
            owner_task.cancel()
            await asyncio.gather(owner_task, return_exceptions=True)

    asyncio.run(scenario())
    operations = (tmp_path / "operations.jsonl").read_text(encoding="utf-8")
    events = [json.loads(line)["event"] for line in operations.splitlines()]
    assert "arapi_bridge_owner_stopping" in events
    assert "arapi_bridge_recovery_started" in events
    assert "arapi_bridge_recovered" in events
    _assert_no_business_data(operations)


async def _reproducible_stdio_read_write_flow(
    *,
    dotenv_path: Path,
    audit_path: Path,
    bridge_port: int,
) -> None:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("HELIX_")
    }
    environment.update(
        {
            "HELIX_ARAPI_BRIDGE_PORT": str(bridge_port),
            "HELIX_ARAPI_TEST_DATA": "true",
        }
    )
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "helix_mcp.server", "--dotenv", str(dotenv_path)],
        cwd=PROJECT_ROOT,
        env=environment,
    )

    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
        async with (
            stdio_client(parameters, errlog=stderr) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            assert {tool.name for tool in tools.tools} == EXPECTED_TOOLS

            await _assert_targets_and_health(session)
            await _assert_reads_and_errors(session)
            await _assert_two_phase_sql(session)
            await _assert_two_phase_writes(session)

        stderr.seek(0)
        captured = stderr.read()

    await _wait_until_port_closed(bridge_port)
    audit_text = audit_path.read_text(encoding="utf-8")
    metrics_text = (audit_path.parent / "metrics.json").read_text(
        encoding="utf-8"
    )
    operation_text = (audit_path.parent / "operations.jsonl").read_text(
        encoding="utf-8"
    )
    audit_events = [
        json.loads(line) for line in audit_text.splitlines() if line
    ]
    assert audit_events
    assert all(event["event"] == "tool_call" for event in audit_events)
    assert {event["outcome"] for event in audit_events} == {
        "error",
        "success",
    }
    original, replay = [
        event
        for event in audit_events
        if event["tool"] == "apply_create_entry"
        and event["outcome"] == "success"
    ]
    assert original["native_id_category"] == "accepted"
    assert original["bridge_has_entry_id"] is True
    assert original["client_has_entry_id"] is True
    assert (
        original["result_has_entry_id"]
        is replay["result_has_entry_id"]
        is True
    )
    assert (
        not {
            "native_id_category",
            "bridge_has_entry_id",
            "client_has_entry_id",
        }
        & replay.keys()
    )
    _assert_no_business_data(captured)
    _assert_no_business_data(audit_text)
    _assert_no_business_data(metrics_text)
    _assert_no_business_data(operation_text)
    metrics = json.loads(metrics_text)
    assert metrics["schema_version"] == 1
    assert any(
        item["tool"] == "apply_create_entry" and item["count"] >= 1
        for item in metrics["tools"]
    )
    operation_events = [
        json.loads(line) for line in operation_text.splitlines() if line
    ]
    assert any(
        event["event"] == "application_ready" for event in operation_events
    )
    assert any(
        event["event"] == "application_stopped" for event in operation_events
    )
    assert all("message" not in event for event in operation_events)


async def _write_plan_restart_flow(
    *,
    dotenv_path: Path,
    bridge_port: int,
) -> None:
    parameters = _stdio_parameters(dotenv_path, bridge_port)
    values = {
        "Name": "persisted-across-stdio-restart",
        "Description": "planned before the server restart",
    }
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as stderr:
        try:
            async with (
                stdio_client(parameters, errlog=stderr) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                plan = await session.call_tool(
                    "plan_create_entry",
                    {
                        "environment": "dev",
                        "form": FORM,
                        "values": values,
                        "reason": "verify persistence across MCP restart",
                    },
                )
                assert plan.is_error is False
                persisted = dict(plan.structured_content)
        except BaseExceptionGroup as exc:
            stderr.seek(0)
            raise AssertionError(stderr.read()) from exc

        await _wait_until_port_closed(bridge_port)
        try:
            async with (
                stdio_client(parameters, errlog=stderr) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                recovered = await session.call_tool(
                    "get_write_plan",
                    {
                        "environment": "dev",
                        "plan_id": persisted["plan_id"],
                    },
                )
                assert recovered.is_error is False
                assert recovered.structured_content["status"] == "pending"
                assert (
                    recovered.structured_content["proposed_values"] == values
                )
                applied = await session.call_tool(
                    "apply_create_entry",
                    {
                        "environment": "dev",
                        "plan_id": persisted["plan_id"],
                        "plan_digest": persisted["plan_digest"],
                    },
                )
                assert applied.is_error is False
                assert (
                    applied.structured_content["entry_id"] == CREATED_ENTRY_ID
                )
        except BaseExceptionGroup as exc:
            stderr.seek(0)
            raise AssertionError(stderr.read()) from exc

        stderr.seek(0)
        captured = stderr.read()

    await _wait_until_port_closed(bridge_port)
    _assert_no_business_data(captured)
    assert "persisted-across-stdio-restart" not in captured


async def _assert_targets_and_health(session: ClientSession) -> None:
    targets = await session.call_tool(
        "list_targets",
        {"include_disabled": False},
    )
    assert targets.is_error is False
    by_environment = {
        item["environment"]: item
        for item in targets.structured_content["targets"]
    }
    assert set(by_environment) == {"dev", "qa", "prod"}
    assert by_environment["dev"]["backends"] == ["arapi"]
    assert by_environment["dev"]["read_only"] is False
    assert by_environment["dev"]["capabilities"]["form_create"] is True
    assert by_environment["dev"]["capabilities"]["form_update"] is True
    assert by_environment["qa"]["read_only"] is True
    assert by_environment["prod"]["read_only"] is True

    health = await session.call_tool(
        "health_check",
        {"environment": "dev", "force_refresh": True},
    )
    assert health.is_error is False
    checks = {
        check["component"]: check
        for check in health.structured_content["checks"]
    }
    assert checks["arapi_bridge"]["status"] == "healthy"


async def _assert_reads_and_errors(session: ClientSession) -> None:
    forms = await session.call_tool(
        "list_forms",
        {
            "environment": "dev",
            "offset": 0,
            "limit": 10,
        },
    )
    assert forms.is_error is False
    assert forms.structured_content["forms"] == [{"name": FORM}]
    assert forms.structured_content["total"] == 1
    provenance = forms.structured_content["provenance"]
    assert provenance["environment"] == "dev"
    assert provenance["cached"] is False
    assert set(provenance["policy_versions"]) == {"dev"}
    cached_forms = await session.call_tool(
        "list_forms", {"environment": "dev", "limit": 10}
    )
    assert cached_forms.is_error is False
    cached_provenance = cached_forms.structured_content["provenance"]
    assert cached_provenance["cached"] is True
    assert cached_provenance["data_read_at"] == provenance["data_read_at"]
    assert (
        cached_provenance["policy_versions"] == provenance["policy_versions"]
    )

    fields = await session.call_tool(
        "list_form_fields",
        {
            "environment": "dev",
            "form": FORM,
            "offset": 0,
            "limit": 10,
        },
    )
    assert fields.is_error is False
    assert [
        field["name"] for field in fields.structured_content["fields"]
    ] == list(FIELDS)

    views = await session.call_tool(
        "list_form_views", {"environment": "dev", "form": FORM, "limit": 10}
    )
    assert views.is_error is False
    assert {view["id"] for view in views.structured_content["views"]} == {
        100,
        101,
    }
    view = await session.call_tool(
        "get_form_view_definition",
        {
            "environment": "dev",
            "form": FORM,
            "view_id": 101,
            "field_ids": [2, 3],
            "limit": 2,
        },
    )
    assert view.is_error is False
    view_provenance = view.structured_content["provenance"]
    assert view_provenance["source"]["view_id"] == 101
    assert view_provenance["source"]["form"] == FORM
    assert view_provenance["cached"] is False
    assert view_provenance["cache_reads"][0]["cached"] is True
    assert (
        view_provenance["cache_reads"][0]["read_at"]
        == (fields.structured_content["provenance"]["data_read_at"])
    )
    assert (
        view.structured_content["view"]["view_type"]["name"]
        == "AR_VUI_TYPE_PROGRESSIVE"
    )
    view_fields = view.structured_content["view"]["fields"]
    assert view_fields[0]["present_in_view"] is True
    assert view_fields[1]["present_in_view"] is False
    properties = {
        prop["name"]: prop for prop in view_fields[0]["view_properties"]
    }
    assert (
        properties["AR_DPROP_PROGRESSIVE_WIDTH_MOBILE"]["value"]["value"] == 12
    )
    assert properties["AR_DPROP_BBOX"]["value"]["value"] == [
        {"x": 10, "y": 20},
        {"x": 200, "y": 40},
    ]
    assert "PRIVATE-UNSUPPORTED-PROPERTY" not in str(view.structured_content)
    assert properties["AR_DPROP_DATA_ROWS"]["value"] == {
        "status": "present",
        "datatype": "ULONG",
        "value": 1,
    }
    assert properties["AR_DPROP_FIELD_CUSTOMSTYLE"]["value"] == {
        "status": "present",
        "datatype": "CHAR",
        "value": "sample-field sample-company",
    }
    for prop, symbol in (
        ("AR_DPROP_CHARFIELD_DISPLAY_TYPE", "AR_DVAL_CHARFIELD_DROPDOWN"),
        ("AR_DPROP_MANAGE_EXPAND_BOX", "AR_DVAL_EXPAND_BOX_HIDE"),
    ):
        assert properties[prop]["value"] == {
            "status": "present",
            "datatype": "ENUM",
            "value": 1,
        }
        assert properties[prop]["value_symbol"] == symbol
    empty_page = await session.call_tool(
        "get_form_view_definition",
        {
            "environment": "dev",
            "form": FORM,
            "view_id": 101,
            "field_ids": [2],
            "offset": 1,
            "limit": 1,
        },
    )
    assert empty_page.is_error is False
    assert empty_page.structured_content["total"] == 1
    assert empty_page.structured_content["view"]["fields"] == []

    definition = await session.call_tool(
        "get_form_field_definition",
        {
            "environment": "dev",
            "form": FORM,
            "field_id": 2,
        },
    )
    assert definition.is_error is False
    assert definition.structured_content["field"]["name"] == "Name"
    assert (
        definition.structured_content["field"]["limits"]["properties"][
            "max_length"
        ]["value"]
        == 255
    )

    selection = await session.call_tool(
        "get_form_field_selection_values",
        {
            "environment": "dev",
            "form": FORM,
            "field_id": 4,
        },
    )
    assert selection.is_error is False
    assert selection.structured_content["field"] == {
        "id": 4,
        "name": "Enabled",
        "datatype": "ENUM",
        "selection_style": "custom",
        "values": [
            {"number": 0, "label": "Disabled"},
            {"number": 1, "label": "Enabled"},
        ],
    }

    menu = await session.call_tool(
        "get_form_field_menu_metadata",
        {
            "environment": "dev",
            "form": FORM,
            "field_id": 2,
        },
    )
    assert menu.is_error is False
    assert menu.structured_content["field"] == {
        "id": 2,
        "name": "Name",
        "datatype": "CHAR",
        "has_menu": True,
        "menu_name": "Sample:Names",
        "menu_style": "append",
    }

    menu_values = await session.call_tool(
        "resolve_form_field_menu_values",
        {
            "environment": "dev",
            "form": FORM,
            "field_id": 2,
            "limit": 10,
        },
    )
    assert menu_values.is_error is False
    assert menu_values.structured_content["field"] == {
        "id": 2,
        "name": "Name",
        "datatype": "CHAR",
        "has_menu": True,
        "menu_name": "Sample:Names",
        "menu_style": "append",
        "menu_type": "query",
        "values": [
            {
                "label": "Sample system",
                "value": "sample-system",
                "path": [],
            },
            {
                "label": "Backup system",
                "value": "backup-system",
                "path": ["Additional systems"],
            },
        ],
        "limit": 10,
        "truncated": False,
    }

    query = await session.call_tool(
        "query_form",
        {
            "environment": "dev",
            "form": FORM,
            "fields": list(FIELDS),
            "sort": [{"field": "Name", "direction": "asc"}],
            "offset": 0,
            "limit": 10,
            "include_total": True,
        },
    )
    assert query.is_error is False
    assert query.structured_content["total"] == 1
    assert query.structured_content["entries"][0]["values"] == {
        "Request ID": ENTRY_ID,
        "Name": "sample-system",
        "Count": 7,
        "Enabled": 1,
        "Description": "initial description",
    }

    direct = await _get_entry(session, ENTRY_ID)
    assert direct == {
        "Request ID": ENTRY_ID,
        "Name": "sample-system",
        "Count": 7,
        "Enabled": 1,
        "Description": "initial description",
    }

    over_limit = await session.call_tool(
        "query_form",
        {
            "environment": "dev",
            "form": FORM,
            "fields": list(FIELDS),
            "limit": 11,
        },
    )
    _assert_tool_error(over_limit, "FORM_QUERY_LIMIT_EXCEEDED")

    locked = await session.call_tool(
        "query_form",
        {
            "environment": "qa",
            "form": FORM,
            "fields": ["Name"],
            "limit": 1,
        },
    )
    _assert_tool_error(locked, "FORM_READ_DISABLED")


async def _assert_two_phase_writes(session: ClientSession) -> None:
    create = await session.call_tool(
        "plan_create_entry",
        {
            "environment": "dev",
            "form": FORM,
            "values": {
                "Name": "local-e2e-created",
                "Count": 8,
                "Enabled": False,
                "Description": "created through local E2E",
            },
            "reason": "reproducible local E2E create",
        },
    )
    assert create.is_error is False
    assert create.structured_content["status"] == "pending"
    plan_id = create.structured_content["plan_id"]
    plan_digest = create.structured_content["plan_digest"]

    stored = await session.call_tool(
        "get_write_plan",
        {"environment": "dev", "plan_id": plan_id},
    )
    assert stored.is_error is False
    assert stored.structured_content["status"] == "pending"
    assert stored.structured_content["plan_digest"] == plan_digest
    applied = await session.call_tool(
        "apply_create_entry",
        {
            "environment": "dev",
            "plan_id": plan_id,
            "plan_digest": plan_digest,
        },
    )
    assert applied.is_error is False
    assert applied.structured_content["status"] == "applied"
    assert applied.structured_content["entry_id"] == CREATED_ENTRY_ID
    assert applied.structured_content["reused_result"] is False
    assert applied.structured_content["verification"]["status"] == "matched"
    assert applied.structured_content["verification"]["read_at"]

    replay = await session.call_tool(
        "apply_create_entry",
        {
            "environment": "dev",
            "plan_id": plan_id,
            "plan_digest": plan_digest,
        },
    )
    assert replay.is_error is False
    assert replay.structured_content["reused_result"] is True
    assert (
        replay.structured_content["verification"]
        == applied.structured_content["verification"]
    )
    created = await _get_entry(session, CREATED_ENTRY_ID)
    assert created["Name"] == "local-e2e-created"
    assert created["Enabled"] == 0

    update = await _plan_update(
        session,
        values={"Description": "updated through local E2E"},
        reason="reproducible local E2E update",
    )
    updated = await _apply_update(session, update)
    assert updated.is_error is False
    assert updated.structured_content["entry_id"] == ENTRY_ID
    assert updated.structured_content["verification"]["status"] == "matched"
    assert (await _get_entry(session, ENTRY_ID))["Description"] == (
        "updated through local E2E"
    )

    before = await _get_entry(session, ENTRY_ID)
    clear = await _plan_update(
        session,
        values={"Description": None},
        reason="clear optional sample text",
    )
    review = await session.call_tool(
        "get_write_plan", {"environment": "dev", "plan_id": clear["plan_id"]}
    )
    assert review.structured_content == {
        **clear,
        "provenance": review.structured_content["provenance"],
    }
    assert clear["current_values"] == {"Description": before["Description"]}
    assert clear["proposed_values"] == {"Description": None}
    assert clear["precondition"].isdigit()
    cleared = await _apply_update(session, clear)
    assert cleared.is_error is False
    assert cleared.structured_content["verification"]["status"] == "matched"
    assert await _get_entry(session, ENTRY_ID) == {
        **before,
        "Description": None,
    }

    first = await _plan_update(
        session,
        values={"Name": "first-concurrent-update"},
        reason="first reproducible conflict plan",
    )
    stale = await _plan_update(
        session,
        values={"Name": "stale-concurrent-update"},
        reason="second reproducible conflict plan",
    )
    assert (await _apply_update(session, first)).is_error is False
    conflict = await _apply_update(session, stale)
    _assert_tool_error(conflict, "FORM_WRITE_CONFLICT")

    cancellable = await session.call_tool(
        "plan_create_entry",
        {
            "environment": "dev",
            "form": FORM,
            "values": {"Name": "cancelled-local-e2e"},
            "reason": "reproducible local E2E cancellation",
        },
    )
    assert cancellable.is_error is False
    cancelled = await session.call_tool(
        "cancel_write_plan",
        {
            "environment": "dev",
            "plan_id": cancellable.structured_content["plan_id"],
        },
    )
    assert cancelled.is_error is False
    assert cancelled.structured_content["status"] == "cancelled"

    production_write = await session.call_tool(
        "plan_create_entry",
        {
            "environment": "prod",
            "form": FORM,
            "values": {"Name": "must-not-be-created"},
            "reason": "verify production remains read only",
        },
    )
    _assert_tool_error(production_write, "FORM_WRITE_DISABLED")


async def _assert_two_phase_sql(session: ClientSession) -> None:
    sql = "SELECT id AS id, name AS name FROM public.sample_table"
    planned = await session.call_tool(
        "plan_sql_query",
        {"environment": "dev", "sql": sql, "limit": 10},
    )
    assert planned.is_error is False
    assert planned.structured_content["sql"] == sql
    assert planned.structured_content["status"] == "pending"

    stored = await session.call_tool(
        "get_sql_query_plan",
        {
            "environment": "dev",
            "plan_id": planned.structured_content["plan_id"],
        },
    )
    assert stored.is_error is False
    assert (
        stored.structured_content["plan_digest"]
        == (planned.structured_content["plan_digest"])
    )
    executed = await session.call_tool(
        "execute_sql_query",
        {
            "environment": "dev",
            "plan_id": planned.structured_content["plan_id"],
            "plan_digest": planned.structured_content["plan_digest"],
        },
    )
    assert executed.is_error is False
    assert executed.structured_content["columns"] == ["id", "name"]
    assert executed.structured_content["rows"] == [
        {"id": 7, "name": "sample-system"}
    ]

    locked = await session.call_tool(
        "plan_sql_query",
        {"environment": "qa", "sql": sql, "limit": 1},
    )
    _assert_tool_error(locked, "DATABASE_READ_DISABLED")


async def _plan_update(
    session: ClientSession,
    *,
    values: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    result = await session.call_tool(
        "plan_update_entry",
        {
            "environment": "dev",
            "form": FORM,
            "entry_id": ENTRY_ID,
            "values": values,
            "reason": reason,
        },
    )
    assert result.is_error is False
    assert result.structured_content["status"] == "pending"
    return result.structured_content


async def _apply_update(
    session: ClientSession,
    plan: dict[str, Any],
) -> Any:
    return await session.call_tool(
        "apply_update_entry",
        {
            "environment": "dev",
            "plan_id": plan["plan_id"],
            "plan_digest": plan["plan_digest"],
        },
    )


async def _get_entry(
    session: ClientSession,
    entry_id: str,
) -> dict[str, Any]:
    result = await session.call_tool(
        "get_entry",
        {
            "environment": "dev",
            "form": FORM,
            "entry_id": entry_id,
            "fields": list(FIELDS),
        },
    )
    assert result.is_error is False
    assert result.structured_content["entry_id"] == entry_id
    return result.structured_content["entry"]["values"]


def _assert_tool_error(result: Any, code: str) -> None:
    assert result.is_error is True
    text = " ".join(getattr(item, "text", "") for item in result.content)
    assert f"code={code}" in text
    assert FORM not in text
    assert ENTRY_ID not in text


async def _wait_until_port_closed(port: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(0.1)
            if connection.connect_ex(("127.0.0.1", port)) != 0:
                return
        await asyncio.sleep(0.05)
    raise AssertionError("managed Java bridge was not stopped")


def _assert_no_business_data(text: str) -> None:
    forbidden = (
        "HELIX_CREDENTIAL_",
        USERNAME,
        PASSWORD,
        FORM,
        ENTRY_ID,
        CREATED_ENTRY_ID,
        "local-e2e-created",
        "updated through local E2E",
        "first-concurrent-update",
        "stale-concurrent-update",
    )
    assert all(value not in text for value in forbidden)


def _write_config(
    path: Path, bridge_port: int, *, request_timeout: int = 5
) -> None:
    path.write_text(
        f"""schema_version: 2

server:
  transport: stdio
  log_level: INFO
  metadata_cache_ttl_seconds: 60
  health_cache_ttl_seconds: 0
  write_plan_ttl_seconds: 600
  max_pending_write_plans: 20

policies:
  - name: local_e2e_read_write
    allow_all_forms: false
    allow_all_fields: false
    allowed_forms:
      - {FORM}
    allowed_fields_by_form:
      {FORM}:
        - Request ID
        - Name
        - Count
        - Enabled
        - Description
    writable_forms:
      - {FORM}
    creatable_fields_by_form:
      {FORM}:
        - Name
        - Count
        - Enabled
        - Description
    updatable_fields_by_form:
      {FORM}:
        - Name
        - Count
        - Enabled
        - Description
    allow_all_sql_objects: true
    allowed_sql_objects: []
    allow_form_reads: true
    allow_sql: true
    access_mode: read_write
    require_human_approval: true
    require_write_reason: true
    max_rows: 10
    query_timeout_seconds: 5
    rate_limit_per_minute: 100
    write_rate_limit_per_minute: 100

  - name: local_e2e_locked
    allow_all_forms: false
    allow_all_fields: false
    allowed_forms: []
    allowed_fields_by_form: {{}}
    writable_forms: []
    creatable_fields_by_form: {{}}
    updatable_fields_by_form: {{}}
    allow_all_sql_objects: false
    allowed_sql_objects: []
    allow_form_reads: false
    allow_sql: false
    access_mode: read_only
    require_human_approval: true
    require_write_reason: true
    max_rows: 10
    query_timeout_seconds: 5
    rate_limit_per_minute: 100
    write_rate_limit_per_minute: 1

policy_by_environment:
  dev: local_e2e_read_write
  qa: local_e2e_locked
  prod: local_e2e_locked

arapi:
  bridge_base_url: http://127.0.0.1:{bridge_port}
  request_timeout_seconds: {request_timeout}
  pool_size: 2

""",
        encoding="utf-8",
    )
    path.chmod(0o600)


def _write_dotenv(
    path: Path,
    *,
    config_path: Path,
    bridge_jar: Path,
    library_dir: Path,
    audit_path: Path,
    write_plan_db: Path,
    write_plan_key: Path,
) -> None:
    credential = json.dumps(
        {"username": USERNAME, "password": PASSWORD},
        separators=(",", ":"),
    )
    path.write_text(
        f"HELIX_CONFIG_PATH='{config_path}'\n"
        f"HELIX_ARAPI_BRIDGE_JAR_PATH='{bridge_jar}'\n"
        f"HELIX_ARAPI_LIB_DIR='{library_dir}'\n"
        f"HELIX_AUDIT_LOG_PATH='{audit_path}'\n"
        f"HELIX_METRICS_PATH='{audit_path.parent / 'metrics.json'}'\n"
        f"HELIX_OPERATION_LOG_PATH='{audit_path.parent / 'operations.jsonl'}'\n"
        "HELIX_OPERATION_LOG_MAX_BYTES=10485760\n"
        "HELIX_OPERATION_LOG_BACKUP_COUNT=5\n"
        f"HELIX_WRITE_PLAN_DB_PATH='{write_plan_db}'\n"
        f"HELIX_WRITE_PLAN_KEY_PATH='{write_plan_key}'\n"
        f"HELIX_CREDENTIAL_DEV='{credential}'\n"
        f"HELIX_CREDENTIAL_QA='{credential}'\n"
        f"HELIX_CREDENTIAL_PROD='{credential}'\n",
        encoding="utf-8",
    )
    path.chmod(0o600)


def _write_plan_key(tmp_path: Path) -> Path:
    path = tmp_path / "write-plans.key"
    path.write_bytes(b"local-e2e-encryption-key-value!!")
    path.chmod(0o600)
    return path


def _stdio_parameters(
    dotenv_path: Path,
    bridge_port: int,
) -> StdioServerParameters:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("HELIX_")
    }
    environment.update(
        {
            "HELIX_ARAPI_BRIDGE_PORT": str(bridge_port),
            "HELIX_ARAPI_TEST_DATA": "true",
        }
    )
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "helix_mcp.server", "--dotenv", str(dotenv_path)],
        cwd=PROJECT_ROOT,
        env=environment,
    )
