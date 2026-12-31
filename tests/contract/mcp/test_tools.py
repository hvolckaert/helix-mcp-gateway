"""In-memory MCP contract tests for the initial Helix tools."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer

from helix_mcp.bootstrap import ApplicationContext
from helix_mcp.config import (
    ArapiBackendConfig,
    Environment,
    HelixConfig,
    RuntimeSettings,
    SecretProviderKind,
    SecretRef,
    TargetConfig,
    TargetPolicyConfig,
)
from helix_mcp.observability import ToolAuditor
from helix_mcp.secrets import EnvironmentSecretProvider, SecretResolver
from helix_mcp.server import SERVER_INSTRUCTIONS, create_mcp_server
from helix_mcp.services.database import (
    DatabaseColumnCatalogResult,
    DatabaseColumnMetadata,
    DatabaseObjectCatalogResult,
    DatabaseObjectDescription,
    DatabaseObjectKind,
    DatabaseObjectMetadata,
    SqlQueryExecutionResult,
    SqlQueryPlanResult,
    SqlQueryPlanStatus,
)
from helix_mcp.services.forms import (
    FormCatalogQuery,
    FormCatalogResult,
    FormEntry,
    FormEntryQuery,
    FormEntryResult,
    FormFieldMenuMetadata,
    FormFieldMenuQuery,
    FormFieldMenuValuesQuery,
    FormFieldMenuValuesResult,
    FormFieldMetadata,
    FormFieldSelectionMetadata,
    FormFieldSelectionQuery,
    FormFieldsQuery,
    FormFieldsResult,
    FormMenuValue,
    FormMetadata,
    FormQuery,
    FormQueryResult,
    FormSelectionValue,
)
from helix_mcp.services.health import (
    HealthCheckResult,
    HealthComponent,
    HealthComponentResult,
    HealthStatus,
)
from helix_mcp.services.writes import (
    ApplyWriteResult,
    WriteOperation,
    WritePlanResult,
    WritePlanStatus,
)
from helix_mcp.targeting import RuntimeTargetContext, TargetRegistry
from helix_mcp.tools import (
    FormToolAdapter,
    HealthToolAdapter,
    TargetToolAdapter,
    register_mcp_tools,
)


def run(coroutine):
    return asyncio.run(coroutine)


def target_config(*, allow_reads: bool) -> tuple[HelixConfig, TargetConfig]:
    policy = TargetPolicyConfig(
        name="read_policy",
        allowed_forms=("Example:HelpDesk",) if allow_reads else (),
        allowed_fields_by_form=(
            {"Example:HelpDesk": ("Incident Number", "Status")}
            if allow_reads
            else {}
        ),
        allow_form_reads=allow_reads,
    )
    target = TargetConfig(
        environment=Environment.DEV,
        display_name="Helix DEV",
        policy_ref=policy.name,
        arapi=ArapiBackendConfig(
            bridge_base_url="http://127.0.0.1:8090",
            gateway_host="127.0.0.1",
            gateway_port=46_000,
            credentials=SecretRef(
                provider=SecretProviderKind.ENVIRONMENT,
                key="HELIX_CREDENTIAL_DEV",
            ),
        ),
    )
    return HelixConfig(policies=(policy,), targets=(target,)), target


class FakeFormService:
    async def list_views(self, *, environment, query):
        from helix_mcp.services.forms.models import FormViewsResult
        from tests.support.metadata import view_summary

        return FormViewsResult(
            views=(view_summary(),),
            offset=query.offset,
            limit=query.limit,
            total=1,
        )

    async def get_view_definition(self, *, environment, query):
        from helix_mcp.services.forms.models import FormViewDefinitionResult
        from tests.support.metadata import view_definition

        return FormViewDefinitionResult(
            view=view_definition(view_id=query.view_id),
            offset=query.offset,
            limit=query.limit,
            total=1,
        )

    async def get_field_definition(self, *, environment, query):
        from tests.support.metadata import field_definition

        return field_definition(field_id=query.field_id)

    def __init__(self) -> None:
        self.calls: list[tuple[Environment, FormQuery]] = []
        self.field_calls: list[tuple[Environment, FormFieldsQuery]] = []
        self.menu_calls: list[tuple[Environment, FormFieldMenuQuery]] = []
        self.menu_value_calls: list[
            tuple[Environment, FormFieldMenuValuesQuery]
        ] = []
        self.selection_calls: list[
            tuple[Environment, FormFieldSelectionQuery]
        ] = []
        self.catalog_calls: list[tuple[Environment, FormCatalogQuery]] = []
        self.entry_calls: list[tuple[Environment, FormEntryQuery]] = []

    async def list_forms(
        self,
        *,
        environment: Environment,
        query: FormCatalogQuery,
    ) -> FormCatalogResult:
        self.catalog_calls.append((environment, query))
        return FormCatalogResult(
            forms=(FormMetadata(name="Example:HelpDesk"),),
            offset=query.offset,
            limit=query.limit,
            total=1,
        )

    async def list_fields(
        self,
        *,
        environment: Environment,
        query: FormFieldsQuery,
    ) -> FormFieldsResult:
        self.field_calls.append((environment, query))
        return FormFieldsResult(
            fields=(
                FormFieldMetadata(
                    id=1,
                    name="Incident Number",
                    datatype="CHAR",
                ),
            ),
            offset=query.offset,
            limit=query.limit,
            total=1,
        )

    async def get_field_selection_values(
        self,
        *,
        environment: Environment,
        query: FormFieldSelectionQuery,
    ) -> FormFieldSelectionMetadata:
        self.selection_calls.append((environment, query))
        return FormFieldSelectionMetadata(
            id=query.field_id,
            name="Status",
            datatype="ENUM",
            selection_style="custom",
            values=(
                FormSelectionValue(number=0, label="New"),
                FormSelectionValue(number=7, label="Resolved"),
            ),
        )

    async def get_field_menu_metadata(
        self,
        *,
        environment: Environment,
        query: FormFieldMenuQuery,
    ) -> FormFieldMenuMetadata:
        self.menu_calls.append((environment, query))
        return FormFieldMenuMetadata(
            id=query.field_id,
            name="Owner",
            datatype="CHAR",
            has_menu=True,
            menu_name="Sample:Owners",
            menu_style="append",
        )

    async def resolve_field_menu_values(
        self,
        *,
        environment: Environment,
        query: FormFieldMenuValuesQuery,
    ) -> FormFieldMenuValuesResult:
        self.menu_value_calls.append((environment, query))
        return FormFieldMenuValuesResult(
            id=query.field_id,
            name="Owner",
            datatype="CHAR",
            has_menu=True,
            menu_name="Sample:Owners",
            menu_style="append",
            menu_type="query",
            values=(
                FormMenuValue(
                    label="Primary owner",
                    value="owner-one",
                    path=(),
                ),
            ),
            limit=query.limit,
            truncated=False,
        )

    async def search(
        self,
        *,
        environment: Environment,
        query: FormQuery,
    ) -> FormQueryResult:
        self.calls.append((environment, query))
        return FormQueryResult(
            entries=(
                FormEntry(
                    values={
                        "Incident Number": "INC0001",
                        "Status": "Assigned",
                    }
                ),
            ),
            offset=query.offset,
            limit=query.limit,
            total=1 if query.include_total else None,
        )

    async def get_entry(
        self,
        *,
        environment: Environment,
        query: FormEntryQuery,
    ) -> FormEntryResult:
        self.entry_calls.append((environment, query))
        return FormEntryResult(
            entry_id=query.entry_id,
            entry=FormEntry(
                values={
                    "Incident Number": query.entry_id,
                    "Status": "Assigned",
                }
            ),
        )


class FakeHealthService:
    def __init__(self) -> None:
        self.calls: list[tuple[Environment, bool]] = []

    async def check(
        self,
        *,
        environment: Environment,
        force_refresh: bool = False,
    ) -> HealthCheckResult:
        self.calls.append((environment, force_refresh))
        return HealthCheckResult(
            environment=environment,
            status=HealthStatus.HEALTHY,
            cached=False,
            checks=(
                HealthComponentResult(
                    component=HealthComponent.ARAPI_BRIDGE,
                    status=HealthStatus.HEALTHY,
                    latency_ms=12,
                ),
            ),
        )


class FakeWriteTools:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get_cmdb_instance(self, environment, reference, attributes):
        from helix_mcp.services.writes.cmdb import InstanceRead

        return InstanceRead(
            environment=environment,
            reference=reference,
            attributes={k: None for k in attributes},
        )

    async def plan_cmdb_create(
        self, environment, dataset_id, attributes, reason, endpoints=None
    ):
        form = (
            "BMC.CORE:BMC_Dependency"
            if endpoints
            else "BMC.CORE:BMC_ComputerSystem"
        )
        return _write_plan(
            operation=WriteOperation.CREATE,
            form=form,
            values={**attributes, "DatasetId": dataset_id},
            reason=reason,
        )

    async def plan_create_entry(self, **kwargs) -> WritePlanResult:
        self.calls.append("plan_create_entry")
        return _write_plan(
            operation=WriteOperation.CREATE,
            form=kwargs["form"],
            values=kwargs["values"],
            reason=kwargs["reason"],
        )

    async def plan_update_entry(self, **kwargs) -> WritePlanResult:
        self.calls.append("plan_update_entry")
        return _write_plan(
            operation=WriteOperation.UPDATE,
            form=kwargs["form"],
            values=kwargs["values"],
            reason=kwargs["reason"],
            entry_id=kwargs["entry_id"],
        )

    async def apply_create_entry(self, **kwargs) -> ApplyWriteResult:
        self.calls.append("apply_create_entry")
        return _apply_result(WriteOperation.CREATE)

    async def apply_update_entry(self, **kwargs) -> ApplyWriteResult:
        self.calls.append("apply_update_entry")
        return _apply_result(WriteOperation.UPDATE)

    async def get_write_plan(self, **kwargs) -> WritePlanResult:
        self.calls.append("get_write_plan")
        return _write_plan(
            operation=WriteOperation.CREATE,
            form="Example:Writable",
            values={"Field": "value"},
            reason="approved test plan",
        )

    async def cancel_write_plan(self, **kwargs) -> WritePlanResult:
        self.calls.append("cancel_write_plan")
        return _write_plan(
            operation=WriteOperation.CREATE,
            form="Example:Writable",
            values={},
            reason="",
            status=WritePlanStatus.CANCELLED,
        )


class FakeDatabaseTools:
    async def plan_sql_query(self, **kwargs) -> SqlQueryPlanResult:
        return SqlQueryPlanResult(
            plan_id="1" * 32,
            plan_digest="2" * 64,
            environment=Environment.DEV,
            sql=kwargs["sql"],
            limit=kwargs["limit"],
            status=SqlQueryPlanStatus.PENDING,
            server_time=datetime(2026, 8, 2, 21, 30, tzinfo=UTC),
            expires_at=datetime(2026, 8, 2, 21, 40, tzinfo=UTC),
            remaining_seconds=600,
        )

    async def execute_sql_query(self, **kwargs) -> SqlQueryExecutionResult:
        return SqlQueryExecutionResult(
            plan_id=kwargs["plan_id"],
            plan_digest=kwargs["plan_digest"],
            environment=Environment.DEV,
            columns=("status",),
            rows=({"status": "ok"},),
            row_count=1,
            limit=5,
            truncated=False,
        )

    async def get_sql_query_plan(self, **kwargs) -> SqlQueryPlanResult:
        return await self.plan_sql_query(
            sql="SELECT status AS status FROM allowed_table",
            limit=5,
        )

    async def cancel_sql_query_plan(self, **kwargs) -> SqlQueryPlanResult:
        plan = await self.get_sql_query_plan(**kwargs)
        return plan.model_copy(update={"status": SqlQueryPlanStatus.CANCELLED})

    async def list_database_objects(
        self,
        **kwargs,
    ) -> DatabaseObjectCatalogResult:
        return DatabaseObjectCatalogResult(
            environment=Environment.DEV,
            objects=(
                DatabaseObjectMetadata(
                    schema_name="public",
                    name="example_base_element",
                    kind=DatabaseObjectKind.VIEW,
                ),
            ),
            offset=kwargs["offset"],
            limit=kwargs["limit"],
            truncated=False,
        )

    async def list_database_columns(
        self,
        **kwargs,
    ) -> DatabaseColumnCatalogResult:
        return DatabaseColumnCatalogResult(
            environment=Environment.DEV,
            schema_name=kwargs["schema"],
            object_name=kwargs["object_name"],
            columns=(
                DatabaseColumnMetadata(
                    name="instanceid",
                    data_type="character varying(38)",
                    nullable=False,
                    position=1,
                ),
            ),
            offset=kwargs["offset"],
            limit=kwargs["limit"],
            truncated=False,
        )

    async def describe_database_object(
        self,
        **kwargs,
    ) -> DatabaseObjectDescription:
        return DatabaseObjectDescription(
            environment=Environment.DEV,
            object=DatabaseObjectMetadata(
                schema_name=kwargs["schema"],
                name=kwargs["object_name"],
                kind=DatabaseObjectKind.VIEW,
            ),
            columns=(
                DatabaseColumnMetadata(
                    name="instanceid",
                    data_type="character varying(38)",
                    nullable=False,
                    position=1,
                ),
            ),
            truncated=False,
        )


def _write_plan(
    *,
    operation: WriteOperation,
    form: str,
    values: dict,
    reason: str,
    entry_id: str | None = None,
    status: WritePlanStatus = WritePlanStatus.PENDING,
) -> WritePlanResult:
    return WritePlanResult(
        plan_id="a" * 32,
        plan_digest="b" * 64,
        operation=operation,
        environment=Environment.DEV,
        form=form,
        entry_id=entry_id,
        proposed_values=values,
        reason=reason,
        expires_at=datetime(2030, 1, 1, tzinfo=UTC),
        status=status,
    )


def _apply_result(operation: WriteOperation) -> ApplyWriteResult:
    return ApplyWriteResult(
        plan_id="a" * 32,
        operation=operation,
        environment=Environment.DEV,
        form="Example:Writable",
        entry_id="000000000000001",
    )


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_tools_publish_structured_schemas_annotations_and_safe_outputs(
    mode,
) -> None:
    config, _ = target_config(allow_reads=True)
    fake_forms = FakeFormService()
    fake_health = FakeHealthService()
    fake_writes = FakeWriteTools()
    fake_database = FakeDatabaseTools()
    server = MCPServer("contract-test")
    register_mcp_tools(
        server,
        targets=TargetToolAdapter(TargetRegistry(config)),
        forms=FormToolAdapter(fake_forms, fake_forms),
        database=fake_database,
        health=HealthToolAdapter(fake_health),
        writes=fake_writes,
        audit=ToolAuditor(),
        registry=TargetRegistry(config),
    )

    async def scenario() -> None:
        async with Client(server, mode=mode) as client:
            listed = await client.list_tools()
            by_name = {tool.name: tool for tool in listed.tools}
            assert set(by_name) == {
                "health_check",
                "apply_create_entry",
                "apply_update_entry",
                "cancel_write_plan",
                "get_write_plan",
                "get_entry",
                "get_form_field_definition",
                "list_form_views",
                "get_form_view_definition",
                "get_form_field_menu_metadata",
                "get_form_field_selection_values",
                "resolve_form_field_menu_values",
                "list_form_fields",
                "list_forms",
                "list_database_columns",
                "list_database_objects",
                "list_targets",
                "cmdb_get_instance",
                "cmdb_plan_create_ci",
                "cmdb_plan_create_relationship",
                "plan_create_entry",
                "plan_update_entry",
                "query_form",
                "plan_sql_query",
                "execute_sql_query",
                "get_sql_query_plan",
                "cancel_sql_query_plan",
                "describe_database_object",
            }

            public_contract = "\n".join(
                (
                    SERVER_INSTRUCTIONS,
                    *(
                        f"{tool.title or ''}\n{tool.description or ''}"
                        for tool in listed.tools
                    ),
                )
            ).casefold()
            for obsolete_term in (
                "postgresql",
                "psycopg",
                "_".join(("helix", "db", "")),
                "direct database connection",
            ):
                assert obsolete_term not in public_contract
            for tool_name in (
                "plan_sql_query",
                "list_database_objects",
                "list_database_columns",
                "describe_database_object",
            ):
                assert (
                    "arapi"
                    in (by_name[tool_name].description or "").casefold()
                )

            catalog = by_name["list_targets"]
            assert catalog.annotations.read_only_hint is True
            assert catalog.annotations.destructive_hint is False
            assert catalog.annotations.open_world_hint is False
            assert catalog.output_schema is not None

            query_tool = by_name["query_form"]
            assert query_tool.annotations.read_only_hint is True
            assert query_tool.annotations.destructive_hint is False
            assert query_tool.annotations.open_world_hint is True
            assert set(query_tool.input_schema["required"]) == {
                "environment",
                "form",
                "fields",
            }

            update_plan_tool = by_name["plan_update_entry"]
            assert update_plan_tool.annotations.read_only_hint is False
            assert update_plan_tool.annotations.destructive_hint is False
            assert update_plan_tool.annotations.open_world_hint is True

            sql_plan_tool = by_name["plan_sql_query"]
            assert sql_plan_tool.annotations.read_only_hint is False
            assert sql_plan_tool.annotations.destructive_hint is False
            assert sql_plan_tool.annotations.open_world_hint is False
            assert set(sql_plan_tool.input_schema["required"]) == {
                "environment",
                "sql",
            }

            sql_execute_tool = by_name["execute_sql_query"]
            assert sql_execute_tool.annotations.read_only_hint is True
            assert sql_execute_tool.annotations.destructive_hint is False
            assert sql_execute_tool.annotations.open_world_hint is True
            assert set(sql_execute_tool.input_schema["required"]) == {
                "environment",
                "plan_id",
                "plan_digest",
            }

            objects_tool = by_name["list_database_objects"]
            assert objects_tool.annotations.read_only_hint is True
            assert objects_tool.annotations.destructive_hint is False
            assert set(objects_tool.input_schema["required"]) == {
                "environment",
            }

            columns_tool = by_name["list_database_columns"]
            assert columns_tool.annotations.read_only_hint is True
            assert set(columns_tool.input_schema["required"]) == {
                "environment",
                "schema",
                "object_name",
            }

            describe_tool = by_name["describe_database_object"]
            assert describe_tool.annotations.read_only_hint is True
            assert set(describe_tool.input_schema["required"]) == {
                "environment",
                "schema",
                "object_name",
            }

            entry_tool = by_name["get_entry"]
            assert entry_tool.annotations.read_only_hint is True
            assert entry_tool.annotations.destructive_hint is False
            assert entry_tool.annotations.open_world_hint is True
            assert set(entry_tool.input_schema["required"]) == {
                "environment",
                "form",
                "entry_id",
                "fields",
            }

            field_tool = by_name["list_form_fields"]
            assert field_tool.annotations.read_only_hint is True
            assert field_tool.annotations.destructive_hint is False
            assert field_tool.annotations.open_world_hint is True
            assert set(field_tool.input_schema["required"]) == {
                "environment",
                "form",
            }

            selection_tool = by_name["get_form_field_selection_values"]
            assert selection_tool.annotations.read_only_hint is True
            assert selection_tool.annotations.destructive_hint is False
            assert selection_tool.annotations.open_world_hint is True
            assert set(selection_tool.input_schema["required"]) == {
                "environment",
                "form",
                "field_id",
            }

            menu_tool = by_name["get_form_field_menu_metadata"]
            assert menu_tool.annotations.read_only_hint is True
            assert menu_tool.annotations.destructive_hint is False
            assert menu_tool.annotations.open_world_hint is True
            assert set(menu_tool.input_schema["required"]) == {
                "environment",
                "form",
                "field_id",
            }

            menu_values_tool = by_name["resolve_form_field_menu_values"]
            assert menu_values_tool.annotations.read_only_hint is True
            assert menu_values_tool.annotations.destructive_hint is False
            assert menu_values_tool.annotations.open_world_hint is True
            assert set(menu_values_tool.input_schema["required"]) == {
                "environment",
                "form",
                "field_id",
            }

            forms_tool = by_name["list_forms"]
            assert forms_tool.annotations.read_only_hint is True
            assert forms_tool.annotations.destructive_hint is False
            assert forms_tool.annotations.open_world_hint is True
            assert set(forms_tool.input_schema["required"]) == {
                "environment",
            }

            health_tool = by_name["health_check"]
            assert health_tool.annotations.read_only_hint is True
            assert health_tool.annotations.destructive_hint is False
            assert health_tool.annotations.open_world_hint is True
            assert set(health_tool.input_schema["required"]) == {
                "environment",
            }

            plan_tool = by_name["plan_create_entry"]
            for tool, nullable in (
                (update_plan_tool, True),
                (plan_tool, False),
            ):
                scalar = tool.input_schema["properties"]["values"][
                    "additionalProperties"
                ]
                assert ({"type": "null"} in scalar["anyOf"]) is nullable
            assert plan_tool.annotations.read_only_hint is False
            assert plan_tool.annotations.destructive_hint is False
            assert set(plan_tool.input_schema["required"]) == {
                "environment",
                "form",
                "values",
                "reason",
            }
            apply_tool = by_name["apply_create_entry"]
            assert apply_tool.annotations.read_only_hint is False
            assert apply_tool.annotations.destructive_hint is True
            assert apply_tool.annotations.idempotent_hint is True

            targets = await client.call_tool(
                "list_targets",
                {"include_disabled": False},
            )
            assert targets.is_error is False
            serialized = json.dumps(targets.structured_content)
            assert "helix.example.invalid" not in serialized
            assert "HELIX_CREDENTIAL" not in serialized
            assert (
                targets.structured_content["targets"][0]["environment"]
                == "dev"
            )
            assert "instance" not in targets.structured_content["targets"][0]

            health = await client.call_tool(
                "health_check",
                {
                    "environment": "dev",
                    "force_refresh": True,
                },
            )
            assert health.is_error is False
            assert health.structured_content == {
                "provenance": health.structured_content["provenance"],
                "environment": "dev",
                "status": "healthy",
                "cached": False,
                "checks": [
                    {
                        "component": "arapi_bridge",
                        "status": "healthy",
                        "latency_ms": 12,
                        "error_code": None,
                    }
                ],
            }

            plan = await client.call_tool(
                "plan_create_entry",
                {
                    "environment": "dev",
                    "form": "Example:Writable",
                    "values": {"Field": "review-value"},
                    "reason": "contract test write",
                },
            )
            assert plan.is_error is False
            assert plan.structured_content["status"] == "pending"
            assert plan.structured_content["proposed_values"] == {
                "Field": "review-value"
            }

            forms = await client.call_tool(
                "list_forms",
                {
                    "environment": "dev",
                    "name_contains": "help",
                    "limit": 10,
                },
            )
            assert forms.is_error is False
            assert forms.structured_content["forms"] == [
                {"name": "Example:HelpDesk"}
            ]
            assert forms.structured_content["total"] == 1

            fields = await client.call_tool(
                "list_form_fields",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "name_contains": "incident",
                    "limit": 10,
                },
            )
            assert fields.is_error is False
            assert fields.structured_content["fields"] == [
                {
                    "id": 1,
                    "name": "Incident Number",
                    "datatype": "CHAR",
                }
            ]
            assert fields.structured_content["total"] == 1

            for name in ("list_form_views", "get_form_view_definition"):
                assert by_name[name].annotations.read_only_hint is True
                assert by_name[name].annotations.destructive_hint is False
            views = await client.call_tool(
                "list_form_views",
                {"environment": "dev", "form": "Example:HelpDesk"},
            )
            assert views.is_error is False
            assert views.structured_content["views"][0]["id"] == 100
            view = await client.call_tool(
                "get_form_view_definition",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "view_id": 100,
                    "field_ids": [1],
                },
            )
            assert view.is_error is False
            assert (
                view.structured_content["view"]["fields"][0][
                    "view_properties"
                ][0]["value_symbol"]
                == "AR_DVAL_ENABLE_READ_ONLY"
            )
            invalid_view = await client.call_tool(
                "get_form_view_definition",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "view_id": 100,
                    "field_ids": [1, 1],
                },
            )
            assert invalid_view.is_error is True

            definition_tool = by_name["get_form_field_definition"]
            assert definition_tool.annotations.read_only_hint is True
            assert set(definition_tool.input_schema["required"]) == {
                "environment",
                "form",
                "field_id",
            }
            definition = await client.call_tool(
                "get_form_field_definition",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "field_id": 1,
                },
            )
            assert definition.is_error is False
            assert (
                definition.structured_content["field"]["limits"]["properties"][
                    "max_length"
                ]["value"]
                == 255
            )
            assert (
                definition.structured_content["field"]["default_value"][
                    "value"
                ]
                == " DEFAULT-SENTINEL "
            )

            selection = await client.call_tool(
                "get_form_field_selection_values",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "field_id": 7,
                },
            )
            assert selection.is_error is False
            assert selection.structured_content == {
                "provenance": selection.structured_content["provenance"],
                "environment": "dev",
                "form": "Example:HelpDesk",
                "field": {
                    "id": 7,
                    "name": "Status",
                    "datatype": "ENUM",
                    "selection_style": "custom",
                    "values": [
                        {"number": 0, "label": "New"},
                        {"number": 7, "label": "Resolved"},
                    ],
                },
            }

            menu = await client.call_tool(
                "get_form_field_menu_metadata",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "field_id": 2,
                },
            )
            assert menu.is_error is False
            assert menu.structured_content == {
                "provenance": menu.structured_content["provenance"],
                "environment": "dev",
                "form": "Example:HelpDesk",
                "field": {
                    "id": 2,
                    "name": "Owner",
                    "datatype": "CHAR",
                    "has_menu": True,
                    "menu_name": "Sample:Owners",
                    "menu_style": "append",
                },
            }

            menu_values = await client.call_tool(
                "resolve_form_field_menu_values",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "field_id": 2,
                    "limit": 10,
                },
            )
            assert menu_values.is_error is False
            assert menu_values.structured_content == {
                "provenance": menu_values.structured_content["provenance"],
                "environment": "dev",
                "form": "Example:HelpDesk",
                "field": {
                    "id": 2,
                    "name": "Owner",
                    "datatype": "CHAR",
                    "has_menu": True,
                    "menu_name": "Sample:Owners",
                    "menu_style": "append",
                    "menu_type": "query",
                    "values": [
                        {
                            "label": "Primary owner",
                            "value": "owner-one",
                            "path": [],
                        }
                    ],
                    "limit": 10,
                    "truncated": False,
                },
            }

            result = await client.call_tool(
                "query_form",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "fields": ["Incident Number", "Status"],
                    "qualification": "'Status'=\"Assigned\"",
                    "sort": [
                        {
                            "field": "Incident Number",
                            "direction": "desc",
                        }
                    ],
                    "limit": 2,
                    "include_total": True,
                },
            )
            assert result.is_error is False
            assert result.structured_content["entries"][0]["values"] == {
                "Incident Number": "INC0001",
                "Status": "Assigned",
            }
            assert result.structured_content["total"] == 1

            sql_plan = await client.call_tool(
                "plan_sql_query",
                {
                    "environment": "dev",
                    "sql": "SELECT status AS status FROM allowed_table",
                    "limit": 5,
                },
            )
            assert sql_plan.is_error is False
            assert sql_plan.structured_content["sql"] == (
                "SELECT status AS status FROM allowed_table"
            )
            assert sql_plan.structured_content["status"] == "pending"

            sql_result = await client.call_tool(
                "execute_sql_query",
                {
                    "environment": "dev",
                    "plan_id": "1" * 32,
                    "plan_digest": "2" * 64,
                },
            )
            assert sql_result.is_error is False
            assert sql_result.structured_content == {
                "provenance": sql_result.structured_content["provenance"],
                "plan_id": "1" * 32,
                "plan_digest": "2" * 64,
                "environment": "dev",
                "columns": ["status"],
                "rows": [{"status": "ok"}],
                "row_count": 1,
                "limit": 5,
                "truncated": False,
            }

            objects = await client.call_tool(
                "list_database_objects",
                {
                    "environment": "dev",
                    "schema": "public",
                    "name_contains": "base_element",
                    "kind": "view",
                    "limit": 5,
                },
            )
            assert objects.is_error is False
            assert objects.structured_content["objects"] == [
                {
                    "schema_name": "public",
                    "name": "example_base_element",
                    "kind": "view",
                }
            ]

            columns = await client.call_tool(
                "list_database_columns",
                {
                    "environment": "dev",
                    "schema": "public",
                    "object_name": "example_base_element",
                    "limit": 5,
                },
            )
            assert columns.is_error is False
            assert columns.structured_content["columns"][0]["name"] == (
                "instanceid"
            )

            description = await client.call_tool(
                "describe_database_object",
                {
                    "environment": "dev",
                    "schema": "public",
                    "object_name": "example_base_element",
                },
            )
            assert description.is_error is False
            assert description.structured_content["object"]["kind"] == "view"

            entry = await client.call_tool(
                "get_entry",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "entry_id": "INC0001",
                    "fields": ["Incident Number", "Status"],
                },
            )
            assert entry.is_error is False
            assert entry.structured_content == {
                "provenance": entry.structured_content["provenance"],
                "environment": "dev",
                "form": "Example:HelpDesk",
                "entry_id": "INC0001",
                "entry": {
                    "values": {
                        "Incident Number": "INC0001",
                        "Status": "Assigned",
                    }
                },
            }

            sql_lookup = await client.call_tool(
                "get_sql_query_plan",
                {"environment": "dev", "plan_id": "1" * 32},
            )
            write_lookup = await client.call_tool(
                "get_write_plan",
                {"environment": "dev", "plan_id": "a" * 32},
            )
            ref = {
                "dataset_id": "BMC.SAMPLE",
                "class_name": "BMC_ComputerSystem",
                "namespace": "BMC.CORE",
                "instance_id": "EXAMPLE",
            }
            instance = await client.call_tool(
                "cmdb_get_instance",
                {
                    "environment": "dev",
                    "reference": ref,
                    "attributes": ["Name"],
                },
            )
            assert (
                instance.structured_content["provenance"]["source"]["backend"]
                == "cmdb_sdk"
            )
            assert instance.structured_content["reference"] == ref
            for tool, cls, extra in (
                ("cmdb_plan_create_ci", "BMC_ComputerSystem", {}),
                (
                    "cmdb_plan_create_relationship",
                    "BMC_Dependency",
                    {
                        "source": ref,
                        "destination": {**ref, "instance_id": "EXAMPLE2"},
                    },
                ),
            ):
                response = await client.call_tool(
                    tool,
                    {
                        "environment": "dev",
                        "dataset_id": "BMC.SAMPLE",
                        "namespace": "BMC.CORE",
                        "class_name": cls,
                        "attributes": {"Name": "example"},
                        "reason": "synthetic tool test",
                        **extra,
                    },
                )
                assert (
                    not response.is_error
                    and response.structured_content["form"]
                    == "BMC.CORE:" + cls
                )
            reads = {
                "cmdb_get_instance": instance,
                "list_targets": targets,
                "health_check": health,
                "list_forms": forms,
                "list_form_fields": fields,
                "list_form_views": views,
                "get_form_view_definition": view,
                "get_form_field_definition": definition,
                "get_form_field_selection_values": selection,
                "get_form_field_menu_metadata": menu,
                "resolve_form_field_menu_values": menu_values,
                "query_form": result,
                "get_entry": entry,
                "execute_sql_query": sql_result,
                "list_database_objects": objects,
                "list_database_columns": columns,
                "describe_database_object": description,
                "get_sql_query_plan": sql_lookup,
                "get_write_plan": write_lookup,
            }
            assert set(reads) == {
                name
                for name, tool in by_name.items()
                if tool.annotations.read_only_hint
            }
            for name, response in reads.items():
                assert response.is_error is False
                assert "provenance" in by_name[name].output_schema["required"]
                provenance = response.structured_content["provenance"]
                assert provenance["schema_version"] == 1
                assert provenance["source"]["operation"] == name
                assert provenance["environment"] == (
                    None if name == "list_targets" else "dev"
                )
                assert set(provenance["policy_versions"]) == {"dev"}
                assert provenance["policy_versions"]["dev"].startswith(
                    "sha256:"
                )
                assert len(provenance["policy_versions"]["dev"]) == 71
                assert provenance["read_at"].endswith("Z")
                assert datetime.fromisoformat(provenance["data_read_at"]) <= (
                    datetime.fromisoformat(provenance["read_at"])
                )
                assert provenance["cache_reads"] == []
                serialized = json.dumps(provenance)
                for private in (
                    "HELIX_CREDENTIAL",
                    "127.0.0.1",
                    "DEFAULT-SENTINEL",
                    "owner-one",
                    "Assigned",
                    "SELECT",
                    "read_policy",
                ):
                    assert private not in serialized
            assert (
                entry.structured_content["provenance"]["source"]["entry_id"]
                == "INC0001"
            )
            assert (
                view.structured_content["provenance"]["source"]["view_id"]
                == 100
            )
            assert (
                definition.structured_content["provenance"]["source"][
                    "field_id"
                ]
                == 1
            )
            assert (
                columns.structured_content["provenance"]["source"][
                    "object_name"
                ]
                == "example_base_element"
            )
            assert (
                sql_result.structured_content["provenance"]["source"][
                    "plan_digest"
                ]
                == "2" * 64
            )
            assert (
                write_lookup.structured_content["provenance"]["source"][
                    "backend"
                ]
                == "gateway"
            )
            assert "provenance" not in plan.structured_content
            assert "provenance" not in sql_plan.structured_content

    run(scenario())
    assert len(fake_forms.calls) == 1
    assert fake_forms.calls[0][1].sort[0].direction.value == "desc"
    assert len(fake_forms.field_calls) == 1
    assert fake_forms.field_calls[0][1].name_contains == "incident"
    assert len(fake_forms.menu_value_calls) == 1
    assert fake_forms.menu_value_calls[0][1].limit == 10
    assert len(fake_forms.catalog_calls) == 1
    assert fake_forms.catalog_calls[0][1].name_contains == "help"
    assert len(fake_forms.entry_calls) == 1
    assert fake_forms.entry_calls[0][1].entry_id == "INC0001"
    assert fake_health.calls == [(Environment.DEV, True)]
    assert fake_writes.calls == ["plan_create_entry", "get_write_plan"]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_invalid_tool_query_is_sanitized_before_service_call(mode) -> None:
    config, _ = target_config(allow_reads=True)
    fake_forms = FakeFormService()
    fake_health = FakeHealthService()
    fake_writes = FakeWriteTools()
    fake_database = FakeDatabaseTools()
    server = MCPServer("contract-test")
    register_mcp_tools(
        server,
        targets=TargetToolAdapter(TargetRegistry(config)),
        forms=FormToolAdapter(fake_forms, fake_forms),
        database=fake_database,
        health=HealthToolAdapter(fake_health),
        writes=fake_writes,
        audit=ToolAuditor(),
        registry=TargetRegistry(config),
    )

    async def scenario() -> None:
        async with Client(
            server,
            mode=mode,
            raise_exceptions=False,
        ) as client:
            result = await client.call_tool(
                "query_form",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "fields": ["Status", "status"],
                    "qualification": "'Secret'=\"private-value\"",
                },
            )
            assert result.is_error is True
            assert "code=TOOL_INPUT_INVALID" in result.content[0].text
            assert "operation_id=" in result.content[0].text
            assert "private-value" not in result.content[0].text

    run(scenario())
    assert fake_forms.calls == []


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_application_server_lifespan_closes_clients_and_keeps_policy_locked(
    mode,
) -> None:
    config, target = target_config(allow_reads=False)
    runtime = RuntimeTargetContext(
        settings=RuntimeSettings(
            config_path=Path("/runtime/helix.yaml"),
        ),
        config=config,
        registry=TargetRegistry(config),
        secrets=SecretResolver(
            [
                EnvironmentSecretProvider(
                    {
                        target.arapi.credentials.key: (
                            '{"username":"unused","password":"unused"}'
                        )
                    }
                )
            ]
        ),
    )
    application = ApplicationContext(runtime)

    class FakeBridgeProcess:
        def __init__(self) -> None:
            self.started = False
            self.closed = False

        async def start(self) -> None:
            self.started = True

        async def aclose(self) -> None:
            self.closed = True

    bridge = FakeBridgeProcess()
    application.arapi_bridge = bridge
    server = create_mcp_server(application)

    async def scenario() -> None:
        async with Client(
            server,
            mode=mode,
            raise_exceptions=False,
        ) as client:
            result = await client.call_tool(
                "query_form",
                {
                    "environment": "dev",
                    "form": "Example:HelpDesk",
                    "fields": ["Status"],
                },
            )
            assert result.is_error is True
            assert "code=FORM_READ_DISABLED" in result.content[0].text
            assert "operation_id=" in result.content[0].text
            assert len(application.arapi_clients) == 0

    run(scenario())
    assert application.closed is True
    assert bridge.started is True
    assert bridge.closed is True
