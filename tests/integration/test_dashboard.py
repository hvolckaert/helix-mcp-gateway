from __future__ import annotations

import http.client
import importlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from dotenv import dotenv_values

import helix_mcp.dashboard as dashboard_module
from helix_mcp.clients.arapi import (
    ArapiAdminRequiredError,
    ArapiField,
    ArapiSqlResult,
)
from helix_mcp.config import (
    AccessMode,
    Environment,
    TargetKey,
    TargetPolicyConfig,
    load_single_instance_config,
)
from helix_mcp.dashboard import (
    DashboardConfigurationError,
    DashboardConflictError,
    DashboardHTTPServer,
    DashboardLaunchError,
    DashboardProcessLauncher,
    DashboardService,
)
from helix_mcp.dashboard_update_worker import (
    load_update_status,
    write_update_status,
)
from helix_mcp.installation.managed import (
    ManagedInstallation,
    activate_managed_installation,
)
from helix_mcp.installation.setup import setup_installation
from helix_mcp.installation.updater import ReleaseStatus
from helix_mcp.services.database import (
    DatabaseObjectKind,
    DatabaseObjectMetadata,
)
from tests.support.java_bridge import build_test_runtime

PROJECT_ROOT = Path(__file__).resolve().parents[2]
installation_setup_module = importlib.import_module(
    "helix_mcp.installation.setup"
)


def _installation(tmp_path: Path, *, secret: str | None = None) -> Path:
    config_path = tmp_path / "helix.yaml"
    config_path.write_bytes((PROJECT_ROOT / "config/helix.yaml").read_bytes())
    dotenv_path = tmp_path / ".env"
    lines = [f"HELIX_CONFIG_PATH={json.dumps(str(config_path))}"]
    if secret is not None:
        lines.append(
            "HELIX_CREDENTIAL_DEV=" + json.dumps(secret, ensure_ascii=False)
        )
    dotenv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    dotenv_path.chmod(0o600)
    return dotenv_path


def _managed_installation(
    tmp_path: Path,
    *,
    version: str = "0.6.8",
) -> tuple[Path, Path, ManagedInstallation]:
    dotenv_path = _installation(tmp_path)
    workspace = tmp_path / "data"
    bridge = workspace / "bridge/helix-arapi-bridge.jar"
    bridge.parent.mkdir(parents=True)
    bridge.write_bytes(b"bridge")
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(f"HELIX_ARAPI_BRIDGE_JAR_PATH={bridge}\n")
    server = workspace / f"runtime/{version}/venv/bin/helix-mcp"
    server.parent.mkdir(parents=True)
    server.write_text("server", encoding="utf-8")
    (
        server.parent / ("python.exe" if os.name == "nt" else "python")
    ).write_text("python", encoding="utf-8")
    managed = activate_managed_installation(
        workspace=workspace,
        version=version,
        server_command=server,
        dotenv_path=dotenv_path,
    )
    return dotenv_path, workspace, managed


def _configuration(
    state: dict[str, object],
    *,
    credentials: dict[str, object] | None = None,
) -> dict[str, object]:
    configuration = state["configuration"]
    assert isinstance(configuration, dict)
    server = configuration["server"]
    arapi = configuration["arapi"]
    assert isinstance(server, dict)
    assert isinstance(arapi, dict)
    return {
        "revision": state["revision"],
        "server": {
            "log_level": "WARNING",
            "metadata_cache_ttl_seconds": server["metadata_cache_ttl_seconds"],
            "health_cache_ttl_seconds": server["health_cache_ttl_seconds"],
            "write_plan_ttl_seconds": server["write_plan_ttl_seconds"],
            "max_pending_write_plans": server["max_pending_write_plans"],
        },
        "arapi": {
            "bridge_base_url": "http://127.0.0.1:8091",
            "request_timeout_seconds": arapi["request_timeout_seconds"],
            "pool_size": arapi["pool_size"],
        },
        "policies": configuration["policies"],
        "credentials": credentials or {},
    }


@pytest.mark.integration
def test_state_is_sanitized_and_describes_fixed_environments(
    tmp_path: Path,
) -> None:
    raw_secret = json.dumps(
        {"username": "private-user", "password": "private-password"}
    )
    service = DashboardService(
        _installation(tmp_path, secret=raw_secret),
        process_environment={},
    )

    state = service.state()
    serialized = json.dumps(state)

    assert "private-user" not in serialized
    assert "private-password" not in serialized
    assert state["files"] == {
        "configuration": "helix.yaml",
        "dotenv": ".env",
    }
    configuration = state["configuration"]
    assert isinstance(configuration, dict)
    environments = configuration["environments"]
    assert [item["environment"] for item in environments] == [
        "dev",
        "qa",
        "prod",
    ]
    assert [item["gateway_port"] for item in environments] == [
        46_000,
        47_000,
        48_000,
    ]
    assert environments[0]["credential"] == {
        "configured": True,
        "source": "dotenv",
        "editable": True,
    }
    policies = configuration["policies"]
    assert isinstance(policies, dict)
    assert set(policies) == {"dev", "qa", "prod"}
    assert set(policies["dev"]) == set(TargetPolicyConfig.model_fields)
    update = state["update"]
    assert isinstance(update, dict)
    assert update["managed"] is False
    assert update["release"]["status"] == "unavailable"


@pytest.mark.integration
def test_new_installation_opens_dashboard_with_missing_runtime_requirements(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        installation_setup_module,
        "_KNOWN_ARAPI_ROOTS",
        (),
    )
    monkeypatch.setattr(
        installation_setup_module, "jdk_executable", lambda home: None
    )
    monkeypatch.setattr(
        installation_setup_module, "find_java_homes", lambda: ()
    )
    monkeypatch.setattr(dashboard_module, "jdk_executable", lambda home: None)
    result = setup_installation(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
    )

    state = DashboardService(
        result.dotenv_path, process_environment={}
    ).state()

    assert result.pending == ("arapi", "java")
    assert state["local_requirements"] == {
        "credentials_configured": 0,
        "arapi": "needs_attention",
        "java": "needs_attention",
        "bridge": "needs_attention",
        "kaazing": "not_checked",
    }
    assert state["configuration"]["arapi"]["lib_dir"] is None
    assert state["folder_picker_home"] == str(Path.home())


