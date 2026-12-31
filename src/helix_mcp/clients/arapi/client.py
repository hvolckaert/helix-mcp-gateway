"""Async client for the loopback-only ARAPI bridge."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any, TypeGuard

import httpx
from pydantic import ValidationError

from helix_mcp.clients.arapi.definitions import (
    FieldDefinition,
    ViewCatalog,
    ViewDefinition,
    ViewSummary,
)
from helix_mcp.clients.arapi.errors import (
    ArapiAdminRequiredError,
    ArapiBridgeClosedError,
    ArapiBridgeConflictError,
    ArapiBridgeProtocolError,
    ArapiBridgeTransportError,
    ArapiFieldAmbiguousError,
    ArapiFieldNotQueryableError,
    ArapiFormNotFoundError,
)
from helix_mcp.clients.arapi.models import (
    ArapiEntry,
    ArapiEntryResult,
    ArapiField,
    ArapiFieldMenu,
    ArapiFieldMenuValues,
    ArapiFieldSelection,
    ArapiMenuValue,
    ArapiPreparedUpdate,
    ArapiQueryPage,
    ArapiScalar,
    ArapiSelectionValue,
    ArapiSqlResult,
    ArapiWriteVerification,
)
from helix_mcp.config import ArapiBackendConfig, TargetKey
from helix_mcp.observability.context import record_create_identity
from helix_mcp.secrets import SecretResolver

_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_FORMS = 100_000
_MAX_FIELDS = 100_000
_MAX_SELECTION_VALUES = 4_096
_MAX_MENU_VALUES = 500
_MAX_MENU_DEPTH = 32
_MAX_MENU_VALUE_LENGTH = 8_192
_MAX_SQL_COLUMNS = 128
_MAX_SQL_ROWS = 100_000
_ARERR_FIELD_NOT_QUERYABLE = 286
_ARERR_FORM_NOT_FOUND = 303


class ArapiBridgeClient:
    """Send bounded read operations to one local bridge."""

    __slots__ = (
        "_bridge_token",
        "_client",
        "_closed",
        "_config",
        "_ensure_bridge",
        "_secrets",
        "_target",
    )

    def __init__(
        self,
        *,
        target: TargetKey,
        config: ArapiBackendConfig,
        secrets: SecretResolver,
        http_client: httpx.AsyncClient | None = None,
        bridge_token: str | None = None,
        ensure_bridge: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._target = target
        self._config = config
        self._secrets = secrets
        self._closed = False
        self._bridge_token = bridge_token
        self._ensure_bridge = ensure_bridge
        self._client = http_client or httpx.AsyncClient(
            base_url=str(config.bridge_base_url),
            timeout=httpx.Timeout(config.request_timeout_seconds),
            limits=httpx.Limits(
                max_connections=config.pool_size,
                max_keepalive_connections=config.pool_size,
            ),
            trust_env=False,
        )

    async def list_forms(self) -> tuple[str, ...]:
        """Return all forms visible to the configured ARAPI account."""

        payload, status_code = await self._post("/v1/forms", {})
        return _parse_forms(self._target, payload, status_code)

    async def probe_authentication(self) -> None:
        """Verify that the configured AR System credentials can log in."""

        payload, status_code = await self._post(
            "/v1/authentication/probe",
            {},
        )
        if payload != {"status": "authenticated"}:
            raise ArapiBridgeProtocolError(
                self._target,
                "local ARAPI bridge returned invalid authentication data",
                status_code=status_code,
            )

    async def list_fields(self, form: str) -> tuple[ArapiField, ...]:
        """Return all field definitions visible on one form."""

        payload, status_code = await self._post(
            "/v1/fields",
            {"form": form},
        )
        return _parse_fields(self._target, payload, status_code)

    async def list_views(self, form: str) -> tuple[ViewSummary, ...]:
        """Return bounded view identities visible to the AR API account."""
        payload, status_code = await self._post("/v1/views", {"form": form})
        try:
            return ViewCatalog.model_validate_json(json.dumps(payload)).views
        except (ValidationError, TypeError, ValueError):
            raise _protocol_error(self._target, status_code) from None

    async def get_view_definition(
        self, *, form: str, view_id: int, field_ids: tuple[int, ...]
    ) -> ViewDefinition:
        """Request display metadata only for previously authorized field IDs."""
        payload, status_code = await self._post(
            "/v1/views/definition",
            {
                "form": form,
                "view_id": str(view_id),
                "field_ids": ",".join(str(field_id) for field_id in field_ids),
            },
        )
        try:
            result = ViewDefinition.model_validate_json(json.dumps(payload))
            if result.id != view_id or {f.id for f in result.fields} != set(
                field_ids
            ):
                raise ValueError("view definition identity mismatch")
            return result
        except (ValidationError, TypeError, ValueError):
            raise _protocol_error(self._target, status_code) from None

    async def get_field_definition(
        self, *, form: str, field_id: int
    ) -> FieldDefinition:
        """Read a bounded definition for one exact field ID."""
        payload, status_code = await self._post(
            "/v1/fields/definition", {"form": form, "field_id": str(field_id)}
        )
        try:
            return FieldDefinition.model_validate_json(json.dumps(payload))
        except (ValidationError, TypeError, ValueError):
            raise _protocol_error(self._target, status_code) from None

    async def get_field_selection_values(
        self,
        *,
        form: str,
        field_id: int,
    ) -> ArapiFieldSelection:
        """Return bounded selection values for one exact field ID."""

        payload, status_code = await self._post(
            "/v1/fields/selection-values",
            {"form": form, "field_id": str(field_id)},
        )
        return _parse_field_selection(self._target, payload, status_code)

    async def get_field_menu_metadata(
        self,
        *,
        form: str,
        field_id: int,
    ) -> ArapiFieldMenu:
        """Return bounded character-menu metadata for one exact field ID."""

        payload, status_code = await self._post(
            "/v1/fields/menu-metadata",
            {"form": form, "field_id": str(field_id)},
        )
        return _parse_field_menu(self._target, payload, status_code)

    async def resolve_field_menu_values(
        self,
        *,
        form: str,
        field_id: int,
        limit: int,
    ) -> ArapiFieldMenuValues:
        """Resolve bounded character-menu values for one exact field ID."""

        payload, status_code = await self._post(
            "/v1/fields/menu-values",
            {
                "form": form,
                "field_id": str(field_id),
                "limit": str(limit),
            },
        )
        return _parse_field_menu_values(
            self._target,
            payload,
            status_code,
            expected_limit=limit,
        )

    async def query_entries(
        self,
        *,
        form: str,
        fields: tuple[str, ...],
        qualification: str | None,
        sort: tuple[tuple[str, str], ...],
        offset: int,
        limit: int,
        include_total: bool,
    ) -> ArapiQueryPage:
        """Execute one bounded AR qualification through the bridge."""

        data = {
            "form": form,
            "fields": ",".join(fields),
            "offset": str(offset),
            "limit": str(limit),
            "include_total": str(include_total).lower(),
        }
        if qualification is not None:
            data["qualification"] = qualification
        if sort:
            data["sort"] = ",".join(
                f"{field}.{direction}" for field, direction in sort
            )
        payload, status_code = await self._post(
            "/v1/entries/query",
            data,
        )
        return _parse_query_page(
            self._target,
            payload,
            status_code,
            fields=fields,
            offset=offset,
            limit=limit,
            include_total=include_total,
        )

    async def get_entry(
        self,
        *,
        form: str,
        entry_id: str,
        fields: tuple[str, ...],
    ) -> ArapiEntryResult:
        """Return one entry by its AR System entry ID."""

        payload, status_code = await self._post(
            "/v1/entries/get",
            {
                "form": form,
                "entry_id": entry_id,
                "fields": ",".join(fields),
            },
        )
        return _parse_entry_result(
            self._target,
            payload,
            status_code,
            entry_id=entry_id,
            fields=fields,
        )

    async def prepare_update(
        self,
        *,
        form: str,
        entry_id: str,
        fields: tuple[str, ...],
        clear: bool = False,
    ) -> ArapiPreparedUpdate:
        """Read current values with a server-side concurrency token."""

        payload, status_code = await self._post(
            "/v1/entries/prepare-update",
            {
                **({"clear": "1"} if clear else {}),
                "form": form,
                "entry_id": entry_id,
                "fields": ",".join(fields),
            },
        )
        if clear and (
            not isinstance(payload, dict) or payload.get("clear") is not True
        ):
            raise _protocol_error(self._target, status_code)
        return _parse_prepared_update(
            self._target,
            payload,
            status_code,
            entry_id=entry_id,
            fields=fields,
        )

    async def get_cmdb_instance(
        self,
        *,
        form: str,
        dataset_id: str,
        instance_id: str,
        fields: tuple[str, ...],
    ) -> dict[str, ArapiScalar | None]:
        payload, status = await self._post(
            "/v1/cmdb/get",
            {
                "form": form,
                "dataset_id": dataset_id,
                "instance_id": instance_id,
                "fields": ",".join(fields),
            },
        )
        if not isinstance(payload, dict) or set(payload) != set(fields):
            raise _protocol_error(self._target, status)
        for value in payload.values():
            if value is not None and not isinstance(
                value, (str, int, float, bool)
            ):
                raise _protocol_error(self._target, status)
            if isinstance(value, float) and not math.isfinite(value):
                raise _protocol_error(self._target, status)
        return dict(payload)

    async def reserve_cmdb_instance_id(self, form: str) -> str:
        payload, code = await self._post("/v1/cmdb/reserve", {"form": form})
        if not isinstance(payload, dict) or set(payload) != {"instance_id"}:
            raise _protocol_error(self._target, code)
        value = payload["instance_id"]
        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,64}", value
        ):
            raise _protocol_error(self._target, code)
        return value

    async def create_cmdb_instance(
        self, *, form: str, values: Mapping[str, ArapiScalar]
    ) -> str:
        """Return the verified CMDB class ID only after a successful commit."""
        data = {"form": form, **_encode_write_values(values)}
        payload, code = await self._post("/v1/cmdb/create", data)
        if not isinstance(payload, dict) or set(payload) != {"class_id"}:
            raise _protocol_error(self._target, code)
        class_id = payload["class_id"]
        if not _is_safe_text(class_id, 255):
            raise _protocol_error(self._target, code)
        return class_id

    async def create_entry(
        self,
        *,
        form: str,
        values: Mapping[str, ArapiScalar],
    ) -> str | None:
        """Create one entry and return its ID when AR System supplies one."""

        data = {"form": form, "diagnose_entry_id": "true"}
        data.update(_encode_write_values(values))
        payload, status_code = await self._post(
            "/v1/entries/create",
            data,
        )
        return _parse_create_result(self._target, payload, status_code)

    async def update_entry(
        self,
        *,
        form: str,
        entry_id: str,
        values: Mapping[str, ArapiScalar | None],
        precondition: str,
        values_fingerprint: str,
    ) -> None:
        """Update one entry only when timestamp and value preconditions match."""

        data = {
            "form": form,
            "entry_id": entry_id,
            "precondition": precondition,
            "values_fingerprint": values_fingerprint,
        }
        data.update(_encode_update_values(values))
        payload, status_code = await self._post(
            "/v1/entries/update-checked",
            data,
        )
        returned_id = _parse_write_result(
            self._target,
            payload,
            status_code,
        )
        if returned_id != entry_id:
            raise _protocol_error(self._target, status_code)

    async def verify_entry(
        self,
        *,
        form: str,
        entry_id: str,
        values: Mapping[str, ArapiScalar | None],
    ) -> ArapiWriteVerification:
        """Read only the written fields and return a value-free comparison."""
        data = {"form": form, "entry_id": entry_id}
        data.update(_encode_update_values(values))
        payload, status = await self._post("/v1/entries/verify", data)
        return _parse_verification(
            self._target,
            payload,
            status,
            entry_id=entry_id,
            fields=tuple(values),
        )

    async def query_sql(
        self,
        *,
        sql: str,
        column_count: int,
        limit: int,
        timeout_seconds: int,
    ) -> ArapiSqlResult:
        """Execute one bounded administrator-only ``ARGetListSQL`` call."""

        if not 1 <= column_count <= _MAX_SQL_COLUMNS:
            raise ValueError("ARAPI SQL column count is invalid")
        if not 1 <= limit <= _MAX_SQL_ROWS:
            raise ValueError("ARAPI SQL row limit is invalid")
        payload, status_code = await self._post(
            "/v1/sql/query",
            {
                "sql": sql,
                "column_count": str(column_count),
                "limit": str(limit),
            },
            timeout_seconds=timeout_seconds,
        )
        return _parse_sql_result(
            self._target,
            payload,
            status_code,
            column_count=column_count,
            limit=limit,
        )

    async def probe_bridge(self) -> None:
        """Validate the local bridge liveness endpoint without credentials."""

        self._ensure_open()
        if self._ensure_bridge is not None:
            await self._ensure_bridge()
            self._ensure_open()
        challenge = secrets.token_urlsafe(24)
        try:
            response = await self._client.get(
                "/health",
                headers=(
                    {"X-Helix-Bridge-Challenge": challenge}
                    if self._bridge_token is not None
                    else None
                ),
            )
        except httpx.RequestError:
            raise ArapiBridgeTransportError(
                self._target,
                "local ARAPI bridge health request failed",
            ) from None
        if response.status_code != 200:
            raise ArapiBridgeProtocolError(
                self._target,
                "local ARAPI bridge health check failed",
                status_code=response.status_code,
            )
        try:
            payload: Any = response.json()
        except (UnicodeDecodeError, ValueError):
            raise ArapiBridgeProtocolError(
                self._target,
                "local ARAPI bridge returned invalid health data",
                status_code=response.status_code,
            ) from None
        if payload != {"status": "ok"}:
            raise ArapiBridgeProtocolError(
                self._target,
                "local ARAPI bridge returned invalid health data",
                status_code=response.status_code,
            )
        if self._bridge_token is not None:
            expected = (
                base64.urlsafe_b64encode(
                    hmac.new(
                        self._bridge_token.encode("utf-8"),
                        challenge.encode("ascii"),
                        hashlib.sha256,
                    ).digest()
                )
                .rstrip(b"=")
                .decode("ascii")
            )
            if not hmac.compare_digest(
                response.headers.get("X-Helix-Bridge-Proof", ""),
                expected,
            ):
                raise ArapiBridgeProtocolError(
                    self._target,
                    "local ARAPI bridge identity check failed",
                    status_code=response.status_code,
                )

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._client.aclose()

    def _ensure_open(self) -> None:
        if self._closed:
            raise ArapiBridgeClosedError(
                self._target,
                "local ARAPI bridge client is closed",
            )

    async def _post(
        self,
        path: str,
        operation_data: dict[str, str],
        *,
        timeout_seconds: int | None = None,
    ) -> tuple[Any, int]:
        self._ensure_open()
        if self._ensure_bridge is not None:
            # Recover before resolving credentials or sending business data.
            # Never retry a POST: a transport failure may follow a commit.
            await self._ensure_bridge()
            self._ensure_open()
        secret = await self._secrets.resolve(
            self._config.credentials,
            required_fields=("username", "password"),
        )
        form: dict[str, str] = {}
        try:
            with secret:
                form.update(
                    {
                        "host": self._config.gateway_host,
                        "port": str(self._config.gateway_port),
                        "username": secret.reveal("username"),
                        "password": secret.reveal("password"),
                    }
                )
                authentication_field = next(
                    (
                        name
                        for name in (
                            "authentication",
                            "authString",
                            "domain",
                        )
                        if name in secret.field_names
                    ),
                    None,
                )
                if authentication_field is not None:
                    form["authentication"] = secret.reveal(
                        authentication_field
                    )
                form.update(operation_data)
                try:
                    request_timeout = (
                        httpx.USE_CLIENT_DEFAULT
                        if timeout_seconds is None
                        else timeout_seconds
                    )
                    async with self._client.stream(
                        "POST",
                        path,
                        data=form,
                        headers=(
                            {"X-Helix-Bridge-Token": self._bridge_token}
                            if self._bridge_token is not None
                            else None
                        ),
                        timeout=request_timeout,
                    ) as streamed_response:
                        body = await _read_bounded_body(
                            streamed_response,
                            target=self._target,
                        )
                        response = httpx.Response(
                            status_code=streamed_response.status_code,
                            headers=streamed_response.headers,
                            content=body,
                            request=streamed_response.request,
                        )
                except httpx.RequestError:
                    raise ArapiBridgeTransportError(
                        self._target,
                        "local ARAPI bridge request failed",
                    ) from None
        finally:
            form.clear()

        if response.status_code == 409:
            raise ArapiBridgeConflictError(
                self._target,
                "entry changed after it was read",
                status_code=response.status_code,
            )
        if response.status_code == 403 and _contains_bridge_code(
            response, "ARAPI_ADMIN_REQUIRED"
        ):
            raise ArapiAdminRequiredError(
                self._target,
                "AR System administrator permission is required for SQL",
                status_code=response.status_code,
            )
        if response.status_code == 400 and _contains_bridge_code(
            response, "FORM_FIELD_AMBIGUOUS"
        ):
            raise ArapiFieldAmbiguousError(
                self._target,
                "requested field name identifies more than one field ID",
                status_code=response.status_code,
            )
        if response.status_code != 200:
            if _contains_arapi_error(response, _ARERR_FIELD_NOT_QUERYABLE):
                raise ArapiFieldNotQueryableError(
                    self._target,
                    "form query references a display-only field",
                    status_code=response.status_code,
                )
            if _contains_arapi_error(response, _ARERR_FORM_NOT_FOUND):
                raise ArapiFormNotFoundError(
                    self._target,
                    "form does not exist on the AR System server",
                    status_code=response.status_code,
                )
            raise ArapiBridgeProtocolError(
                self._target,
                "local ARAPI bridge rejected the request",
                status_code=response.status_code,
            )
        try:
            payload: Any = json.loads(response.content)
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            raise ArapiBridgeProtocolError(
                self._target,
                "local ARAPI bridge returned invalid JSON",
                status_code=response.status_code,
            ) from None
        return payload, response.status_code

    def __repr__(self) -> str:
        state = "closed" if self._closed else "open"
        return f"<ArapiBridgeClient target={self._target} state={state}>"


def _parse_forms(
    target: TargetKey,
    payload: Any,
    status_code: int,
) -> tuple[str, ...]:
    if not isinstance(payload, dict):
        raise _protocol_error(target, status_code)
    raw_forms = payload.get("forms")
    total = payload.get("total")
    if (
        not isinstance(raw_forms, list)
        or len(raw_forms) > _MAX_FORMS
        or not isinstance(total, int)
        or isinstance(total, bool)
        or total != len(raw_forms)
    ):
        raise _protocol_error(target, status_code)

    forms: list[str] = []
    folded: set[str] = set()
    for raw_form in raw_forms:
        if (
            not isinstance(raw_form, str)
            or not 1 <= len(raw_form.strip()) <= 255
            or _contains_control_characters(raw_form)
        ):
            raise _protocol_error(target, status_code)
        name = raw_form.strip()
        canonical = name.casefold()
        if canonical in folded:
            raise _protocol_error(target, status_code)
        folded.add(canonical)
        forms.append(name)
    return tuple(forms)


def _parse_sql_result(
    target: TargetKey,
    payload: Any,
    status_code: int,
    *,
    column_count: int,
    limit: int,
) -> ArapiSqlResult:
    if not isinstance(payload, dict) or set(payload) != {"rows", "truncated"}:
        raise _protocol_error(target, status_code)
    raw_rows = payload["rows"]
    truncated = payload["truncated"]
    if (
        not isinstance(raw_rows, list)
        or len(raw_rows) > limit
        or not isinstance(truncated, bool)
    ):
        raise _protocol_error(target, status_code)
    rows: list[tuple[str | int | float | bool | None, ...]] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, list) or len(raw_row) != column_count:
            raise _protocol_error(target, status_code)
        normalized: list[str | int | float | bool | None] = []
        for value in raw_row:
            if (
                value is None
                or isinstance(value, (str, bool, int))
                or (isinstance(value, float) and math.isfinite(value))
            ):
                normalized.append(value)
            else:
                raise _protocol_error(target, status_code)
        rows.append(tuple(normalized))
    return ArapiSqlResult(rows=tuple(rows), truncated=truncated)


def _parse_fields(
    target: TargetKey,
    payload: Any,
    status_code: int,
) -> tuple[ArapiField, ...]:
    if not isinstance(payload, dict):
        raise _protocol_error(target, status_code)
    raw_fields = payload.get("fields")
    total = payload.get("total")
    if (
        not isinstance(raw_fields, list)
        or len(raw_fields) > _MAX_FIELDS
        or not _is_integer(total)
        or total != len(raw_fields)
    ):
        raise _protocol_error(target, status_code)
    fields: list[ArapiField] = []
    ids: set[int] = set()
    for raw_field in raw_fields:
        if not isinstance(raw_field, dict):
            raise _protocol_error(target, status_code)
        field_id = raw_field.get("id")
        name = raw_field.get("name")
        datatype = raw_field.get("datatype")
        if (
            not _is_integer(field_id)
            or field_id < 1
            or not _is_normalizable_text(name, 255)
            or not _is_safe_text(datatype, 64)
            or field_id in ids
        ):
            raise _protocol_error(target, status_code)
        ids.add(field_id)
        fields.append(
            ArapiField(
                id=field_id,
                name=name.strip(),
                datatype=datatype,
            )
        )
    return tuple(fields)


def _parse_field_selection(
    target: TargetKey,
    payload: Any,
    status_code: int,
) -> ArapiFieldSelection:
    if not isinstance(payload, dict) or set(payload) != {
        "id",
        "name",
        "datatype",
        "selection_style",
        "values",
    }:
        raise _protocol_error(target, status_code)
    field_id = payload.get("id")
    name = payload.get("name")
    datatype = payload.get("datatype")
    selection_style = payload.get("selection_style")
    raw_values = payload.get("values")
    if (
        not _is_integer(field_id)
        or field_id < 1
        or field_id > 2_147_483_647
        or not _is_normalizable_text(name, 255)
        or not _is_safe_text(datatype, 64)
        or selection_style not in (None, "regular", "custom")
        or not isinstance(raw_values, list)
        or len(raw_values) > _MAX_SELECTION_VALUES
        or (selection_style is None and raw_values)
    ):
        raise _protocol_error(target, status_code)
    values: list[ArapiSelectionValue] = []
    numbers: set[int] = set()
    for raw_value in raw_values:
        if not isinstance(raw_value, dict) or set(raw_value) != {
            "number",
            "label",
        }:
            raise _protocol_error(target, status_code)
        number = raw_value.get("number")
        label = raw_value.get("label")
        if (
            not _is_integer(number)
            or number < -2_147_483_648
            or number > 2_147_483_647
            or number in numbers
            or not _is_normalizable_text(label, 255)
        ):
            raise _protocol_error(target, status_code)
        numbers.add(number)
        values.append(ArapiSelectionValue(number=number, label=label.strip()))
    return ArapiFieldSelection(
        id=field_id,
        name=name.strip(),
        datatype=datatype,
        selection_style=selection_style,
        values=tuple(values),
    )


def _parse_field_menu(
    target: TargetKey,
    payload: Any,
    status_code: int,
) -> ArapiFieldMenu:
    if not isinstance(payload, dict) or set(payload) != {
        "id",
        "name",
        "datatype",
        "has_menu",
        "menu_name",
        "menu_style",
    }:
        raise _protocol_error(target, status_code)
    field_id = payload.get("id")
    name = payload.get("name")
    datatype = payload.get("datatype")
    has_menu = payload.get("has_menu")
    menu_name = payload.get("menu_name")
    menu_style = payload.get("menu_style")
    if (
        not _is_integer(field_id)
        or field_id < 1
        or field_id > 2_147_483_647
        or not _is_normalizable_text(name, 255)
        or not _is_safe_text(datatype, 64)
        or not isinstance(has_menu, bool)
        or menu_style not in (None, "append", "overwrite")
        or (
            has_menu
            and (
                not _is_normalizable_text(menu_name, 255) or menu_style is None
            )
        )
        or (not has_menu and (menu_name is not None or menu_style is not None))
    ):
        raise _protocol_error(target, status_code)
    normalized_menu_name = None
    if has_menu:
        assert isinstance(menu_name, str)
        normalized_menu_name = menu_name.strip()
    return ArapiFieldMenu(
        id=field_id,
        name=name.strip(),
        datatype=datatype,
        has_menu=has_menu,
        menu_name=normalized_menu_name,
        menu_style=menu_style,
    )


def _parse_field_menu_values(
    target: TargetKey,
    payload: Any,
    status_code: int,
    *,
    expected_limit: int,
) -> ArapiFieldMenuValues:
    expected_keys = {
        "id",
        "name",
        "datatype",
        "has_menu",
        "menu_name",
        "menu_style",
        "menu_type",
        "values",
        "limit",
        "truncated",
    }
    if not isinstance(payload, dict) or set(payload) != expected_keys:
        raise _protocol_error(target, status_code)
    field_id = payload.get("id")
    name = payload.get("name")
    datatype = payload.get("datatype")
    has_menu = payload.get("has_menu")
    menu_name = payload.get("menu_name")
    menu_style = payload.get("menu_style")
    menu_type = payload.get("menu_type")
    values = payload.get("values")
    limit = payload.get("limit")
    truncated = payload.get("truncated")
    if (
        not _is_integer(field_id)
        or field_id < 1
        or field_id > 2_147_483_647
        or not _is_normalizable_text(name, 255)
        or not _is_safe_text(datatype, 64)
        or not isinstance(has_menu, bool)
        or menu_style not in (None, "append", "overwrite")
        or menu_type
        not in (
            None,
            "list",
            "query",
            "file",
            "sql",
            "server_side",
            "data_dictionary",
        )
        or not isinstance(values, list)
        or len(values) > _MAX_MENU_VALUES
        or len(values) > expected_limit
        or not _is_integer(limit)
        or limit != expected_limit
        or limit < 1
        or limit > _MAX_MENU_VALUES
        or not isinstance(truncated, bool)
        or (
            has_menu
            and (
                not _is_normalizable_text(menu_name, 255)
                or menu_style is None
                or menu_type is None
            )
        )
        or (
            not has_menu
            and (
                menu_name is not None
                or menu_style is not None
                or menu_type is not None
                or values
                or truncated
            )
        )
    ):
        raise _protocol_error(target, status_code)
    parsed_values: list[ArapiMenuValue] = []
    for raw_value in values:
        if not isinstance(raw_value, dict) or set(raw_value) != {
            "label",
            "value",
            "path",
        }:
            raise _protocol_error(target, status_code)
        label = raw_value.get("label")
        value = raw_value.get("value")
        path = raw_value.get("path")
        if (
            not _is_normalizable_text(label, _MAX_MENU_VALUE_LENGTH)
            or not _is_normalizable_text(value, _MAX_MENU_VALUE_LENGTH)
            or not isinstance(path, list)
            or len(path) > _MAX_MENU_DEPTH
            or any(
                not _is_normalizable_text(item, _MAX_MENU_VALUE_LENGTH)
                for item in path
            )
        ):
            raise _protocol_error(target, status_code)
        parsed_values.append(
            ArapiMenuValue(
                label=label.strip(),
                value=value.strip(),
                path=tuple(item.strip() for item in path),
            )
        )
    normalized_menu_name = None
    if has_menu:
        assert isinstance(menu_name, str)
        normalized_menu_name = menu_name.strip()
    return ArapiFieldMenuValues(
        id=field_id,
        name=name.strip(),
        datatype=datatype,
        has_menu=has_menu,
        menu_name=normalized_menu_name,
        menu_style=menu_style,
        menu_type=menu_type,
        values=tuple(parsed_values),
        limit=limit,
        truncated=truncated,
    )


def _parse_query_page(
    target: TargetKey,
    payload: Any,
    status_code: int,
    *,
    fields: tuple[str, ...],
    offset: int,
    limit: int,
    include_total: bool,
) -> ArapiQueryPage:
    if not isinstance(payload, dict):
        raise _protocol_error(target, status_code)
    raw_entries = payload.get("entries")
    raw_offset = payload.get("offset")
    raw_limit = payload.get("limit")
    raw_total = payload.get("total")
    if (
        not isinstance(raw_entries, list)
        or len(raw_entries) > limit
        or raw_offset != offset
        or raw_limit != limit
        or not _is_integer(raw_offset)
        or not _is_integer(raw_limit)
    ):
        raise _protocol_error(target, status_code)
    if include_total:
        if not _is_integer(raw_total) or raw_total < 0:
            raise _protocol_error(target, status_code)
        total: int | None = raw_total
    else:
        if "total" in payload:
            raise _protocol_error(target, status_code)
        total = None
    entries = tuple(
        _parse_entry(target, item, status_code, fields) for item in raw_entries
    )
    return ArapiQueryPage(
        entries=entries,
        offset=offset,
        limit=limit,
        total=total,
    )


def _parse_entry_result(
    target: TargetKey,
    payload: Any,
    status_code: int,
    *,
    entry_id: str,
    fields: tuple[str, ...],
) -> ArapiEntryResult:
    if (
        not isinstance(payload, dict)
        or payload.get("entry_id") != entry_id
        or "entry" not in payload
    ):
        raise _protocol_error(target, status_code)
    return ArapiEntryResult(
        entry_id=entry_id,
        entry=_parse_entry(target, payload["entry"], status_code, fields),
    )


def _parse_prepared_update(
    target: TargetKey,
    payload: Any,
    status_code: int,
    *,
    entry_id: str,
    fields: tuple[str, ...],
) -> ArapiPreparedUpdate:
    if (
        not isinstance(payload, dict)
        or payload.get("entry_id") != entry_id
        or "entry" not in payload
    ):
        raise _protocol_error(target, status_code)
    precondition = payload.get("precondition")
    fingerprint = payload.get("values_fingerprint")
    if (
        not isinstance(fingerprint, str)
        or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None
    ):
        raise _protocol_error(target, status_code)
    if (
        not isinstance(precondition, str)
        or not precondition.isascii()
        or not precondition.isdecimal()
        or not 1 <= int(precondition) <= 253_402_300_799
    ):
        raise _protocol_error(target, status_code)
    return ArapiPreparedUpdate(
        entry_id=entry_id,
        entry=_parse_entry(target, payload["entry"], status_code, fields),
        precondition=precondition,
        values_fingerprint=fingerprint,
    )


def _parse_verification(
    target: TargetKey,
    payload: Any,
    status_code: int,
    *,
    entry_id: str,
    fields: tuple[str, ...],
) -> ArapiWriteVerification:
    keys = ("matched_fields", "differing_fields", "unverified_fields")
    if not isinstance(payload, dict) or set(payload) != {
        "entry_id",
        "read_at",
        *keys,
    }:
        raise _protocol_error(target, status_code)
    if payload["entry_id"] != entry_id or not isinstance(
        payload["read_at"], str
    ):
        raise _protocol_error(target, status_code)
    try:
        read_at = datetime.fromisoformat(payload["read_at"])
        if read_at.utcoffset() is None:
            raise ValueError
    except ValueError:
        raise _protocol_error(target, status_code) from None
    expected = {name.casefold(): name for name in fields}
    seen: set[str] = set()
    groups: dict[str, tuple[str, ...]] = {}
    for key in keys:
        group = payload[key]
        if not isinstance(group, list) or len(group) > len(fields):
            raise _protocol_error(target, status_code)
        names = []
        for name in group:
            if (
                not isinstance(name, str)
                or name.casefold() not in expected
                or name.casefold() in seen
            ):
                raise _protocol_error(target, status_code)
            seen.add(name.casefold())
            names.append(expected[name.casefold()])
        groups[key] = tuple(names)
    if seen != set(expected):
        raise _protocol_error(target, status_code)
    return ArapiWriteVerification(read_at=read_at, **groups)


def _parse_write_result(
    target: TargetKey,
    payload: Any,
    status_code: int,
) -> str:
    if not isinstance(payload, dict) or set(payload) != {"entry_id"}:
        raise _protocol_error(target, status_code)
    entry_id = payload["entry_id"]
    if not _is_safe_text(entry_id, 255):
        raise _protocol_error(target, status_code)
    return entry_id


def _parse_create_result(
    target: TargetKey,
    payload: Any,
    status_code: int,
) -> str | None:
    if not isinstance(payload, dict) or set(payload) not in (
        {"entry_id"},
        {"entry_id", "native_id_category"},
    ):
        raise _protocol_error(target, status_code)
    entry_id = payload["entry_id"]
    safe_id = entry_id if _is_safe_text(entry_id, 255) else None
    record_create_identity(
        payload.get("native_id_category"),
        bridge_has_id=entry_id is not None,
        client_has_id=safe_id is not None,
    )
    if entry_id is not None and safe_id is None:
        raise _protocol_error(target, status_code)
    return safe_id


def _encode_update_values(
    values: Mapping[str, ArapiScalar | None],
) -> dict[str, str]:
    if None in values.values():
        if len(values) != 1:
            raise ValueError("clear requires one field")
        data = _encode_write_values({next(iter(values)): ""})
        del data["value_0"]
        data["value_type_0"] = "clear_char"
        return data
    return _encode_write_values(
        {k: v for k, v in values.items() if v is not None}
    )


def _encode_write_values(
    values: Mapping[str, ArapiScalar],
) -> dict[str, str]:
    if not 1 <= len(values) <= 32:
        raise ValueError("ARAPI write values must contain 1 to 32 fields")
    data = {"value_count": str(len(values))}
    folded: set[str] = set()
    for index, (field, value) in enumerate(values.items()):
        canonical = field.casefold()
        if (
            not _is_safe_text(field, 255)
            or "," in field
            or canonical in folded
        ):
            raise ValueError("ARAPI write field is invalid")
        folded.add(canonical)
        data[f"field_{index}"] = field
        if isinstance(value, bool):
            data[f"value_type_{index}"] = "boolean"
            data[f"value_{index}"] = str(value).lower()
        elif isinstance(value, int):
            data[f"value_type_{index}"] = "integer"
            data[f"value_{index}"] = str(value)
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("ARAPI write number must be finite")
            data[f"value_type_{index}"] = "number"
            data[f"value_{index}"] = repr(value)
        elif isinstance(value, str):
            if len(value) > 8_192:
                raise ValueError("ARAPI write string is too large")
            data[f"value_type_{index}"] = "string"
            data[f"value_{index}"] = value
        else:
            raise TypeError("ARAPI write value type is unsupported")
    return data


def _parse_entry(
    target: TargetKey,
    payload: Any,
    status_code: int,
    fields: tuple[str, ...],
) -> ArapiEntry:
    if not isinstance(payload, dict):
        raise _protocol_error(target, status_code)
    values = payload.get("values")
    if not isinstance(values, dict) or len(values) != len(fields):
        raise _protocol_error(target, status_code)
    expected = {field.casefold() for field in fields}
    actual: set[str] = set()
    for name in values:
        if (
            not _is_safe_text(name, 255)
            or name.casefold() not in expected
            or name.casefold() in actual
        ):
            raise _protocol_error(target, status_code)
        actual.add(name.casefold())
    if actual != expected:
        raise _protocol_error(target, status_code)
    return ArapiEntry(values=dict(values))


def _is_integer(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_safe_text(value: Any, maximum: int) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= maximum
        and value == value.strip()
        and not _contains_control_characters(value)
    )


def _is_normalizable_text(value: Any, maximum: int) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= maximum
        and not _contains_control_characters(value)
    )


def _contains_control_characters(value: str) -> bool:
    return any(
        ord(character) < 0x20 or ord(character) == 0x7F for character in value
    )


def _contains_arapi_error(response: httpx.Response, code: int) -> bool:
    """Recognize one bounded bridge error without exposing its body."""

    if len(response.content) > _MAX_RESPONSE_BYTES:
        return False
    try:
        payload: Any = response.json()
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    codes = payload.get("codes")
    return (
        payload.get("error") == "ARAPI operation failed"
        and isinstance(codes, list)
        and 1 <= len(codes) <= 32
        and all(_is_integer(item) for item in codes)
        and code in codes
    )


async def _read_bounded_body(
    response: httpx.Response,
    *,
    target: TargetKey,
) -> bytes:
    raw_length = response.headers.get("content-length")
    if raw_length is not None:
        try:
            declared_length = int(raw_length)
        except ValueError:
            declared_length = -1
        if declared_length < 0 or declared_length > _MAX_RESPONSE_BYTES:
            raise ArapiBridgeProtocolError(
                target,
                "local ARAPI bridge response exceeds the safety limit",
                status_code=response.status_code,
            )
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
            raise ArapiBridgeProtocolError(
                target,
                "local ARAPI bridge response exceeds the safety limit",
                status_code=response.status_code,
            )
        body.extend(chunk)
    return bytes(body)


def _contains_bridge_code(response: httpx.Response, code: str) -> bool:
    if len(response.content) > _MAX_RESPONSE_BYTES:
        return False
    try:
        payload: Any = response.json()
    except (UnicodeDecodeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("code") == code


def _protocol_error(
    target: TargetKey,
    status_code: int,
) -> ArapiBridgeProtocolError:
    return ArapiBridgeProtocolError(
        target,
        "local ARAPI bridge returned an invalid form catalog",
        status_code=status_code,
    )
