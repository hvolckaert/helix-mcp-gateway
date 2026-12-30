"""Policy-enforced two-phase creation and update of Helix entries."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Mapping
from enum import Enum, auto
from pathlib import Path
from typing import Any, Literal, Protocol, cast

from helix_mcp.clients.arapi import (
    ArapiBridgeClient,
    ArapiBridgeClientPool,
    ArapiBridgeConflictError,
    ArapiBridgeError,
    ArapiBridgeProtocolError,
    ArapiBridgeTransportError,
)
from helix_mcp.config import AccessMode, BackendKind, Environment, TargetKey
from helix_mcp.provenance import (
    ReadProvenance,
    ReadSource,
    policy_version,
    utc_now,
)
from helix_mcp.services.forms.errors import FormServiceError
from helix_mcp.services.forms.limiter import FormRateLimiter
from helix_mcp.services.forms.service import enforce_field_read_access
from helix_mcp.services.rate_limit import (
    RateLimitPersistenceError,
    SlidingWindowCounter,
)
from helix_mcp.services.writes import cmdb
from helix_mcp.services.writes.errors import (
    FormWriteConflictError,
    FormWriteDisabledError,
    FormWriteFieldNotAllowedError,
    FormWriteFormNotAllowedError,
    FormWriteRateLimitError,
    FormWriteReasonRequiredError,
    WriteOutcomeUnknownError,
    WritePlanPersistenceError,
    WritePlanStateError,
)
from helix_mcp.services.writes.models import (
    ApplyWriteRequest,
    ApplyWriteResult,
    JsonScalar,
    UpdateValuesRequest,
    WriteOperation,
    WritePlanResult,
    WritePlanStatus,
    WriteValuesRequest,
    WriteVerification,
)
from helix_mcp.services.writes.persistent_store import PersistentWritePlanStore
from helix_mcp.services.writes.store import StoredWritePlan, WritePlanStore
from helix_mcp.targeting import ResolvedTarget, TargetResolver

_CMDB_CLASSES = {
    name.casefold(): name for name in (cmdb.CI_FORM, cmdb.RELATION_FORM)
}
_CMDB_IDENTITY_FIELDS = ("InstanceId", "DatasetId", "ClassId", "RequestId")


class _ApplyPhase(Enum):
    PREFLIGHT = auto()
    DISPATCHED = auto()
    CONFIRMED = auto()
    SAVING = auto()


class ArapiClientProvider(Protocol):
    def get(self, target: ResolvedTarget) -> ArapiBridgeClient: ...


class FormWriteService:
    """Create reviewable plans and apply each approved plan at most once."""

    __slots__ = ("_clients", "_limiter", "_plans", "_read_limiter", "_targets")

    def __init__(
        self,
        targets: TargetResolver,
        clients: ArapiClientProvider | ArapiBridgeClientPool,
        plans: WritePlanStore | PersistentWritePlanStore,
        *,
        time_source: Callable[[], float] | None = None,
        rate_limit_database_path: Path | None = None,
        read_limiter: FormRateLimiter | None = None,
    ) -> None:
        self._targets = targets
        self._clients = clients
        self._plans = plans
        self._read_limiter = read_limiter or FormRateLimiter(
            time_source, database_path=rate_limit_database_path
        )
        self._limiter = _WriteRateLimiter(
            time_source=time_source,
            database_path=rate_limit_database_path,
        )

    async def get_cmdb_instance(
        self,
        environment: Environment,
        reference: cmdb.InstanceReference,
        attributes: cmdb.Attributes,
    ) -> cmdb.InstanceRead:
        target = self._resolve(environment)
        await self._read_limiter.check(
            target.key, target.policy.rate_limit_per_minute
        )
        return await cmdb.get_instance(
            target, self._clients.get(target), reference, attributes
        )

    async def plan_cmdb_create(
        self,
        environment: Environment,
        dataset_id: cmdb.DatasetId,
        request: WriteValuesRequest,
        *,
        endpoints: tuple[cmdb.InstanceReference, cmdb.InstanceReference]
        | None = None,
    ) -> WritePlanResult:
        protected = {
            "datasetid",
            "instanceid",
            "classid",
            "requestid",
            "entryid",
            "reconciliationidentity",
        }
        protected.update(
            (role + key).casefold()
            for role in cmdb.ROLES
            for key in cmdb.IDENTITY
        )
        for field in request.values:
            key = "".join(c for c in field.casefold() if c.isalnum())
            if (
                key in protected
                or field.casefold().startswith(("source.", "destination."))
                or key.isdecimal()
            ):
                raise FormWriteFieldNotAllowedError(
                    "CMDB identity fields are managed by the gateway"
                )
        values = {**request.values, "DatasetId": dataset_id}
        if endpoints is not None:
            for role, ref in zip(cmdb.ROLES, endpoints, strict=True):
                if ref.form != cmdb.CI_FORM or ref.dataset_id != dataset_id:
                    raise WritePlanStateError(
                        "endpoint is outside the supported dataset or CI class"
                    )
                values.update(
                    {
                        f"{role}.DatasetId": dataset_id,
                        f"{role}.InstanceId": ref.instance_id,
                        f"{role}.ClassId": "",
                    }
                )
        return await self._plan_create(
            environment=environment,
            form=cmdb.RELATION_FORM if endpoints else cmdb.CI_FORM,
            request=WriteValuesRequest(values=values, reason=request.reason),
            endpoints=endpoints,
        )

    async def plan_create_for_form(
        self,
        *,
        environment: str | Environment,
        form: str,
        request: WriteValuesRequest,
    ) -> WritePlanResult:
        return await self._plan_create(
            environment=environment, form=form, request=request, endpoints=None
        )

    async def _plan_create(
        self,
        *,
        environment: str | Environment,
        form: str,
        request: WriteValuesRequest,
        endpoints: tuple[cmdb.InstanceReference, cmdb.InstanceReference]
        | None,
    ) -> WritePlanResult:
        target = self._resolve(environment)
        cmdb_form = _CMDB_CLASSES.get(form.casefold())
        form = cmdb_form or form
        values = _enforce_write(
            target,
            operation=WriteOperation.CREATE,
            form=form,
            values=request.values,
            reason=request.reason,
        )
        operation = WriteOperation.CREATE
        if cmdb_form:
            await self._read_limiter.check(
                target.key, target.policy.rate_limit_per_minute
            )
            if any(k.casefold() == "instanceid" for k in values):
                raise FormWriteFieldNotAllowedError(
                    "the CMDB SDK allocates InstanceId"
                )
            dataset = next(
                (v for k, v in values.items() if k.casefold() == "datasetid"),
                None,
            )
            if (
                not isinstance(dataset, str)
                or not dataset.strip()
                or len(values) >= 32
            ):
                raise WritePlanStateError(
                    "CMDB create requires DatasetId and room for InstanceId"
                )
            enforce_field_read_access(target, form, cmdb.IDENTITY)
            values = _enforce_write(
                target,
                operation=WriteOperation.CREATE,
                form=form,
                values={**values, "InstanceId": ""},
                reason=request.reason,
            )
            if form == cmdb.RELATION_FORM:
                client = self._clients.get(target)
                enforce_field_read_access(
                    target,
                    form,
                    tuple(
                        field
                        for role in cmdb.ROLES
                        for field in cmdb.endpoint_fields(role)
                    ),
                )
                if endpoints:
                    for role, ref in zip(cmdb.ROLES, endpoints, strict=True):
                        resolved = await cmdb.endpoint_values(
                            target, client, role, ref
                        )
                        canonical = {
                            k.casefold(): v for k, v in resolved.items()
                        }
                        values.update(
                            {
                                k: canonical[k.casefold()]
                                for k in values
                                if k.casefold() in canonical
                            }
                        )
                else:
                    await cmdb.verify_endpoints(
                        target, client, dataset, values
                    )
            id_key = next(k for k in values if k.casefold() == "instanceid")
            values[id_key] = await self._clients.get(
                target
            ).reserve_cmdb_instance_id(form)
            operation = WriteOperation.CMDB_CREATE
        return await self._plans.create(
            operation=operation,
            target=target.key,
            form=form,
            entry_id=None,
            current_values=None,
            proposed_values=dict(values),
            reason=request.reason,
            precondition=None,
        )

    async def plan_update(
        self,
        *,
        environment: str | Environment,
        form: str,
        request: UpdateValuesRequest,
    ) -> WritePlanResult:
        target = self._resolve(environment)
        values = _enforce_write(
            target,
            operation=WriteOperation.UPDATE,
            form=form,
            values=request.values,
            reason=request.reason,
        )
        if None in values.values():
            enforce_field_read_access(target, form, tuple(values))
        prepared = await self._clients.get(target).prepare_update(
            form=form,
            entry_id=request.entry_id,
            fields=tuple(values),
            clear=None in values.values(),
        )
        current = _parse_current_values(prepared.entry.values, values)
        if None in values.values() and not isinstance(
            current.get(next(iter(values))), str
        ):
            raise WritePlanStateError("clear requires a current CHAR value")
        return await self._plans.create(
            operation=WriteOperation.UPDATE,
            target=target.key,
            form=form,
            entry_id=request.entry_id,
            current_values=current,
            proposed_values=values,
            reason=request.reason,
            precondition=prepared.precondition,
            values_fingerprint=prepared.values_fingerprint,
        )

    async def apply_create(
        self,
        *,
        environment: str | Environment,
        request: ApplyWriteRequest,
    ) -> ApplyWriteResult:
        plan = await self.get_plan(
            environment=environment, plan_id=request.plan_id
        )
        operation = (
            WriteOperation.CMDB_CREATE
            if plan.create_backend == "cmdb_sdk"
            else WriteOperation.CREATE
        )
        return await self._apply(
            environment=environment,
            operation=operation,
            request=request,
        )

    async def apply_update(
        self,
        *,
        environment: str | Environment,
        request: ApplyWriteRequest,
    ) -> ApplyWriteResult:
        return await self._apply(
            environment=environment,
            operation=WriteOperation.UPDATE,
            request=request,
        )

    async def get_plan(
        self,
        *,
        environment: str | Environment,
        plan_id: str,
    ) -> WritePlanResult:
        target = self._resolve(environment)
        return await self._plans.get(plan_id=plan_id, target=target.key)

    async def cancel_plan(
        self,
        *,
        environment: str | Environment,
        plan_id: str,
    ) -> WritePlanResult:
        target = self._resolve(environment)
        return await self._plans.cancel(plan_id=plan_id, target=target.key)

    async def _apply(
        self,
        *,
        environment: str | Environment,
        operation: WriteOperation,
        request: ApplyWriteRequest,
    ) -> ApplyWriteResult:
        target = self._resolve(environment)
        acquired = await self._plans.acquire(
            plan_id=request.plan_id,
            plan_digest=request.plan_digest,
            operation=operation,
            target=target.key,
        )
        if acquired.reused_result is not None:
            return acquired.reused_result
        assert acquired.plan is not None
        plan = acquired.plan
        # Only the task that acquired the plan may settle it.
        # Clearing a field requires positive evidence of a native NULL.
        clear = None in plan.proposed_values.values()
        phase = _ApplyPhase.PREFLIGHT
        instance_id = None
        entry_id = None
        try:
            values = _enforce_write(
                target,
                operation=operation,
                form=plan.form,
                values=plan.proposed_values,
                reason=plan.reason,
            )
            await self._limiter.check(
                target.key,
                target.policy.write_rate_limit_per_minute,
            )
            client = self._clients.get(target)
            if operation is WriteOperation.CMDB_CREATE:
                enforce_field_read_access(target, plan.form, cmdb.IDENTITY)
                keyed = {k.casefold(): v for k, v in values.items()}
                reserved, dataset = (
                    keyed.get("instanceid"),
                    keyed.get("datasetid"),
                )
                if not isinstance(reserved, str) or not isinstance(
                    dataset, str
                ):
                    raise WritePlanStateError("incomplete CMDB plan identity")
                if plan.form == cmdb.RELATION_FORM:
                    enforce_field_read_access(
                        target,
                        plan.form,
                        tuple(
                            field
                            for role in cmdb.ROLES
                            for field in cmdb.endpoint_fields(role)
                        ),
                    )
                    # A failed preflight is terminal and precedes the only create attempt.
                    try:
                        await cmdb.verify_endpoints(
                            target, client, dataset, values
                        )
                    except ArapiBridgeError:
                        raise WritePlanStateError(
                            "CMDB endpoint read unavailable"
                        ) from None
                phase = _ApplyPhase.DISPATCHED
                class_id = await client.create_cmdb_instance(
                    form=plan.form,
                    values=cast(Mapping[str, JsonScalar], values),
                )
                phase = _ApplyPhase.CONFIRMED
                instance_id = reserved
                entry_id = await _resolve_cmdb_entry(
                    client, target, plan.form, reserved, dataset, class_id
                )
            elif operation is WriteOperation.CREATE:
                phase = _ApplyPhase.DISPATCHED
                entry_id = await client.create_entry(
                    form=plan.form,
                    values=cast(Mapping[str, JsonScalar], values),
                )
            else:
                assert plan.entry_id is not None
                assert plan.precondition is not None
                if plan.values_fingerprint is None:
                    raise WritePlanStateError(
                        "update plan needs value preconditions; create and approve a new plan"
                    )
                if clear:
                    enforce_field_read_access(target, plan.form, tuple(values))
                phase = _ApplyPhase.DISPATCHED
                await client.update_entry(
                    form=plan.form,
                    entry_id=plan.entry_id,
                    values=values,
                    precondition=plan.precondition,
                    values_fingerprint=plan.values_fingerprint,
                )
                entry_id = plan.entry_id
            phase = _ApplyPhase.CONFIRMED
            result = _receipt(
                plan,
                entry_id,
                instance_id,
                await _verify_write(
                    client, target, plan.form, entry_id, values
                ),
            )
            if clear and (
                result.verification is None
                or result.verification.status != "matched"
            ):
                raise WriteOutcomeUnknownError(
                    "native NULL could not be verified"
                )
            phase = _ApplyPhase.SAVING
            return await _persist(self._plans.complete(plan.plan_id, result))
        except asyncio.CancelledError as cancelled:
            if phase is _ApplyPhase.SAVING:
                # The protected local transition has already finished.
                raise
            if phase is _ApplyPhase.CONFIRMED and not clear:
                # The remote call returned. Only the read-back was lost.
                receipt = _receipt(
                    plan,
                    entry_id,
                    instance_id,
                    WriteVerification(
                        status="unavailable",
                        unverified_fields=tuple(plan.proposed_values),
                        reason="read_failed"
                        if entry_id
                        else "entry_id_unavailable",
                    ),
                )
                await _persist(
                    self._plans.complete(plan.plan_id, receipt), cancelled
                )
            else:
                await _persist(
                    self._plans.fail(
                        plan.plan_id,
                        outcome_unknown=phase is not _ApplyPhase.PREFLIGHT,
                    ),
                    cancelled,
                )
            raise
        except ArapiBridgeConflictError:
            await _persist(
                self._plans.fail(plan.plan_id, outcome_unknown=False)
            )
            raise FormWriteConflictError(
                "entry changed after the write plan was created"
            ) from None
        except ArapiBridgeError as error:
            outcome_unknown = clear or _arapi_outcome_unknown(error)
            await _persist(
                self._plans.fail(plan.plan_id, outcome_unknown=outcome_unknown)
            )
            if outcome_unknown:
                raise WriteOutcomeUnknownError(
                    "write outcome is unknown and cannot be retried"
                ) from None
            raise
        except WriteOutcomeUnknownError:
            await _persist(
                self._plans.fail(plan.plan_id, outcome_unknown=True)
            )
            raise
        except Exception:
            confirmed = phase in (_ApplyPhase.CONFIRMED, _ApplyPhase.SAVING)
            await _persist(
                self._plans.fail(plan.plan_id, outcome_unknown=confirmed)
            )
            if confirmed:
                raise WriteOutcomeUnknownError(
                    "write succeeded but its local result could not be "
                    "persisted; the operation cannot be retried"
                ) from None
            raise

    def _resolve(
        self,
        environment: str | Environment,
    ) -> ResolvedTarget:
        return self._targets.resolve(
            environment=environment,
            backend=BackendKind.ARAPI,
        )


def _receipt(
    plan: StoredWritePlan,
    entry_id: str | None,
    instance_id: str | None,
    verification: WriteVerification,
) -> ApplyWriteResult:
    return ApplyWriteResult(
        plan_id=plan.plan_id,
        operation=plan.operation.public_operation,
        create_backend=plan.operation.create_backend,
        environment=plan.target.environment,
        form=plan.form,
        status=WritePlanStatus.APPLIED,
        entry_id=entry_id,
        instance_id=instance_id,
        verification=verification,
    )


async def _persist[T](
    transition: Coroutine[Any, Any, T],
    cancelled: asyncio.CancelledError | None = None,
) -> T:
    """Finish only the local state change before propagating cancellation."""
    task = asyncio.create_task(transition)
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            # Even a repeated cancel must not strand the transition.
            cancelled = cancelled or exc
        except Exception:
            break  # Retrieve the exception below, even if cancellation won.
    if cancelled is None:
        return task.result()
    if task.cancelled() or task.exception() is not None:
        cancelled.add_note(
            "Write plan could not be finalized. Reconcile without resending."
        )
        logging.getLogger(__name__).error(
            "cancelled write plan could not be finalized",
            extra={
                "event": "write_plan_finalization_failed",
                "error_code": WritePlanPersistenceError.code,
            },
        )
    raise cancelled from None


class _WriteRateLimiter:
    __slots__ = ("_counter",)

    def __init__(
        self,
        *,
        time_source: Callable[[], float] | None,
        database_path: Path | None = None,
    ) -> None:
        self._counter = SlidingWindowCounter(
            "form_write",
            database_path=database_path,
            time_source=time_source,
        )

    async def check(self, target: TargetKey, limit: int) -> None:
        try:
            allowed = await self._counter.acquire(target, limit)
        except RateLimitPersistenceError:
            raise FormWriteRateLimitError(
                "form write rate limit is unavailable"
            ) from None
        if not allowed:
            raise FormWriteRateLimitError("form write rate limit was reached")


def _enforce_write[T: JsonScalar | None](
    target: ResolvedTarget,
    *,
    operation: WriteOperation,
    form: str,
    values: Mapping[str, T],
    reason: str,
) -> dict[str, T]:
    if None in values.values() and (
        operation is not WriteOperation.UPDATE or len(values) != 1
    ):
        raise WritePlanStateError("invalid clear plan")
    policy = target.policy
    if policy.access_mode is not AccessMode.READ_WRITE:
        raise FormWriteDisabledError(
            "requested form write is disabled by target policy"
        )
    form_in_scope = policy.allow_all_forms or form in policy.allowed_forms
    form_is_writable = (
        policy.allow_all_writable_forms or form in policy.writable_forms
    )
    if not form_in_scope or not form_is_writable:
        raise FormWriteFormNotAllowedError(
            "form is not included in the write allowlist"
        )
    if policy.require_write_reason and not reason.strip():
        raise FormWriteReasonRequiredError("write reason is required")
    sensitive = {field.casefold() for field in policy.sensitive_fields}
    markers = tuple(
        marker.casefold() for marker in policy.sensitive_field_markers
    )
    requested = {field.casefold() for field in values}
    if sensitive & requested or any(
        marker in field for marker in markers for field in requested
    ):
        raise FormWriteFieldNotAllowedError("write requests a sensitive field")
    fields_by_form = (
        policy.creatable_fields_by_form
        if operation is not WriteOperation.UPDATE
        else policy.updatable_fields_by_form
    )
    allow_all_fields = (
        policy.allow_all_creatable_fields
        if operation is not WriteOperation.UPDATE
        else policy.allow_all_updatable_fields
    )
    allow_all_fields_for_forms = (
        policy.allow_all_creatable_fields_for_forms
        if operation is not WriteOperation.UPDATE
        else policy.allow_all_updatable_fields_for_forms
    )
    if allow_all_fields or form in allow_all_fields_for_forms:
        return dict(values)
    allowed = {
        field.casefold(): field for field in fields_by_form.get(form, ())
    }
    if not requested.issubset(allowed):
        raise FormWriteFieldNotAllowedError(
            "write requests a field outside the write allowlist"
        )
    return {
        allowed[field.casefold()]: value for field, value in values.items()
    }


def _parse_current_values(
    raw_values: Mapping[str, object],
    requested: Mapping[str, JsonScalar | None],
) -> dict[str, JsonScalar | None]:
    by_name = {
        str(field).casefold(): value
        for field, value in raw_values.items()
        if isinstance(field, str)
    }
    current: dict[str, JsonScalar | None] = {}
    for field in requested:
        value = by_name.get(field.casefold())
        if value is None or isinstance(value, (str, int, float, bool)):
            current[field] = value
    return current


async def _resolve_cmdb_entry(
    client: ArapiBridgeClient,
    target: ResolvedTarget,
    form: str,
    instance_id: str,
    dataset: str,
    class_id: str,
) -> str | None:
    try:
        enforce_field_read_access(target, form, _CMDB_IDENTITY_FIELDS)
    except FormServiceError:
        return None
    identity = {
        "InstanceId": instance_id,
        "DatasetId": dataset,
        "ClassId": class_id,
    }
    # AR string literals escape a double quote by doubling it.
    predicates = []
    for field, value in identity.items():
        literal = value.replace('"', '""')
        predicates.append(f"'{field}' = \"{literal}\"")
    try:
        page = await client.query_entries(
            form=form,
            fields=_CMDB_IDENTITY_FIELDS,
            qualification=" AND ".join(predicates),
            sort=(),
            offset=0,
            limit=2,
            include_total=True,
        )
        if page.total != 1 or len(page.entries) != 1:
            return None
        row = page.entries[0].values
        entry_id = row.get("RequestId")
        if (
            any(row.get(field) != value for field, value in identity.items())
            or not isinstance(entry_id, str)
            or len(entry_id) > 255
            or any(ord(c) < 32 or ord(c) == 127 for c in entry_id)
            or len(entry_id.split("|")) != 2
            or not all(entry_id.split("|"))
        ):
            return None
        return entry_id
    except Exception:
        # CMDB already committed. Preserve its identity if the join cannot be read.
        return None


async def _verify_write(
    client: ArapiBridgeClient,
    target: ResolvedTarget,
    form: str,
    entry_id: str | None,
    values: Mapping[str, JsonScalar | None],
) -> WriteVerification:
    if entry_id is None:
        return WriteVerification(
            status="unavailable",
            unverified_fields=tuple(values),
            reason="entry_id_unavailable",
        )
    try:
        enforce_field_read_access(target, form, tuple(values))
        observed = await client.verify_entry(
            form=form, entry_id=entry_id, values=values
        )
        status: Literal["matched", "different", "unavailable"] = (
            "different"
            if observed.differing_fields
            else "unavailable"
            if observed.unverified_fields
            else "matched"
        )
        return WriteVerification(
            status=status,
            read_at=observed.read_at,
            provenance=ReadProvenance(
                environment=target.key.environment,
                source=ReadSource(
                    operation="verify_write",
                    backend="arapi",
                    form=form,
                    entry_id=entry_id,
                ),
                read_at=utc_now(),
                data_read_at=observed.read_at,
                cached=False,
                cache_reads=(),
                policy_versions={
                    target.key.environment: policy_version(target.policy)
                },
            ),
            matched_fields=observed.matched_fields,
            differing_fields=observed.differing_fields,
            unverified_fields=observed.unverified_fields,
            reason="unsupported_or_unavailable_values"
            if observed.unverified_fields
            else None,
        )
    except Exception:
        # The write already succeeded. A verification error must not suggest a
        # failed write, leak backend data, or trigger another write attempt.
        return WriteVerification(
            status="unavailable",
            unverified_fields=tuple(values),
            reason="read_failed",
        )


def _arapi_outcome_unknown(error: ArapiBridgeError) -> bool:
    return isinstance(
        error,
        (ArapiBridgeTransportError, ArapiBridgeProtocolError),
    )