@pytest.mark.integration
def test_managed_update_can_be_checked_and_started(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotenv_path, workspace, _managed = _managed_installation(tmp_path)
    monkeypatch.setattr(
        dashboard_module,
        "check_for_update",
        lambda **kwargs: ReleaseStatus(
            status="available",
            repository="hvolckaert/helix-mcp-gateway",
            current_version="0.6.8",
            latest_version="0.7.0",
            update_available=True,
        ),
    )
    captured: dict[str, object] = {}

    class FakeWorker:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        def start(self) -> SimpleNamespace:
            return SimpleNamespace(pid=4_321)

    monkeypatch.setattr(
        dashboard_module,
        "DashboardUpdateWorkerLauncher",
        FakeWorker,
    )
    write_update_status(
        workspace,
        {
            "status": "running",
            "current_version": "0.6.8",
            "target_version": "0.6.9",
            "process_id": 99_999,
        },
    )
    monkeypatch.setattr(
        dashboard_module,
        "dashboard_update_worker_is_active",
        lambda _process_id: False,
    )
    service = DashboardService(dotenv_path, process_environment={})

    update = service.check_update()
    started = service.start_update(
        dashboard_port=8_766,
        dashboard_token="local-token",
    )

    assert update["managed"] is True
    assert update["release"]["latest_version"] == "0.7.0"
    assert started == {
        "status": "started",
        "target_version": "0.7.0",
        "process_id": 4_321,
    }
    assert captured["workspace"] == workspace
    assert captured["dashboard_port"] == 8_766
    assert captured["dashboard_token"] == "local-token"
    operation = load_update_status(workspace)
    assert operation is not None
    assert operation["status"] == "preparing"
    assert operation["current_version"] == "0.6.8"
    assert operation["target_version"] == "0.7.0"
    assert isinstance(operation["requested_at"], str)


@pytest.mark.integration
def test_dashboard_preserves_recent_worker_launch_race(
    tmp_path: Path,
) -> None:
    _dotenv, workspace, managed = _managed_installation(tmp_path)
    write_update_status(
        workspace,
        {
            "status": "preparing",
            "current_version": "0.6.8",
            "target_version": "0.7.0",
            "requested_at": dashboard_module._utc_timestamp(),
        },
    )

    reconciled = DashboardService._reconcile_update_operation(
        workspace,
        managed,
    )

    assert reconciled is not None
    assert reconciled["status"] == "preparing"
    assert "error_code" not in reconciled


@pytest.mark.integration
def test_dashboard_marks_dead_or_unrelated_worker_stale(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _dotenv, workspace, managed = _managed_installation(tmp_path)
    write_update_status(
        workspace,
        {
            "status": "running",
            "current_version": "0.6.8",
            "target_version": "0.7.0",
            "process_id": 1_234,
        },
    )
    monkeypatch.setattr(
        dashboard_module,
        "dashboard_update_worker_is_active",
        lambda _process_id: False,
    )

    reconciled = DashboardService._reconcile_update_operation(
        workspace,
        managed,
    )

    assert reconciled is not None
    assert reconciled["status"] == "error"
    assert reconciled["error_code"] == "DASHBOARD_UPDATE_WORKER_STOPPED"
    assert reconciled["current_version"] == "0.6.8"
    assert "process_id" not in reconciled
    assert load_update_status(workspace) == reconciled


@pytest.mark.integration
def test_dashboard_preserves_verified_active_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _dotenv, workspace, managed = _managed_installation(tmp_path)
    active = {
        "status": "running",
        "current_version": "0.6.8",
        "target_version": "0.7.0",
        "process_id": 1_234,
    }
    write_update_status(workspace, active)
    monkeypatch.setattr(
        dashboard_module,
        "dashboard_update_worker_is_active",
        lambda _process_id: True,
    )

    reconciled = DashboardService._reconcile_update_operation(
        workspace,
        managed,
    )

    assert reconciled == active


@pytest.mark.integration
def test_dashboard_marks_target_active_update_successful(
    tmp_path: Path,
) -> None:
    _dotenv, workspace, managed = _managed_installation(
        tmp_path,
        version="0.7.0",
    )
    write_update_status(
        workspace,
        {
            "status": "running",
            "current_version": "0.6.8",
            "target_version": "0.7.0",
            "process_id": 1_234,
        },
    )

    reconciled = DashboardService._reconcile_update_operation(
        workspace,
        managed,
    )

    assert reconciled is not None
    assert reconciled["status"] == "success"
    assert reconciled["current_version"] == "0.7.0"
    assert "process_id" not in reconciled
    assert "finished_at" in reconciled
    assert load_update_status(workspace) == reconciled


@pytest.mark.integration
def test_configure_updates_yaml_and_write_only_credential(
    tmp_path: Path,
) -> None:
    dotenv_path = _installation(tmp_path)
    service = DashboardService(dotenv_path, process_environment={})
    state = service.state()
    request = _configuration(
        state,
        credentials={
            "dev": {
                "username": "dashboard-user",
                "password": "dashboard-password",
                "authentication": "example-domain",
            }
        },
    )

    result = service.configure(request)

    assert result["restart_required"] is True
    config = yaml.safe_load((tmp_path / "helix.yaml").read_text())
    assert config["server"]["log_level"] == "WARNING"
    assert config["arapi"]["bridge_base_url"] == ("http://127.0.0.1:8091/")
    assert [policy["name"] for policy in config["policies"]] == [
        "dev",
        "qa",
        "prod",
    ]
    assert config["policy_by_environment"] == {
        "dev": "dev",
        "qa": "qa",
        "prod": "prod",
    }
    values = dotenv_values(dotenv_path, interpolate=False)
    stored = json.loads(values["HELIX_CREDENTIAL_DEV"])
    assert stored == {
        "username": "dashboard-user",
        "password": "dashboard-password",
        "authentication": "example-domain",
    }
    serialized_result = json.dumps(result)
    assert "dashboard-user" not in serialized_result
    assert "dashboard-password" not in serialized_result
    if os.name != "nt":
        assert dotenv_path.stat().st_mode & 0o077 == 0


@pytest.mark.integration
def test_dashboard_selects_valid_arapi_folder_and_rebuilds_bridge(
    tmp_path: Path,
) -> None:
    if shutil.which("java") is None:
        pytest.skip("Java is required")
    java_dir = tmp_path / "java"
    java_dir.mkdir()
    bridge, libraries = build_test_runtime(java_dir)
    replacement = tmp_path / "other-lib"
    shutil.copytree(libraries, replacement)
    dotenv_path = _installation(tmp_path)
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(
            f"HELIX_ARAPI_BRIDGE_JAR_PATH={json.dumps(str(bridge))}\n"
        )
        stream.write(f"HELIX_ARAPI_LIB_DIR={json.dumps(str(libraries))}\n")
    service = DashboardService(dotenv_path, process_environment={})
    state = service.state()
    assert state["configuration"]["arapi"]["lib_dir"] == str(libraries)
    browsed = service.browse_local_folders({"path": str(libraries)})
    arapi = state["configuration"]["arapi"]
    assert (
        browsed["arapi_version"]
        == arapi["client_version"]
        == "21.30.07-SNAPSHOT"
    )
    assert (
        browsed["arapi_jar"] == arapi["client_jar"] == "arapi2130_build007.jar"
    )
    assert (
        browsed["cmdb_sdk"]
        == arapi["cmdb_sdk"]
        == {"status": "absent", "jar": None, "version": None}
    )
    assert {item["name"] for item in browsed["items"]} >= {
        "arapi2130_build007.jar",
        "arapiext2130_build007.jar",
    }
    request = _configuration(state)
    request["arapi_lib_dir"] = str(replacement)

    result = service.configure(request)

    assert result["configuration"]["arapi"]["lib_dir"] == str(replacement)
    assert dotenv_values(dotenv_path, interpolate=False)[
        "HELIX_ARAPI_LIB_DIR"
    ] == str(replacement)
    assert bridge.is_file()
    assert bridge.read_bytes() != b""


@pytest.mark.integration
def test_dashboard_rejects_invalid_arapi_folder_without_changing_files(
    tmp_path: Path,
) -> None:
    dotenv_path = _installation(tmp_path)
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    request["arapi_lib_dir"] = str(tmp_path / "missing-lib")
    before_dotenv = dotenv_path.read_bytes()
    before_config = (tmp_path / "helix.yaml").read_bytes()

    with pytest.raises(
        DashboardConfigurationError,
        match="AR API library directory is invalid",
    ):
        service.configure(request)

    assert dotenv_path.read_bytes() == before_dotenv
    assert (tmp_path / "helix.yaml").read_bytes() == before_config


@pytest.mark.integration
def test_dashboard_folder_browser_reports_inaccessible_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = DashboardService(_installation(tmp_path), process_environment={})
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    original_is_dir = Path.is_dir

    def is_dir_with_denied_path(path: Path) -> bool:
        if path == blocked:
            raise PermissionError("access denied")
        return original_is_dir(path)

    monkeypatch.setattr(Path, "is_dir", is_dir_with_denied_path)
    with pytest.raises(
        DashboardConfigurationError, match="folder is unavailable"
    ):
        service.browse_local_folders({"path": str(blocked)})
    service.close()


@pytest.mark.integration
def test_dashboard_can_save_java_folder_while_arapi_is_pending(
    tmp_path: Path,
) -> None:
    dotenv_path = _installation(tmp_path)
    bridge = tmp_path / "data/bridge/helix-arapi-bridge.jar"
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(
            f"HELIX_ARAPI_BRIDGE_JAR_PATH={json.dumps(str(bridge))}\n"
        )
    jdk = tmp_path / "jdk"
    executable = jdk / "bin" / ("java.exe" if os.name == "nt" else "java")
    executable.parent.mkdir(parents=True)
    executable.write_text("java", encoding="utf-8")
    executable.chmod(0o700)
    (jdk / "release").write_text(
        'JAVA_VERSION="17.0.1"\n'
        'MODULES="java.base jdk.compiler jdk.jartool"\n',
        encoding="utf-8",
    )
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    request["java_home"] = str(jdk)

    result = service.configure(request)

    assert result["configuration"]["arapi"]["java_home"] == str(jdk)
    assert result["local_requirements"]["arapi"] == "needs_attention"
    assert result["local_requirements"]["bridge"] == "needs_attention"
    assert dotenv_values(dotenv_path, interpolate=False)[
        "HELIX_JAVA_HOME"
    ] == str(jdk)
    assert not bridge.exists()
    browsed = service.browse_local_folders({"path": str(jdk)})
    assert browsed["java_available"] is True
    assert any(
        item["name"] == "bin" and item["kind"] == "folder"
        for item in browsed["items"]
    )


@pytest.mark.integration
def test_dashboard_can_save_arapi_folder_while_java_is_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if shutil.which("java") is None:
        pytest.skip("Java is required to create the AR API test JARs")
    java_dir = tmp_path / "java"
    java_dir.mkdir()
    _, libraries = build_test_runtime(java_dir)
    dotenv_path = _installation(tmp_path)
    bridge = tmp_path / "data/bridge/helix-arapi-bridge.jar"
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(
            f"HELIX_ARAPI_BRIDGE_JAR_PATH={json.dumps(str(bridge))}\n"
        )
    monkeypatch.setattr(dashboard_module, "jdk_executable", lambda home: None)
    monkeypatch.setattr(
        dashboard_module,
        "build_bridge",
        lambda *args, **kwargs: pytest.fail("bridge must wait for Java"),
    )
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    request["arapi_lib_dir"] = str(libraries)

    result = service.configure(request)

    assert result["configuration"]["arapi"]["lib_dir"] == str(libraries)
    assert result["local_requirements"]["java"] == "needs_attention"
    assert not bridge.exists()
    assert dotenv_values(dotenv_path, interpolate=False)[
        "HELIX_ARAPI_LIB_DIR"
    ] == str(libraries)


@pytest.mark.integration
def test_dashboard_selects_jdk_folder_and_rebuilds_bridge(
    tmp_path: Path,
) -> None:
    java_command = shutil.which("java")
    if java_command is None:
        pytest.skip("Java is required")
    jdk = Path(java_command).resolve().parent.parent
    java_dir = tmp_path / "java"
    java_dir.mkdir()
    bridge, libraries = build_test_runtime(java_dir)
    dotenv_path = _installation(tmp_path)
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(
            f"HELIX_ARAPI_BRIDGE_JAR_PATH={json.dumps(str(bridge))}\n"
        )
        stream.write(f"HELIX_ARAPI_LIB_DIR={json.dumps(str(libraries))}\n")
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    request["java_home"] = str(jdk)

    result = service.configure(request)

    assert result["configuration"]["arapi"]["java_home"] == str(jdk)
    assert result["local_requirements"]["java"] == "ready"
    assert dotenv_values(dotenv_path, interpolate=False)[
        "HELIX_JAVA_HOME"
    ] == str(jdk)
    assert (
        service.browse_local_folders({"path": str(jdk)})["java_available"]
        is True
    )


@pytest.mark.integration
def test_dashboard_restores_bridge_when_library_path_save_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if shutil.which("java") is None:
        pytest.skip("Java is required")
    java_dir = tmp_path / "java"
    java_dir.mkdir()
    bridge, libraries = build_test_runtime(java_dir)
    replacement = tmp_path / "other-lib"
    shutil.copytree(libraries, replacement)
    dotenv_path = _installation(tmp_path)
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(
            f"HELIX_ARAPI_BRIDGE_JAR_PATH={json.dumps(str(bridge))}\n"
        )
        stream.write(f"HELIX_ARAPI_LIB_DIR={json.dumps(str(libraries))}\n")
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    request["arapi_lib_dir"] = str(replacement)
    before_bridge = bridge.read_bytes()
    before_dotenv = dotenv_path.read_bytes()
    before_config = (tmp_path / "helix.yaml").read_bytes()
    original_write = dashboard_module._atomic_write
    failed = False

    def fail_dotenv_once(path: Path, content: bytes, **kwargs: object) -> None:
        nonlocal failed
        if path == dotenv_path and not failed:
            failed = True
            raise OSError("simulated save failure")
        original_write(path, content, **kwargs)

    monkeypatch.setattr(dashboard_module, "_atomic_write", fail_dotenv_once)

    with pytest.raises(
        DashboardConfigurationError, match="previous files were restored"
    ):
        service.configure(request)

    assert failed
    assert bridge.read_bytes() == before_bridge
    assert dotenv_path.read_bytes() == before_dotenv
    assert (tmp_path / "helix.yaml").read_bytes() == before_config


@pytest.mark.integration
def test_dashboard_removes_new_bridge_when_first_save_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if shutil.which("java") is None:
        pytest.skip("Java is required")
    java_dir = tmp_path / "java"
    java_dir.mkdir()
    _, libraries = build_test_runtime(java_dir)
    dotenv_path = _installation(tmp_path)
    bridge = tmp_path / "data/bridge/helix-arapi-bridge.jar"
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(
            f"HELIX_ARAPI_BRIDGE_JAR_PATH={json.dumps(str(bridge))}\n"
        )
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    request["arapi_lib_dir"] = str(libraries)
    original_write = dashboard_module._atomic_write
    failed = False

    def fail_dotenv_once(path: Path, content: bytes, **kwargs: object) -> None:
        nonlocal failed
        if path == dotenv_path and not failed:
            failed = True
            raise OSError("simulated save failure")
        original_write(path, content, **kwargs)

    monkeypatch.setattr(dashboard_module, "_atomic_write", fail_dotenv_once)

    with pytest.raises(
        DashboardConfigurationError, match="previous files were restored"
    ):
        service.configure(request)

    assert failed
    assert not bridge.exists()
    assert (
        dotenv_values(dotenv_path, interpolate=False).get(
            "HELIX_ARAPI_LIB_DIR"
        )
        is None
    )


@pytest.mark.integration
def test_configure_reloads_managed_openclaw_and_reports_applied(
    tmp_path: Path,
) -> None:
    dotenv_path = _installation(tmp_path)
    workspace = tmp_path / "data"
    bridge = workspace / "bridge/helix-arapi-bridge.jar"
    bridge.parent.mkdir(parents=True)
    bridge.write_bytes(b"bridge")
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(f"HELIX_ARAPI_BRIDGE_JAR_PATH={bridge}\n")
    server = workspace / "runtime/0.7.0/venv/bin/helix-mcp"
    server.parent.mkdir(parents=True)
    server.write_text("server", encoding="utf-8")
    (
        server.parent / ("python.exe" if os.name == "nt" else "python")
    ).write_text("python", encoding="utf-8")
    openclaw = tmp_path / "bin/openclaw"
    openclaw.parent.mkdir()
    openclaw.write_text("openclaw", encoding="utf-8")
    activate_managed_installation(
        workspace=workspace,
        version="0.7.0",
        server_command=server,
        dotenv_path=dotenv_path,
        client="openclaw",
        server_name="helix",
        openclaw_command=openclaw,
    )
    calls: list[list[str]] = []

    def runner(command: list[str], **kwargs: object):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    service = DashboardService(
        dotenv_path,
        process_environment={},
        command_runner=runner,
    )

    result = service.configure(_configuration(service.state()))

    assert calls == [[str(openclaw), "mcp", "reload"]]
    assert result["restart_required"] is False
    assert result["application"] == {
        "client": "openclaw",
        "status": "applied",
        "error_code": None,
    }


@pytest.mark.integration
def test_configure_keeps_saved_files_when_openclaw_reload_fails(
    tmp_path: Path,
) -> None:
    dotenv_path = _installation(tmp_path)
    workspace = tmp_path / "data"
    bridge = workspace / "bridge/helix-arapi-bridge.jar"
    bridge.parent.mkdir(parents=True)
    bridge.write_bytes(b"bridge")
    with dotenv_path.open("a", encoding="utf-8") as stream:
        stream.write(f"HELIX_ARAPI_BRIDGE_JAR_PATH={bridge}\n")
    server = workspace / "runtime/0.7.0/venv/bin/helix-mcp"
    server.parent.mkdir(parents=True)
    server.write_text("server", encoding="utf-8")
    (
        server.parent / ("python.exe" if os.name == "nt" else "python")
    ).write_text("python", encoding="utf-8")
    openclaw = tmp_path / "bin/openclaw"
    openclaw.parent.mkdir()
    openclaw.write_text("openclaw", encoding="utf-8")
    activate_managed_installation(
        workspace=workspace,
        version="0.7.0",
        server_command=server,
        dotenv_path=dotenv_path,
        client="openclaw",
        server_name="helix",
        openclaw_command=openclaw,
    )

    def runner(command: list[str], **kwargs: object):
        return subprocess.CompletedProcess(command, 1, "", "failed")

    service = DashboardService(
        dotenv_path,
        process_environment={},
        command_runner=runner,
    )
    request = _configuration(service.state())

    result = service.configure(request)

    assert result["restart_required"] is True
    assert result["application"] == {
        "client": "openclaw",
        "status": "reload_failed",
        "error_code": "OPENCLAW_INTEGRATION_ERROR",
    }
    assert (
        yaml.safe_load((tmp_path / "helix.yaml").read_text())["server"][
            "log_level"
        ]
        == "WARNING"
    )


@pytest.mark.integration
def test_dashboard_can_enable_controlled_writes_for_prod(
    tmp_path: Path,
) -> None:
    dotenv_path = _installation(tmp_path)
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    policies = request["policies"]
    assert isinstance(policies, dict)
    prod = policies["prod"]
    assert isinstance(prod, dict)
    prod.update(
        {
            "allowed_forms": ["Example:WritableForm"],
            "writable_forms": ["Example:WritableForm"],
            "creatable_fields_by_form": {
                "Example:WritableForm": ["Description"]
            },
            "updatable_fields_by_form": {
                "Example:WritableForm": ["Description"]
            },
            "access_mode": "read_write",
            "require_human_approval": True,
            "write_rate_limit_per_minute": 3,
        }
    )

    service.configure(request)

    config = load_single_instance_config(tmp_path / "helix.yaml")
    prod_policy = next(
        policy for policy in config.policies if policy.name == "prod"
    )
    assert prod_policy.access_mode is AccessMode.READ_WRITE
    assert prod_policy.writable_forms == ("Example:WritableForm",)
    assert prod_policy.write_rate_limit_per_minute == 3


@pytest.mark.integration
def test_dashboard_can_enable_broad_non_sensitive_write_scopes(
    tmp_path: Path,
) -> None:
    service = DashboardService(
        _installation(tmp_path),
        process_environment={},
    )
    request = _configuration(service.state())
    policies = request["policies"]
    assert isinstance(policies, dict)
    dev = policies["dev"]
    assert isinstance(dev, dict)
    dev.update(
        {
            "allow_all_forms": True,
            "allowed_forms": [],
            "allow_all_writable_forms": True,
            "writable_forms": [],
            "allow_all_creatable_fields": True,
            "creatable_fields_by_form": {},
            "allow_all_updatable_fields": True,
            "updatable_fields_by_form": {},
            "access_mode": "read_write",
        }
    )

    state = service.configure(request)

    config = load_single_instance_config(tmp_path / "helix.yaml")
    dev_policy = next(
        policy for policy in config.policies if policy.name == "dev"
    )
    assert dev_policy.allow_all_writable_forms is True
    assert dev_policy.allow_all_creatable_fields is True
    assert dev_policy.allow_all_updatable_fields is True
    configured = state["configuration"]["policies"]["dev"]
    assert isinstance(configured, dict)
    assert configured["allow_all_writable_forms"] is True
    assert configured["allow_all_creatable_fields"] is True
    assert configured["allow_all_updatable_fields"] is True


@pytest.mark.integration
def test_dashboard_can_mix_exact_and_per_form_broad_write_fields(
    tmp_path: Path,
) -> None:
    service = DashboardService(
        _installation(tmp_path),
        process_environment={},
    )
    request = _configuration(service.state())
    policies = request["policies"]
    assert isinstance(policies, dict)
    dev = policies["dev"]
    assert isinstance(dev, dict)
    dev.update(
        {
            "allow_all_fields": True,
            "allowed_forms": ["Example:One", "Example:Two"],
            "allowed_fields_by_form": {},
            "writable_forms": ["Example:One", "Example:Two"],
            "allow_all_creatable_fields_for_forms": ["Example:One"],
            "creatable_fields_by_form": {"Example:Two": ["Description"]},
            "allow_all_updatable_fields_for_forms": ["Example:Two"],
            "updatable_fields_by_form": {"Example:One": ["Status"]},
            "access_mode": "read_write",
        }
    )

    state = service.configure(request)

    config = load_single_instance_config(tmp_path / "helix.yaml")
    policy = next(item for item in config.policies if item.name == "dev")
    assert policy.allow_all_creatable_fields_for_forms == ("Example:One",)
    assert policy.creatable_fields_by_form == {"Example:Two": ("Description",)}
    assert policy.allow_all_updatable_fields_for_forms == ("Example:Two",)
    assert policy.updatable_fields_by_form == {"Example:One": ("Status",)}
    configured = state["configuration"]["policies"]["dev"]
    assert isinstance(configured, dict)
    assert configured["allow_all_creatable_fields_for_forms"] == [
        "Example:One"
    ]
    assert configured["allow_all_updatable_fields_for_forms"] == [
        "Example:Two"
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    "field",
    [
        "allow_form_reads",
        "require_human_approval",
        "require_write_reason",
    ],
)
def test_dashboard_rejects_disabling_managed_policy_guarantees(
    tmp_path: Path,
    field: str,
) -> None:
    service = DashboardService(
        _installation(tmp_path),
        process_environment={},
    )
    request = _configuration(service.state())
    policies = request["policies"]
    assert isinstance(policies, dict)
    dev = policies["dev"]
    assert isinstance(dev, dict)
    dev[field] = False

    with pytest.raises(
        DashboardConfigurationError,
        match="invalid request at: policies",
    ):
        service.configure(request)


@pytest.mark.integration
def test_stale_revision_preserves_both_files(tmp_path: Path) -> None:
    dotenv_path = _installation(tmp_path)
    service = DashboardService(dotenv_path, process_environment={})
    state = service.state()
    request = _configuration(state)
    original_config = (tmp_path / "helix.yaml").read_bytes()
    dotenv_path.write_text(
        dotenv_path.read_text() + "# external change\n",
        encoding="utf-8",
    )
    changed_dotenv = dotenv_path.read_bytes()

    with pytest.raises(DashboardConflictError, match="reload"):
        service.configure(request)

    assert (tmp_path / "helix.yaml").read_bytes() == original_config
    assert dotenv_path.read_bytes() == changed_dotenv


@pytest.mark.integration
def test_process_managed_credential_cannot_be_replaced(
    tmp_path: Path,
) -> None:
    dotenv_path = _installation(tmp_path)
    service = DashboardService(
        dotenv_path,
        process_environment={"HELIX_CREDENTIAL_DEV": "private"},
    )
    state = service.state()
    request = _configuration(
        state,
        credentials={
            "dev": {
                "username": "new-user",
                "password": "new-password",
            }
        },
    )

    with pytest.raises(
        DashboardConfigurationError,
        match="managed by the process environment",
    ):
        service.configure(request)


@pytest.mark.integration
def test_preflight_forwards_only_process_managed_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class Report:
        def model_dump(self, *, mode: str) -> dict[str, object]:
            assert mode == "json"
            return {"status": "ready", "checks": []}

    async def fake_check_readiness(
        *args: object,
        **kwargs: object,
    ) -> Report:
        captured.update(kwargs)
        return Report()

    monkeypatch.setattr(
        dashboard_module,
        "check_readiness",
        fake_check_readiness,
    )
    service = DashboardService(
        _installation(tmp_path),
        process_environment={
            "HELIX_CONFIG_PATH": "/tmp/untrusted.yaml",
            "HELIX_CREDENTIAL_DEV": "private",
            "PATH": "/tmp/untrusted",
        },
    )

    report = service.preflight({"live": False, "environments": []})

    assert report == {"status": "ready", "checks": []}
    assert captured["environ"] == {"HELIX_CREDENTIAL_DEV": "private"}
    assert captured["environments"] is None


@pytest.mark.integration
def test_dashboard_tracks_kaazing_live_checks_for_setup_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Report:
        def __init__(self, environments: tuple[object, ...]) -> None:
            self.environments = environments

        def model_dump(self, *, mode: str) -> dict[str, object]:
            return {
                "status": "ready",
                "checks": [
                    {"name": f"live.{environment}.kaazing", "status": "passed"}
                    for environment in self.environments
                ],
            }

    async def fake_check_readiness(*args: object, **kwargs: object) -> Report:
        return Report(kwargs["environments"])

    monkeypatch.setattr(
        dashboard_module, "check_readiness", fake_check_readiness
    )
    dotenv_path = _installation(tmp_path)
    credentials = {
        "HELIX_CREDENTIAL_DEV": "private-dev",
        "HELIX_CREDENTIAL_QA": "private-qa",
        "HELIX_CREDENTIAL_PROD": "private-prod",
    }
    service = DashboardService(
        dotenv_path,
        process_environment=credentials,
    )
    assert service.state()["local_requirements"]["kaazing"] == "not_checked"

    for index, environment in enumerate(("dev", "qa", "prod")):
        report = service.preflight(
            {"live": True, "environments": [environment]}
        )
        assert report["kaazing_status_persisted"] is True
        restarted = DashboardService(
            dotenv_path,
            process_environment=credentials,
        )
        assert restarted.state()["kaazing_checks"] == {
            name: "ready" for name in ("dev", "qa", "prod")[: index + 1]
        }
        assert restarted.state()["local_requirements"]["kaazing"] == (
            "ready" if index == 2 else "not_checked"
        )
        service = restarted

    assert service.state()["local_requirements"]["kaazing"] == "ready"
    assert service.state()["kaazing_checks"] == {
        "dev": "ready",
        "qa": "ready",
        "prod": "ready",
    }
    status_file = tmp_path / "state" / "dashboard-kaazing-checks.json"
    assert status_file.is_file()
    if os.name != "nt":
        assert status_file.stat().st_mode & 0o077 == 0
    saved = service.configure(_configuration(service.state()))
    assert saved["local_requirements"]["kaazing"] == "ready"
    assert (
        DashboardService(
            dotenv_path,
            process_environment=credentials,
        ).state()["local_requirements"]["kaazing"]
        == "ready"
    )


@pytest.mark.integration
def test_dashboard_readiness_uses_only_configured_environments(
    tmp_path: Path,
) -> None:
    raw_secret = json.dumps(
        {"username": "private-user", "password": "private-password"}
    )
    service = DashboardService(
        _installation(tmp_path, secret=raw_secret),
        process_environment={},
    )
    service._kaazing_status = {  # type: ignore[attr-defined]
        Environment.DEV: "ready",
        Environment.QA: "needs_attention",
    }

    state = service.state()

    assert state["local_requirements"]["credentials_configured"] == 1
    assert state["local_requirements"]["kaazing"] == "ready"


@pytest.mark.integration
def test_dashboard_catalog_filters_and_paginates_policy_independent_metadata(
    tmp_path: Path,
) -> None:
    service = DashboardService(_installation(tmp_path), process_environment={})
    captured: list[tuple[object, ...]] = []

    class FakeMetadataSession:
        def list_forms(
            self,
            environment: object,
            revision: str,
            *,
            refresh: bool = False,
        ) -> tuple[str, ...]:
            captured.append(("forms", environment, revision))
            return ("Zeta:Form", "alpha:Form", "Alpha:Form", "Beta:Form")

        def list_fields(
            self,
            environment: object,
            form: str,
            revision: str,
            *,
            refresh: bool = False,
        ) -> tuple[ArapiField, ...]:
            captured.append(("fields", environment, form, revision))
            return (
                ArapiField(id=8, name="Status", datatype="ENUM"),
                ArapiField(id=7, name="Description", datatype="CHAR"),
            )

        def close(self) -> None:
            return None

        def list_sql_objects(
            self,
            environment: object,
            revision: str,
            *,
            refresh: bool = False,
        ) -> tuple[tuple[DatabaseObjectMetadata, ...], bool]:
            captured.append(("sql_objects", environment, revision))
            return (
                (
                    DatabaseObjectMetadata(
                        schema_name="public",
                        name="tickets",
                        kind=DatabaseObjectKind.TABLE,
                    ),
                    DatabaseObjectMetadata(
                        schema_name="reporting",
                        name="ticket_summary",
                        kind=DatabaseObjectKind.VIEW,
                    ),
                ),
                False,
            )

    service._metadata_session = FakeMetadataSession()  # type: ignore[assignment]

    forms = service.form_catalog(
        {
            "environment": "qa",
            "name_contains": "form",
            "offset": 1,
            "limit": 2,
        }
    )
    fields = service.field_catalog(
        {
            "environment": "qa",
            "form": "alpha:Form",
            "name_contains": "s",
        }
    )
    sql_objects = service.sql_object_catalog(
        {
            "environment": "qa",
            "name_contains": "ticket",
            "kind": "view",
        }
    )

    assert forms == {
        "environment": "qa",
        "items": [{"name": "Beta:Form"}, {"name": "Zeta:Form"}],
        "offset": 1,
        "limit": 2,
        "total": 3,
    }
    assert fields == {
        "environment": "qa",
        "form": "alpha:Form",
        "items": [
            {"id": 7, "name": "Description", "datatype": "CHAR"},
            {"id": 8, "name": "Status", "datatype": "ENUM"},
        ],
        "offset": 0,
        "limit": 100,
        "total": 2,
    }
    assert sql_objects == {
        "environment": "qa",
        "items": [
            {
                "schema": "reporting",
                "name": "ticket_summary",
                "qualified_name": "reporting.ticket_summary",
                "kind": "view",
            }
        ],
        "offset": 0,
        "limit": 100,
        "total": 1,
        "truncated": False,
    }
    assert captured[0][0:2] == ("forms", dashboard_module.Environment.QA)
    assert captured[1][0:3] == (
        "fields",
        dashboard_module.Environment.QA,
        "alpha:Form",
    )
    assert captured[2][0:2] == (
        "sql_objects",
        dashboard_module.Environment.QA,
    )
    assert all(len(str(item[-1])) == 64 for item in captured)


@pytest.mark.integration
def test_confirmed_non_admin_credential_cannot_enable_sql(
    tmp_path: Path,
) -> None:
    service = DashboardService(_installation(tmp_path), process_environment={})
    service._metadata_session = SimpleNamespace(  # type: ignore[assignment]
        check_sql_access=lambda environment, revision, refresh=False: False,
        close=lambda: None,
    )

    capability = service.sql_capability({"environment": "prod"})

    assert capability == {
        "environment": "prod",
        "status": "administrator_required",
    }
    request = _configuration(service.state())
    policies = request["policies"]
    assert isinstance(policies, dict)
    prod = policies["prod"]
    assert isinstance(prod, dict)
    prod.update(
        {
            "allow_sql": True,
            "allow_all_sql_objects": True,
        }
    )

    with pytest.raises(
        DashboardConfigurationError,
        match="administrator permission for: prod",
    ):
        service.configure(request)


@pytest.mark.integration
def test_dashboard_metadata_session_reuses_bridge_catalog_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str | None]] = []

    class FakeClient:
        async def list_forms(self) -> tuple[str, ...]:
            calls.append(("forms", None))
            return ("Example:Form",)

        async def list_fields(self, form: str) -> tuple[ArapiField, ...]:
            calls.append(("fields", form))
            return (ArapiField(id=1, name="Request ID", datatype="CHAR"),)

        async def query_sql(self, **kwargs: object) -> ArapiSqlResult:
            calls.append(("sql_objects", None))
            return ArapiSqlResult(
                rows=(("public", "tickets", "table"),),
                truncated=False,
            )

    client = FakeClient()

    class FakeApplication:
        settings = SimpleNamespace(metadata_cache_ttl_seconds=60)
        target_resolver = SimpleNamespace(
            resolve=lambda **kwargs: SimpleNamespace(
                policy=SimpleNamespace(query_timeout_seconds=30)
            )
        )
        arapi_clients = SimpleNamespace(get=lambda target: client)

        def __init__(self) -> None:
            self.started = False
            self.closed = False

        async def astart(self) -> None:
            self.started = True

        async def aclose(self) -> None:
            self.closed = True

    application = FakeApplication()
    monkeypatch.setattr(
        dashboard_module,
        "load_application",
        lambda *args, **kwargs: application,
    )
    session = dashboard_module._DashboardMetadataSession(
        _installation(tmp_path),
        {},
    )
    try:
        assert session.list_forms(
            dashboard_module.Environment.DEV,
            "a" * 64,
        ) == ("Example:Form",)
        assert session.list_forms(
            dashboard_module.Environment.DEV,
            "a" * 64,
        ) == ("Example:Form",)
        assert session.list_fields(
            dashboard_module.Environment.DEV,
            "Example:Form",
            "a" * 64,
        ) == (ArapiField(id=1, name="Request ID", datatype="CHAR"),)
        assert session.list_sql_objects(
            dashboard_module.Environment.DEV,
            "a" * 64,
        ) == (
            (
                DatabaseObjectMetadata(
                    schema_name="public",
                    name="tickets",
                    kind=DatabaseObjectKind.TABLE,
                ),
            ),
            False,
        )
        assert (
            session.check_sql_access(
                dashboard_module.Environment.DEV,
                "a" * 64,
            )
            is True
        )
        assert application.started is True
        assert calls == [
            ("forms", None),
            ("fields", "Example:Form"),
            ("sql_objects", None),
        ]
    finally:
        session.close()
    assert application.closed is True


