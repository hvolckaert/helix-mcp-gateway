"""Interrupt approved writes at deterministic suspension points."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from helix_mcp.clients.arapi import ArapiEntry
from helix_mcp.clients.arapi.models import ArapiQueryPage
from helix_mcp.services.writes import (
    ApplyWriteRequest,
    UpdateValuesRequest,
    WriteOutcomeUnknownError,
    WritePlanPersistenceError,
    WritePlanStateError,
    WritePlanStatus,
    WriteValuesRequest,
)
from tests.unit.services.writes.test_cmdb_tools import EndpointClient, ref
from tests.unit.services.writes.test_persistent_store import build_store
from tests.unit.services.writes.test_write_service import (
    ENTRY_ID,
    FORM,
    FakeCmdbClient,
    build_service,
    prepared,
    run,
)


@pytest.fixture(params=["memory", "sqlite"])
def backend(request, tmp_path):
    return tmp_path if request.param == "sqlite" else None


async def prepare(backend, operation="create", *, value="new"):
    """Create one approval and count only calls to its actual write method."""
    client = (
        EndpointClient() if operation == "relationship" else FakeCmdbClient([])
    )
    service, _ = build_service(
        client,
        allow_all_writable_forms=True,
        allow_all_creatable_fields=True,
        allow_all_updatable_fields=True,
    )
    if backend is not None:
        service._plans = build_store(backend)

    request = WriteValuesRequest(
        values={"Name": "sample"}, reason="offline test"
    )
    if operation == "update":
        client.outcomes.extend([prepared({"Name": "old"}), None])
        plan = await service.plan_update(
            environment="dev",
            form=FORM,
            request=UpdateValuesRequest(
                entry_id=ENTRY_ID,
                values={"Name": value},
                reason=request.reason,
            ),
        )
        send = "update_entry"
    elif operation in ("cmdb", "relationship"):
        endpoints = None
        if operation == "relationship":
            endpoints = (ref("LEFT"), ref("RIGHT"))
        else:
            client.outcomes.append("RESERVED")
        plan = await service.plan_cmdb_create(
            "dev", "SAMPLE", request, endpoints=endpoints
        )
        client.outcomes.append("CLASS")
        send = "create_cmdb_instance"
    else:
        client.outcomes.append(ENTRY_ID)
        plan = await service.plan_create_for_form(
            environment="dev", form=FORM, request=request
        )
        send = "create_entry"

    dispatch = AsyncMock(wraps=getattr(client, send))
    setattr(client, send, dispatch)
    apply = (
        service.apply_update if operation == "update" else service.apply_create
    )
    approval = ApplyWriteRequest(
        plan_id=plan.plan_id, plan_digest=plan.plan_digest
    )

    def attempt():
        return apply(environment="dev", request=approval)

    async def inspect():
        saved = await service.get_plan(environment="dev", plan_id=plan.plan_id)
        if backend is not None:
            # Reopen without crash recovery. The transition must already be durable.
            service._plans = build_store(backend)
            assert (
                await service.get_plan(environment="dev", plan_id=plan.plan_id)
                == saved
            )
        return saved

    return service, client, dispatch, attempt, inspect


class Suspension:
    def __init__(self):
        self.entered = asyncio.Event()
        self.stopped = asyncio.Event()

    async def hold(self, *args, **kwargs):
        self.entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.stopped.set()

    async def interrupt(self, operation):
        task = asyncio.create_task(operation)
        try:
            await asyncio.wait_for(self.entered.wait(), 3)
        finally:
            task.cancel()
        with pytest.raises(asyncio.CancelledError) as caught:
            await asyncio.wait_for(task, 3)
        assert task.cancelled() and self.stopped.is_set()
        return caught.value


def assert_cleared(plan):
    assert not plan.proposed_values and not plan.current_values
    assert not plan.reason


@pytest.mark.parametrize(
    "operation", ["create", "update", "cmdb", "relationship"]
)
def test_cancellation_in_flight_is_unknown_and_never_resent(
    backend, operation
):
    async def scenario():
        _, _, dispatch, attempt, inspect = await prepare(backend, operation)
        block = Suspension()
        dispatch.side_effect = block.hold
        await block.interrupt(attempt())
        saved = await inspect()
        assert saved.status is WritePlanStatus.OUTCOME_UNKNOWN
        assert_cleared(saved)
        with pytest.raises(WriteOutcomeUnknownError):
            await attempt()
        dispatch.assert_awaited_once()

    run(scenario())


@pytest.mark.parametrize("phase", ["quota", "endpoints"])
def test_cancellation_before_send_consumes_approval(
    backend, phase, monkeypatch
):
    async def scenario():
        operation = "relationship" if phase == "endpoints" else "create"
        service, client, dispatch, attempt, inspect = await prepare(
            backend, operation
        )
        block = Suspension()
        if phase == "quota":
            monkeypatch.setattr(type(service._limiter), "check", block.hold)
        else:
            client.get_cmdb_instance = block.hold
        await block.interrupt(attempt())
        saved = await inspect()
        assert saved.status is WritePlanStatus.FAILED
        assert_cleared(saved)
        with pytest.raises(WritePlanStateError):
            await attempt()
        dispatch.assert_not_awaited()

    run(scenario())


@pytest.mark.parametrize(
    ("operation", "resolve", "entry_id"),
    [
        ("create", False, ENTRY_ID),
        ("update", False, ENTRY_ID),
        ("cmdb", False, "001|002"),
        ("cmdb", True, None),
    ],
)
def test_cancelled_readback_keeps_receipt(
    backend, operation, resolve, entry_id
):
    async def scenario():
        _, client, dispatch, attempt, inspect = await prepare(
            backend, operation
        )
        block = Suspension()
        if resolve:
            client.query_entries = block.hold
        else:
            if operation == "cmdb":
                row = ArapiEntry(
                    values={
                        "DatasetId": "SAMPLE",
                        "InstanceId": "RESERVED",
                        "ClassId": "CLASS",
                        "RequestId": entry_id,
                    }
                )
                client.outcomes.append(ArapiQueryPage((row,), 0, 2, 1))
            client.verify_entry = block.hold
        await block.interrupt(attempt())
        saved = await inspect()
        assert saved.status is WritePlanStatus.APPLIED
        assert_cleared(saved)
        receipt = await attempt()
        assert receipt.reused_result
        assert receipt.verification.status == "unavailable"
        assert receipt.verification.reason == (
            "entry_id_unavailable" if resolve else "read_failed"
        )
        assert receipt.verification.read_at is None
        assert not receipt.verification.matched_fields
        assert "Name" in receipt.verification.unverified_fields
        assert saved.entry_id == receipt.entry_id == entry_id
        if operation == "cmdb":
            assert saved.instance_id == receipt.instance_id == "RESERVED"
        dispatch.assert_awaited_once()

    run(scenario())


def test_cancelling_a_waiter_does_not_close_the_owners_plan(
    backend, monkeypatch
):
    async def scenario():
        service, _, dispatch, attempt, inspect = await prepare(
            backend, "update"
        )
        owner = Suspension()
        dispatch.side_effect = owner.hold
        first = asyncio.create_task(attempt())
        try:
            await asyncio.wait_for(owner.entered.wait(), 3)
            waiter = Suspension()
            monkeypatch.setattr(type(service._plans), "acquire", waiter.hold)
            await waiter.interrupt(attempt())
            assert (await inspect()).status is WritePlanStatus.APPLYING
        finally:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(first, 3)
        assert (await inspect()).status is WritePlanStatus.OUTCOME_UNKNOWN
        dispatch.assert_awaited_once()

    run(scenario())


@pytest.mark.parametrize("when", ["before_commit", "after_commit"])
def test_cancellation_waits_for_local_receipt(backend, monkeypatch, when):
    async def scenario():
        service, _, dispatch, attempt, inspect = await prepare(backend)
        store = type(service._plans)
        complete = store.complete
        entered = asyncio.Event()
        release = asyncio.Event()

        async def hold():
            entered.set()
            await release.wait()

        async def delayed(self, plan_id, result):
            if when == "before_commit":
                await hold()
            saved = await complete(self, plan_id, result)
            if when == "after_commit":
                await hold()
            return saved

        monkeypatch.setattr(store, "complete", delayed)
        task = asyncio.create_task(attempt())
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
        saved = await inspect()
        assert saved.status is WritePlanStatus.APPLIED
        # A late failure cannot replace a stored receipt.
        await service._plans.fail(saved.plan_id, outcome_unknown=True)
        replay = await attempt()
        assert replay.reused_result and replay.entry_id == ENTRY_ID
        assert replay.verification.status == "matched"
        dispatch.assert_awaited_once()

    run(scenario())


def test_second_cancel_cannot_interrupt_local_failure(backend, monkeypatch):
    async def scenario():
        service, _, dispatch, attempt, inspect = await prepare(backend)
        block = Suspension()
        dispatch.side_effect = block.hold
        store = type(service._plans)
        fail = store.fail
        entered = asyncio.Event()
        release = asyncio.Event()

        async def delayed(self, plan_id, *, outcome_unknown):
            entered.set()
            await release.wait()
            await fail(self, plan_id, outcome_unknown=outcome_unknown)

        monkeypatch.setattr(store, "fail", delayed)
        task = asyncio.create_task(attempt())
        await asyncio.wait_for(block.entered.wait(), 3)
        task.cancel("original")
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel("second")
        release.set()
        with pytest.raises(asyncio.CancelledError, match="original"):
            await asyncio.wait_for(task, 3)
        assert block.stopped.is_set()
        assert (await inspect()).status is WritePlanStatus.OUTCOME_UNKNOWN
        dispatch.assert_awaited_once()

    run(scenario())


def test_failed_cleanup_reports_storage_error_without_leaking_data(
    backend, monkeypatch, caplog
):
    async def scenario():
        service, _, dispatch, attempt, inspect = await prepare(backend)
        block = Suspension()
        dispatch.side_effect = block.hold

        async def broken(*args, **kwargs):
            raise WritePlanPersistenceError("private storage detail")

        monkeypatch.setattr(type(service._plans), "fail", broken)
        cancelled = await block.interrupt(attempt())
        assert "could not be finalized" in cancelled.__notes__[0]
        saved = await inspect()
        assert saved.status is WritePlanStatus.APPLYING
        with pytest.raises(WritePlanStateError):
            await attempt()
        dispatch.assert_awaited_once()
        assert any(
            getattr(record, "event", None) == "write_plan_finalization_failed"
            and record.error_code == "WRITE_PLAN_PERSISTENCE_ERROR"
            for record in caplog.records
        )
        assert "private storage detail" not in caplog.text
        assert saved.plan_id not in caplog.text

    run(scenario())


@pytest.mark.parametrize("phase", ["dispatch", "verification"])
def test_cancelled_native_clear_requires_positive_verification(backend, phase):
    async def scenario():
        _, client, dispatch, attempt, inspect = await prepare(
            backend, "update", value=None
        )
        block = Suspension()
        if phase == "dispatch":
            dispatch.side_effect = block.hold
        else:
            client.verify_entry = block.hold
        await block.interrupt(attempt())
        saved = await inspect()
        assert saved.status is WritePlanStatus.OUTCOME_UNKNOWN
        assert saved.entry_id == ENTRY_ID
        assert_cleared(saved)
        with pytest.raises(WriteOutcomeUnknownError):
            await attempt()
        dispatch.assert_awaited_once()
        assert dispatch.await_args.kwargs["values"] == {"Name": None}

    run(scenario())


def test_native_clear_read_failure_is_not_a_persistence_error(backend):
    async def scenario():
        _, client, dispatch, attempt, inspect = await prepare(
            backend, "update", value=None
        )
        client.verify_entry = AsyncMock(side_effect=TimeoutError())
        with pytest.raises(
            WriteOutcomeUnknownError, match="native NULL could not be verified"
        ):
            await attempt()
        assert (await inspect()).status is WritePlanStatus.OUTCOME_UNKNOWN
        dispatch.assert_awaited_once()

    run(scenario())