@pytest.mark.integration
def test_dashboard_sql_capability_recognizes_admin_required(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeClient:
        async def query_sql(self, **kwargs: object) -> ArapiSqlResult:
            raise ArapiAdminRequiredError(
                TargetKey(environment=dashboard_module.Environment.PROD),
                "administrator permission is required",
                status_code=403,
            )

    class FakeApplication:
        settings = SimpleNamespace(metadata_cache_ttl_seconds=60)
        target_resolver = SimpleNamespace(
            resolve=lambda **kwargs: SimpleNamespace(
                policy=SimpleNamespace(query_timeout_seconds=30)
            )
        )
        arapi_clients = SimpleNamespace(get=lambda target: FakeClient())

        async def astart(self) -> None:
            return None

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(
        dashboard_module,
        "load_application",
        lambda *args, **kwargs: FakeApplication(),
    )
    session = dashboard_module._DashboardMetadataSession(
        _installation(tmp_path),
        {},
    )
    try:
        assert (
            session.check_sql_access(
                dashboard_module.Environment.PROD,
                "b" * 64,
            )
            is False
        )
    finally:
        session.close()


@pytest.mark.integration
def test_save_failure_restores_both_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotenv_path = _installation(tmp_path)
    config_path = tmp_path / "helix.yaml"
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    original_config = config_path.read_bytes()
    original_dotenv = dotenv_path.read_bytes()
    original_atomic_write = dashboard_module._atomic_write
    call_count = 0

    def fail_second_write(
        path: Path,
        content: bytes,
        *,
        force_private: bool = False,
    ) -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OSError("simulated dotenv write failure")
        original_atomic_write(path, content, force_private=force_private)

    monkeypatch.setattr(
        dashboard_module,
        "_atomic_write",
        fail_second_write,
    )

    with pytest.raises(DashboardConfigurationError, match="restored"):
        service.configure(request)

    assert config_path.read_bytes() == original_config
    assert dotenv_path.read_bytes() == original_dotenv


@pytest.mark.integration
def test_invalid_request_does_not_echo_secret(tmp_path: Path) -> None:
    dotenv_path = _installation(tmp_path)
    service = DashboardService(dotenv_path, process_environment={})
    request = _configuration(service.state())
    request["credentials"] = {
        "dev": {"username": "user", "password": "secret-value", "extra": 1}
    }

    with pytest.raises(DashboardConfigurationError) as exc_info:
        service.configure(request)

    assert "secret-value" not in str(exc_info.value)


@pytest.mark.integration
def test_http_surface_is_local_english_and_csrf_protected(
    tmp_path: Path,
) -> None:
    service = DashboardService(
        _installation(tmp_path),
        process_environment={},
    )
    service._metadata_session = SimpleNamespace(  # type: ignore[assignment]
        list_forms=lambda environment, revision, refresh=False: (
            "Example:HelpDesk",
        ),
        list_fields=lambda environment, form, revision, refresh=False: (
            ArapiField(id=1, name="Request ID", datatype="CHAR"),
        ),
        list_sql_objects=lambda environment, revision, refresh=False: (
            (
                DatabaseObjectMetadata(
                    schema_name="public",
                    name="tickets",
                    kind=DatabaseObjectKind.TABLE,
                ),
            ),
            False,
        ),
        check_sql_access=lambda environment, revision, refresh=False: True,
        close=lambda: None,
    )
    server = DashboardHTTPServer(
        ("127.0.0.1", 0),
        service,
        token="test-token",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        html = response.read().decode()
        assert response.status == 200
        assert '<html lang="en">' in html
        assert "Helix MCP Gateway" in html
        assert "Configure access" in html
        assert "Configure access without editing YAML" not in html
        assert ">Access policy<" not in html
        assert "This policy is permanently assigned" not in html
        assert "Save changes" in html
        assert "Review changes before saving" in html
        assert "Write access" in html
        assert "Writes disabled" in html
        assert "Controlled writes enabled" in html
        assert "Controlled read and write" not in html
        assert "Maximum rows per request" in html
        assert "Read requests per minute" in html
        assert "Write requests per minute" in html
        assert "Gateway safeguards, not Helix API limits" in html
        assert "Form permissions" in html
        assert "Form reads are always enabled" in html
        assert "Forms in scope" in html
        assert "Readable fields" in html
        assert "Writable forms and fields" in html
        assert "SQL read permissions" in html
        assert "Enable reviewed SQL reads" in html
        assert "Enable form reads" not in html
        assert "Human approval for controlled writes" not in html
        assert "Require a write reason" not in html
        assert (
            "Controlled writes always require human approval and a reason"
            in html
        )
        assert "Form access scope" not in html
        assert "Form read scope" not in html
        assert "Controlled write scope" not in html
        assert "SQL read scope" not in html
        assert (
            html.count(
                '<button class="workspace-tab" type="button" role="tab"'
            )
            == 4
        )
        assert 'data-tab="dev"' in html
        assert 'data-tab="qa"' in html
        assert 'data-tab="prod"' in html
        assert 'data-tab="advanced"' in html
        assert 'id="tab-panel-advanced"' in html
        assert "Diagnostics" in html
        assert '<span class="metric-label">Server</span>' in html
        assert (
            '<span class="metric-label">Available environments</span>' in html
        )
        assert '<span class="metric-label">MCP client</span>' not in html
        assert (
            '<span class="metric-label">Dashboard service</span>' not in html
        )
        assert "Runtime connections" in html
        assert "Managed and running" in html
        assert "Running manually" in html
        assert "Automatic startup unavailable" in html
        assert "Stopped" in html
        assert "Dashboard service" in html
        assert "Managed and active" not in html
        assert "Running this session" not in html
        assert "Managed but stopped" not in html
        assert "OpenClaw" in html
        assert "Not connected" in html
        assert "status.textContent = 'Current'" not in html
        assert "status.textContent = 'Updated'" in html
        assert 'id="savebar" role="status" aria-live="polite">' in html
        assert '<span class="metric-label">Transport</span>' not in html
        assert "Check for updates" in html
        assert "The server is up to date." in html
        assert "Version ${release.latest_version} is available." in html
        assert "Unable to check for updates" in html
        assert "Check GitHub connectivity and try again." in html
        assert "Install update" in html
        assert "/api/update/check" in html
        assert "/api/update/install" in html
        assert "Search available forms" in html
        assert "Selected writable forms" in html
        assert "Creatable fields" in html
        assert "Updatable fields" in html
        assert "allow_all_writable_forms" in html
        assert "allow_all_creatable_fields" in html
        assert "allow_all_updatable_fields" in html
        assert "allow_all_creatable_fields_for_forms" in html
        assert "allow_all_updatable_fields_for_forms" in html
        assert "data-field-allow-all" in html
        assert "All non-sensitive" in html
        assert "Broad write scopes" in html
        assert "/api/catalog/forms" in html
        assert "/api/catalog/fields" in html
        assert "/api/catalog/sql-objects" in html
        assert "/api/capabilities/sql" in html
        assert "Checking administrator access" in html
        assert "Retry" in html
        assert "Policy overview" not in html
        assert "Installation checks" not in html
        assert "Sensitive field protection" not in html
        assert "Exact sensitive field names" not in html
        assert "Sensitive name markers" not in html
        assert "Manual entry fallback" not in html
        assert "Manual JSON fallback" not in html
        assert 'class="manual-editor"' not in html
        assert "test-token" in html
        assert "__DASHBOARD_TOKEN__" not in html
        assert "__CSP_NONCE__" not in html
        assert response.getheader("Cache-Control") == "no-store"
        content_security_policy = response.getheader("Content-Security-Policy")
        assert "frame-ancestors 'none'" in content_security_policy
        assert "'unsafe-inline'" not in content_security_policy
        nonce = content_security_policy.split("script-src 'nonce-", 1)[
            1
        ].split("'", 1)[0]
        assert f'<style nonce="{nonce}">' in html
        assert f'<script nonce="{nonce}">' in html

        connection.request(
            "GET",
            "/api/state",
            headers={"Host": "127.0.0.1:not-a-port"},
        )
        response = connection.getresponse()
        assert response.status == 403
        assert json.loads(response.read())["error"] == "invalid request host"

        connection.request("GET", "/api/identity")
        response = connection.getresponse()
        identity = json.loads(response.read())
        assert response.status == 200
        assert identity["product"] == "helix-mcp-gateway"
        assert identity["process_id"] == os.getpid()
        assert len(identity["installation_id"]) == 64

        connection.request("GET", "/api/health")
        response = connection.getresponse()
        health = json.loads(response.read())
        assert response.status == 200
        assert health["status"] == "ok"
        assert health["server_version"]
        assert len(health["workspace_id"]) == 16

        connection.request("GET", "/api/state")
        response = connection.getresponse()
        state = json.loads(response.read())
        assert response.status == 200

        connection.request(
            "POST",
            "/api/local/folders",
            body=json.dumps({"path": str(tmp_path)}),
            headers={
                "Content-Type": "application/json",
                "X-Helix-Dashboard-Token": "test-token",
            },
        )
        response = connection.getresponse()
        folder = json.loads(response.read())
        assert response.status == 200
        assert folder["path"] == str(tmp_path)
        assert any(item["name"] == "helix.yaml" for item in folder["items"])

        connection.request(
            "POST",
            "/api/catalog/forms",
            body=json.dumps({"environment": "dev", "limit": 10}),
            headers={
                "Content-Type": "application/json",
                "X-Helix-Dashboard-Token": "test-token",
            },
        )
        response = connection.getresponse()
        catalog = json.loads(response.read())
        assert response.status == 200
        assert catalog["items"] == [{"name": "Example:HelpDesk"}]

        connection.request(
            "POST",
            "/api/catalog/sql-objects",
            body=json.dumps({"environment": "dev", "limit": 10}),
            headers={
                "Content-Type": "application/json",
                "X-Helix-Dashboard-Token": "test-token",
            },
        )
        response = connection.getresponse()
        sql_catalog = json.loads(response.read())
        assert response.status == 200
        assert sql_catalog["items"] == [
            {
                "schema": "public",
                "name": "tickets",
                "qualified_name": "public.tickets",
                "kind": "table",
            }
        ]

        connection.request(
            "POST",
            "/api/capabilities/sql",
            body=json.dumps({"environment": "dev"}),
            headers={
                "Content-Type": "application/json",
                "X-Helix-Dashboard-Token": "test-token",
            },
        )
        response = connection.getresponse()
        capability = json.loads(response.read())
        assert response.status == 200
        assert capability == {
            "environment": "dev",
            "status": "available",
        }

        connection.request(
            "POST",
            "/api/configuration",
            body=json.dumps(_configuration(state)),
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        assert response.status == 403
        assert json.loads(response.read())["error"] == (
            "invalid dashboard token"
        )

        connection.request(
            "POST",
            "/api/configuration",
            body=json.dumps(_configuration(state)),
            headers={
                "Content-Type": "application/json",
                "X-Helix-Dashboard-Token": "test-token",
                "Origin": "https://example.test",
            },
        )
        response = connection.getresponse()
        assert response.status == 403
        assert json.loads(response.read())["error"] == (
            "invalid request origin"
        )
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.integration
def test_dashboard_session_renewal_requires_same_origin_request(
    tmp_path: Path,
) -> None:
    service = DashboardService(_installation(tmp_path), process_environment={})
    server = DashboardHTTPServer(("127.0.0.1", 0), service, "fresh-token")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = http.client.HTTPConnection(
        "127.0.0.1", server.server_port, timeout=5
    )
    dispatched = []
    service.configure = lambda payload: dispatched.append(payload) or {}  # type: ignore[method-assign]
    try:
        for headers in (
            {},
            {"X-Helix-Dashboard-Reconnect": "0"},
            {
                "X-Helix-Dashboard-Reconnect": "1",
                "Origin": "https://untrusted.example",
            },
            {
                "X-Helix-Dashboard-Reconnect": "1",
                "Host": "untrusted.example",
            },
        ):
            connection.request("GET", "/api/session", headers=headers)
            response = connection.getresponse()
            assert response.status == 403
            assert b"fresh-token" not in response.read()
            assert response.getheader("Access-Control-Allow-Origin") is None

        connection.request(
            "POST",
            "/api/configuration",
            body="{}",
            headers={
                "Content-Type": "application/json",
                "X-Helix-Dashboard-Token": "old-token",
            },
        )
        response = connection.getresponse()
        assert response.status == 403
        assert (
            json.loads(response.read())["error_code"]
            == "DASHBOARD_TOKEN_INVALID"
        )
        assert dispatched == []

        connection.request(
            "GET",
            "/api/session",
            headers={
                "X-Helix-Dashboard-Reconnect": "1",
                "Origin": f"http://127.0.0.1:{server.server_port}",
            },
        )
        response = connection.getresponse()
        assert response.status == 200
        assert response.getheader("Cache-Control") == "no-store"
        assert response.getheader("Access-Control-Allow-Origin") is None
        session = json.loads(response.read())
        assert session == {**service.identity(), "token": "fresh-token"}
        connection.request(
            "POST",
            "/api/configuration",
            body="{}",
            headers={
                "Content-Type": "application/json",
                "X-Helix-Dashboard-Token": session["token"],
            },
        )
        response = connection.getresponse()
        assert response.status == 200
        response.read()
        assert dispatched == [{}]
    finally:
        connection.close()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


class FakeDashboardProcess:
    pid = 8_765

    def __init__(self) -> None:
        self.waited = threading.Event()
        self.returncode: int | None = None
        self.terminated = False

    def wait(self) -> int:
        self.waited.set()
        return 0

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True


@pytest.mark.integration
@pytest.mark.parametrize("worker_pid", [8_765, 9_876])
def test_dashboard_launcher_detaches_and_waits_for_readiness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    worker_pid: int,
) -> None:
    dotenv_path = _installation(tmp_path)
    captured: dict[str, object] = {}
    fake_process = FakeDashboardProcess()

    def fake_popen(
        command: list[str], **kwargs: object
    ) -> FakeDashboardProcess:
        captured["command"] = command
        captured["kwargs"] = kwargs
        return fake_process

    launcher = DashboardProcessLauncher(
        dotenv_path=dotenv_path,
        errors_path=tmp_path / "state/errors",
        python_executable="/runtime/python",
        port=8_877,
    )

    def probe():
        if "kwargs" not in captured:
            return None
        env = captured["kwargs"]["env"]
        return dashboard_module._DashboardIdentity(
            worker_pid, env[dashboard_module._DASHBOARD_LAUNCH_ENV]
        )

    opened: list[str] = []
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(launcher, "_probe_identity", probe)
    monkeypatch.setattr(
        dashboard_module.webbrowser,
        "open",
        lambda url: opened.append(url),
    )

    process = launcher.start()

    assert process.to_dict() == {
        "pid": worker_pid,
        "url": "http://127.0.0.1:8877/",
        "reused": False,
    }
    assert captured["command"] == [
        "/runtime/python",
        "-m",
        "helix_mcp.dashboard",
        "--dotenv",
        str(dotenv_path),
        "--port",
        "8877",
        "--no-browser",
    ]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["cwd"] == tmp_path
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["close_fds"] is True
    if os.name == "nt":
        assert kwargs["creationflags"]
    else:
        assert kwargs["start_new_session"] is True
    assert fake_process.waited.wait(timeout=1)
    assert opened == ["http://127.0.0.1:8877/"]
    assert "HELIX_DASHBOARD_TOKEN" not in kwargs["env"]
    assert (tmp_path / "state/errors/dashboard.log").is_file()


@pytest.mark.integration
def test_dashboard_launcher_reuses_the_same_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = DashboardProcessLauncher(
        dotenv_path=_installation(tmp_path),
        errors_path=tmp_path / "errors",
        port=8_877,
    )
    opened: list[str] = []
    monkeypatch.setattr(
        launcher,
        "_probe_identity",
        lambda: dashboard_module._DashboardIdentity(4_321, None),
    )
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("dashboard was launched twice"),
    )
    monkeypatch.setattr(
        dashboard_module.webbrowser,
        "open",
        lambda url: opened.append(url),
    )

    process = launcher.start()

    assert process.to_dict() == {
        "pid": 4_321,
        "url": "http://127.0.0.1:8877/",
        "reused": True,
    }
    assert opened == ["http://127.0.0.1:8877/"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("product", "other-service", "another local service"),
        ("installation_id", "another", "another Helix MCP installation"),
        ("process_id", True, "invalid process id"),
        ("process_id", 0, "invalid process id"),
        ("launch_id", "invalid", "invalid launch id"),
    ],
)
def test_launcher_rejects_foreign_or_invalid_identity(
    tmp_path, monkeypatch, field, value, error
):
    dotenv_path = _installation(tmp_path)
    service = DashboardService(dotenv_path)
    identity = {**service.identity(), field: value}
    monkeypatch.setattr(service, "identity", lambda: identity)
    server = DashboardHTTPServer(("127.0.0.1", 0), service, "test-token")
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    thread.start()
    try:
        launcher = DashboardProcessLauncher(
            dotenv_path=dotenv_path,
            errors_path=tmp_path / "errors",
            port=server.server_port,
        )
        with pytest.raises(DashboardLaunchError, match=error):
            launcher.start(open_browser=False)
        assert launcher._process is None
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.mark.integration
def test_dashboard_launcher_rejects_file_in_place_of_log_directory(
    tmp_path, monkeypatch
):
    errors_path = tmp_path / "errors"
    errors_path.write_text("unchanged", encoding="utf-8")
    launcher = DashboardProcessLauncher(
        dotenv_path=_installation(tmp_path), errors_path=errors_path
    )
    monkeypatch.setattr(launcher, "_probe_identity", lambda: None)
    with pytest.raises(DashboardLaunchError, match="not a regular directory"):
        launcher.start(open_browser=False)
    assert launcher._process is None
    assert errors_path.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.integration
@pytest.mark.parametrize(
    "outcome", ["slow", "exit", "timeout", "race", "foreign"]
)
def test_dashboard_launch_outcomes(tmp_path, monkeypatch, outcome):
    launcher = DashboardProcessLauncher(
        dotenv_path=_installation(tmp_path), errors_path=tmp_path / "errors"
    )
    child = FakeDashboardProcess()
    timeout = 15.0 if os.name == "nt" else 5.0
    now = 0.0
    launch_id = None

    def advance(delay):
        nonlocal now
        now += delay

    def spawn(*args, **kwargs):
        nonlocal launch_id
        launch_id = kwargs["env"][dashboard_module._DASHBOARD_LAUNCH_ENV]
        if outcome == "exit":
            child.returncode = 1
        if outcome == "race":
            child.returncode = dashboard_module._DASHBOARD_PORT_BUSY
        return child

    def probe():
        if launch_id is None:
            return None
        if outcome == "race" and now >= 1:
            # The competing launch wins even if its reported PID happens
            # to equal the PID the launcher saw.
            other = ("0" if launch_id[0] != "0" else "1") + launch_id[1:]
            return dashboard_module._DashboardIdentity(child.pid, other)
        if outcome == "foreign":
            raise DashboardLaunchError("another local service")
        if outcome == "slow" and now >= timeout - 1:
            return dashboard_module._DashboardIdentity(
                child.pid + 1, launch_id
            )
        return None

    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(launcher, "_probe_identity", probe)
    monkeypatch.setattr(
        dashboard_module,
        "time",
        SimpleNamespace(monotonic=lambda: now, sleep=advance),
    )
    if outcome in {"slow", "race"}:
        result = launcher.start(open_browser=False)
        assert result.reused is (outcome == "race")
    else:
        expected = {
            "exit": "stopped before becoming ready",
            "timeout": "did not become ready in time",
            "foreign": "another local service",
        }
        with pytest.raises(DashboardLaunchError, match=expected[outcome]):
            launcher.start(open_browser=False)
    assert child.terminated is (outcome in {"timeout", "foreign"})
    if outcome == "timeout":
        assert timeout <= now < timeout + 0.1
    elif outcome == "exit":
        assert now == 0


@pytest.mark.integration
@pytest.mark.parametrize(
    "concurrent", [False, True], ids=["sequential", "concurrent"]
)
def test_detached_dashboard_process_is_reused_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, concurrent: bool
) -> None:
    dotenv_path = _installation(tmp_path)
    monkeypatch.setenv(dashboard_module.DASHBOARD_MODE_ENV, "test")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]

    def launcher():
        return DashboardProcessLauncher(
            dotenv_path=dotenv_path,
            errors_path=tmp_path / "errors",
            port=port,
        )

    first, second = launcher(), launcher()
    try:
        if concurrent:
            # Both initial probes must observe the empty port before either
            # child starts. Let the OS choose the winning process.
            barrier = threading.Barrier(2)
            original = DashboardProcessLauncher._probe_identity

            def synchronized_probe(self):
                identity = original(self)
                if self._process is None:
                    assert identity is None
                    barrier.wait(timeout=5)
                return identity

            monkeypatch.setattr(
                DashboardProcessLauncher, "_probe_identity", synchronized_probe
            )
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(
                    pool.map(
                        lambda item: item.start(open_browser=False),
                        (first, second),
                    )
                )
            started, reused = sorted(results, key=lambda item: item.reused)
            assert first._process is not None and second._process is not None
            winner, loser = (
                (second, first) if results[0].reused else (first, second)
            )
            assert (
                loser._process.wait(timeout=5)
                == dashboard_module._DASHBOARD_PORT_BUSY
            )
            assert winner._process.poll() is None
            identity = winner._probe_identity()
            assert identity is not None and identity.pid == started.pid
        else:
            started = first.start(open_browser=False)
            reused = second.start(open_browser=False)
            assert second._process is None

        assert started.reused is False
        assert reused.reused is True
        assert reused.pid == started.pid
        assert reused.url == started.url
    finally:
        # Never signal a PID received over HTTP.
        for item in (first, second):
            process = item._process
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)
        # On Windows the redirector can exit just before the worker.
        deadline = time.monotonic() + 5
        while True:
            with socket.socket() as check:
                check.settimeout(0.25)
                if check.connect_ex(("127.0.0.1", port)) != 0:
                    break
            if time.monotonic() >= deadline:
                pytest.fail("the test dashboard is still listening")
            time.sleep(0.05)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("active", "active"),
        ("inactive", "inactive"),
        ("unexpected", "unknown"),
        (None, "unknown"),
        ("offline", "unknown"),
    ],
)
def test_dashboard_queries_the_configured_bridge_for_cmdb_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header, expected
) -> None:
    dotenv = _installation(tmp_path)
    service = DashboardService(dotenv, process_environment={})

    async def probe(url, token):
        assert str(url).startswith("http://127.0.0.1:")
        assert token
        if header == "offline":
            return None
        headers = {"X-Helix-CMDB-Support": header} if header else {}
        return httpx.Response(200, json={"status": "ok"}, headers=headers)

    monkeypatch.setattr(dashboard_module, "probe_bridge_health", probe)
    assert service.bridge_cmdb_support() == "unknown"
    key = tmp_path / "key"
    key.write_bytes(b"x" * 32)
    key.chmod(0o600)
    with dotenv.open("a") as stream:
        stream.write(f"HELIX_WRITE_PLAN_DB_PATH={tmp_path / 'plans.db'}\n")
        stream.write(f"HELIX_WRITE_PLAN_KEY_PATH={key}\n")
    assert service.bridge_cmdb_support() == expected
