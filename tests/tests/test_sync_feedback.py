"""Offline unit tests for Kitsu sync feedback across processor and server."""

import importlib.util
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import ayon_api
import gazu
import pytest

from processor.processor import KitsuProcessor, KitsuSettingsError

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_coro(coro):
    """Drive a pure coroutine without creating an OS event-loop socketpair."""
    try:
        while True:
            coro.send(None)
    except StopIteration as stop:
        return stop.value


class _FakeHttpResponse:
    """Minimal HTTP response object resembling ayon_api RestApiResponse."""

    def __init__(
        self,
        status_code: int = 200,
        detail: str = "",
        raise_exc: Exception | None = None,
    ):
        self.status_code = status_code
        self.detail = detail
        self.text = detail
        self._raise_exc = raise_exc

    def raise_for_status(self) -> None:
        if self._raise_exc is not None:
            raise self._raise_exc


class _RecordingAyonClient:
    """In-memory AYON client recording event dispatch and updates."""

    def __init__(self):
        self.source_events: dict[str, dict[str, Any]] = {}
        self.events: dict[str, dict[str, Any]] = {}
        self._counter = 0

    def add_sync_request(
        self, project_name: str, kitsu_project_id: str
    ) -> str:
        self._counter += 1
        req_id = f"req-{self._counter}"
        self.source_events[req_id] = {
            "id": req_id,
            "topic": "kitsu.sync_request",
            "project": project_name,
            "summary": {"kitsuProjectId": kitsu_project_id},
        }
        return req_id

    def enroll_event_job(
        self,
        source_topic: str,
        target_topic: str,
        sender: str,
        **_kwargs: Any,
    ) -> dict[str, Any] | None:
        for req_id, src in self.source_events.items():
            if src["topic"] != source_topic:
                continue
            already = any(
                ev.get("dependsOn") == req_id
                for ev in self.events.values()
            )
            if already:
                continue
            self._counter += 1
            job_id = f"job-{self._counter}"
            job = {
                "id": job_id,
                "dependsOn": req_id,
                "topic": target_topic,
                "sender": sender,
                "status": "pending",
                "description": "",
                "payload": {},
                "project": src["project"],
            }
            self.events[job_id] = job
            return dict(job)
        return None

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        if event_id in self.source_events:
            return dict(self.source_events[event_id])
        if event_id in self.events:
            return dict(self.events[event_id])
        return None

    def dispatch_event(
        self,
        topic: str,
        *,
        sender: str | None = None,
        project_name: str | None = None,
        description: str | None = None,
        payload: dict[str, Any] | None = None,
        finished: bool = True,
        **_kwargs: Any,
    ) -> SimpleNamespace:
        self._counter += 1
        ev_id = f"ev-{self._counter}"
        self.events[ev_id] = {
            "id": ev_id,
            "topic": topic,
            "sender": sender,
            "project": project_name,
            "description": description or "",
            "payload": dict(payload or {}),
            "status": "finished" if finished else "pending",
        }
        return SimpleNamespace(data={"id": ev_id})

    def update_event(
        self,
        event_id: str,
        *,
        sender: str | None = None,
        project_name: str | None = None,
        status: str | None = None,
        description: str | None = None,
        payload: dict[str, Any] | None = None,
        **_kwargs: Any,
    ) -> None:
        ev = self.events[event_id]
        if sender is not None:
            ev["sender"] = sender
        if project_name is not None:
            ev["project"] = project_name
        if status is not None:
            ev["status"] = status
        if description is not None:
            ev["description"] = description
        if payload is not None:
            ev["payload"] = dict(payload)


def _make_processor(client: _RecordingAyonClient) -> KitsuProcessor:
    """Create a bare KitsuProcessor instance wired to a recording client."""
    proc = object.__new__(KitsuProcessor)
    proc.ayon_api = client
    proc.entrypoint = "/addons/kitsu/1.2.4"
    proc.pairing_list = {"kitsu-p1": "proj1"}
    proc.kitsu_login_email = "bot@studio.example"
    proc.kitsu_login_password = "super-secret-password"
    proc.outbound = None
    return proc


# ---------------------------------------------------------------------------
# Manual full sync event payload & redaction
# ---------------------------------------------------------------------------


def test_poll_sync_request_failure_records_error_payload_and_redacts(
    monkeypatch,
):
    """Failed kitsu.sync records sanitized error message and traceback."""
    client = _RecordingAyonClient()
    proc = _make_processor(client)
    req_id = client.add_sync_request("proj1", "kitsu-p1")

    def failing_full_sync(_parent, _kitsu_id, _proj):
        raise RuntimeError(
            "Kitsu auth failed for bot@studio.example / super-secret-password"
        )

    monkeypatch.setattr(
        "processor.processor.project_full_sync", failing_full_sync
    )

    assert proc._poll_sync_request_once() is True

    sync_jobs = [
        ev for ev in client.events.values() if ev["topic"] == "kitsu.sync"
    ]
    assert len(sync_jobs) == 1
    job = sync_jobs[0]
    assert job["dependsOn"] == req_id
    assert job["status"] == "failed"
    assert job["description"].startswith("Sync failed:")
    assert "super-secret-password" not in job["description"]
    assert "bot@studio.example" not in job["description"]
    assert "error" in job["payload"]
    assert "message" in job["payload"]
    assert "super-secret-password" not in job["payload"]["error"]
    assert "super-secret-password" not in job["payload"]["message"]
    assert "Traceback" in job["payload"]["message"]


def test_poll_sync_request_success_clears_payload(monkeypatch):
    """Successful kitsu.sync sets status=finished and clears stale payload."""
    client = _RecordingAyonClient()
    proc = _make_processor(client)
    client.add_sync_request("proj1", "kitsu-p1")

    monkeypatch.setattr(
        "processor.processor.project_full_sync", lambda *_a, **_k: None
    )

    assert proc._poll_sync_request_once() is True

    sync_jobs = [
        ev for ev in client.events.values() if ev["topic"] == "kitsu.sync"
    ]
    assert len(sync_jobs) == 1
    assert sync_jobs[0]["status"] == "finished"
    assert sync_jobs[0]["description"] == "Kitsu sync finished"
    assert "error" not in sync_jobs[0]["payload"]
    assert "message" not in sync_jobs[0]["payload"]
    assert isinstance(sync_jobs[0]["payload"].get("started_at"), str)


def test_sync_job_heartbeat_refreshes_and_stops_before_completion(
    monkeypatch,
):
    """Long-running syncs emit in_progress heartbeats that stop on exit."""
    import time as _time

    updates = []

    class _HeartbeatClient(_RecordingAyonClient):
        def update_event(self, event_id, **kwargs):
            updates.append(
                (event_id, kwargs.get("status"), kwargs.get("payload"))
            )
            return super().update_event(event_id, **kwargs)

    client = _HeartbeatClient()
    proc = _make_processor(client)
    client.add_sync_request("proj1", "kitsu-p1")
    monkeypatch.setattr(
        "processor.processor.SYNC_HEARTBEAT_INTERVAL", 0.02
    )

    def _slow_sync(*_a, **_k):
        _time.sleep(0.08)

    monkeypatch.setattr("processor.processor.project_full_sync", _slow_sync)

    assert proc._poll_sync_request_once() is True
    in_progress_updates = [u for u in updates if u[1] == "in_progress"]
    assert len(in_progress_updates) >= 2
    assert updates[-1][1] == "finished"
    started_at = updates[-1][2]["started_at"]
    assert all(u[2]["started_at"] == started_at for u in in_progress_updates)


# ---------------------------------------------------------------------------
# Inbound Socket.IO error reporting
# ---------------------------------------------------------------------------


def test_run_inbound_handler_records_failed_event_on_exception():
    """Uncaught inbound exception creates a failed kitsu.inbound_sync event."""
    client = _RecordingAyonClient()
    proc = _make_processor(client)

    def broken_handler(_proc, _data):
        raise ValueError("Shot missing parent with super-secret-password")

    result = proc._run_inbound_handler(
        "shot:update",
        broken_handler,
        {"project_id": "kitsu-p1", "shot_id": "s-1"},
    )
    assert result is None

    inbound_events = [
        ev
        for ev in client.events.values()
        if ev["topic"] == "kitsu.inbound_sync"
    ]
    assert len(inbound_events) == 1
    ev = inbound_events[0]
    assert ev["status"] == "failed"
    assert ev["project"] == "proj1"
    assert "Inbound shot:update failed:" in ev["description"]
    assert "super-secret-password" not in ev["description"]
    assert ev["payload"]["event"] == "shot:update"
    assert "super-secret-password" not in ev["payload"]["error"]
    assert "Traceback" in ev["payload"]["message"]


def test_run_inbound_handler_records_failed_event_on_http_error():
    """HTTP >= 400 response from /push records a failed kitsu.inbound_sync."""
    client = _RecordingAyonClient()
    proc = _make_processor(client)

    def http_500_handler(_proc, _data):
        return _FakeHttpResponse(500, detail="DB error")

    result = proc._run_inbound_handler(
        "task:update",
        http_500_handler,
        {"project_id": "kitsu-p1", "task_id": "t-1"},
    )
    assert result is None

    inbound_events = [
        ev
        for ev in client.events.values()
        if ev["topic"] == "kitsu.inbound_sync"
    ]
    assert len(inbound_events) == 1
    assert inbound_events[0]["status"] == "failed"
    assert "HTTP 500: DB error" in inbound_events[0]["description"]


def test_run_inbound_handler_success_does_not_emit_error_event():
    """Successful inbound handler returns response and emits no error event."""
    client = _RecordingAyonClient()
    proc = _make_processor(client)

    ok_resp = _FakeHttpResponse(200)
    result = proc._run_inbound_handler(
        "asset:update",
        lambda _p, _d: ok_resp,
        {"project_id": "kitsu-p1", "asset_id": "a-1"},
    )
    assert result is ok_resp
    assert not [
        ev
        for ev in client.events.values()
        if ev["topic"] == "kitsu.inbound_sync"
    ]


# ---------------------------------------------------------------------------
# Service-level log.error reporting
# ---------------------------------------------------------------------------


def test_dispatch_service_error_emits_redacted_log_error():
    """_dispatch_service_error records log.error with redacted secrets."""
    client = _RecordingAyonClient()
    proc = _make_processor(client)

    proc._dispatch_service_error(
        "Login failed for bot@studio.example with super-secret-password",
        traceback_text="Traceback: super-secret-password",
        project_name="proj1",
    )

    log_errors = [
        ev for ev in client.events.values() if ev["topic"] == "log.error"
    ]
    assert len(log_errors) == 1
    ev = log_errors[0]
    assert ev["project"] == "proj1"
    assert ev["description"] == "Kitsu processor error"
    assert "super-secret-password" not in ev["payload"]["message"]
    assert "bot@studio.example" not in ev["payload"]["message"]
    assert "super-secret-password" not in ev["payload"]["traceback"]


def test_read_kitsu_secret_reports_http_errors():
    """HTTP 404/403 from get_secret dispatches log.error and raises."""
    from processor.processor import KitsuSettingsError

    client = _RecordingAyonClient()

    def failing_get_secret(name: str):
        raise RuntimeError(f"404 Not Found: secret {name}")

    client.get_secret = failing_get_secret
    proc = _make_processor(client)

    with pytest.raises(KitsuSettingsError, match="kitsu_pwd_secret"):
        proc._read_kitsu_secret("kitsu_pwd_secret", "password")

    log_errors = [
        ev for ev in client.events.values() if ev["topic"] == "log.error"
    ]
    assert len(log_errors) == 1
    assert "kitsu_pwd_secret" in log_errors[0]["payload"]["message"]


def test_startup_full_sync_records_kitsu_sync_status(monkeypatch):
    """Startup full sync writes kitsu.sync finished/failed status."""
    client = _RecordingAyonClient()
    proc = _make_processor(client)

    # 1. Success path
    monkeypatch.setattr(
        "processor.processor.project_full_sync", lambda *_a, **_k: None
    )
    assert proc._run_startup_full_sync("kitsu-p1", "proj1") is True
    sync_events = [
        ev for ev in client.events.values() if ev["topic"] == "kitsu.sync"
    ]
    assert len(sync_events) == 1
    assert sync_events[0]["status"] == "finished"
    assert sync_events[0]["project"] == "proj1"

    # 2. Failure path
    def boom(*_a, **_k):
        raise RuntimeError("Push 500 with super-secret-password")

    monkeypatch.setattr("processor.processor.project_full_sync", boom)
    assert proc._run_startup_full_sync("kitsu-p1", "proj1") is False
    sync_events = [
        ev for ev in client.events.values() if ev["topic"] == "kitsu.sync"
    ]
    assert len(sync_events) == 2
    assert sync_events[1]["status"] == "failed"
    assert "super-secret-password" not in sync_events[1]["description"]
    assert "super-secret-password" not in sync_events[1]["payload"]["error"]


def test_inbound_handler_preserves_resolved_project_for_older_zou():
    """Resolved project_id on task:update without project_id is recorded."""
    client = _RecordingAyonClient()
    proc = _make_processor(client)

    original_data = {"task_id": "t-legacy"}

    def legacy_task_handler(_proc, event_data):
        # Simulate create_or_update_task resolving project_id from gazu
        event_data["project_id"] = "kitsu-p1"
        return _FakeHttpResponse(500, detail="Validation failed")

    assert (
        proc._run_inbound_handler(
            "task:update", legacy_task_handler, original_data
        )
        is None
    )
    # Caller's original dict is not mutated
    assert "project_id" not in original_data

    inbound_events = [
        ev
        for ev in client.events.values()
        if ev["topic"] == "kitsu.inbound_sync"
    ]
    assert len(inbound_events) == 1
    assert inbound_events[0]["project"] == "proj1"
    assert inbound_events[0]["status"] == "failed"


# ---------------------------------------------------------------------------
# Server endpoints helpers: init_pairing.sync_request & sync_status
# ---------------------------------------------------------------------------


def _install_ayon_server_stubs(monkeypatch, fake_postgres, fake_events):
    """Install minimal ayon_server stubs so server modules load offline."""

    class _BaseModel:
        def __init__(self, **kwargs):
            for k, v in kwargs.items():
                setattr(self, k, v)

        def dict(self, by_alias: bool = False):
            return dict(self.__dict__)

    class _BadRequestException(Exception):
        pass

    class _ConflictException(Exception):
        pass

    ayon_server_mod = types.ModuleType("ayon_server")
    entities_mod = types.ModuleType("ayon_server.entities")
    entities_mod.UserEntity = SimpleNamespace

    events_mod = types.ModuleType("ayon_server.events")
    events_mod.dispatch_event = fake_events["dispatch_event"]
    events_mod.update_event = fake_events["update_event"]

    exceptions_mod = types.ModuleType("ayon_server.exceptions")
    exceptions_mod.BadRequestException = _BadRequestException
    exceptions_mod.ConflictException = _ConflictException

    helpers_mod = types.ModuleType("ayon_server.helpers")
    deploy_mod = types.ModuleType("ayon_server.helpers.deploy_project")
    deploy_mod.create_project_from_anatomy = fake_events.get(
        "create_project_from_anatomy"
    )

    lib_mod = types.ModuleType("ayon_server.lib")
    pg_mod = types.ModuleType("ayon_server.lib.postgres")
    pg_mod.Postgres = fake_postgres

    types_mod = types.ModuleType("ayon_server.types")
    types_mod.PROJECT_CODE_REGEX = ".*"
    types_mod.PROJECT_NAME_REGEX = ".*"
    types_mod.Field = lambda default=None, **_kw: default
    types_mod.OPModel = _BaseModel

    for name, mod in {
        "ayon_server": ayon_server_mod,
        "ayon_server.entities": entities_mod,
        "ayon_server.events": events_mod,
        "ayon_server.exceptions": exceptions_mod,
        "ayon_server.helpers": helpers_mod,
        "ayon_server.helpers.deploy_project": deploy_mod,
        "ayon_server.lib": lib_mod,
        "ayon_server.lib.postgres": pg_mod,
        "ayon_server.types": types_mod,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    return _BadRequestException


def _load_server_module(monkeypatch, module_name: str, file_path: Path):
    """Load a server/kitsu module under a clean fake package namespace."""
    pkg_name = "_test_kitsu_srv"
    pkg_mod = types.ModuleType(pkg_name)
    pkg_mod.__path__ = [str(file_path.parent)]
    monkeypatch.setitem(sys.modules, pkg_name, pkg_mod)

    # Stub sibling .anatomy used by init_pairing.py
    anatomy_mod = types.ModuleType(f"{pkg_name}.anatomy")
    anatomy_mod.get_kitsu_project_anatomy = None
    monkeypatch.setitem(sys.modules, f"{pkg_name}.anatomy", anatomy_mod)

    full_name = f"{pkg_name}.{module_name}"
    spec = importlib.util.spec_from_file_location(full_name, file_path)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, full_name, mod)
    spec.loader.exec_module(mod)
    return mod


def test_server_sync_request_returns_event_ids_and_validates_pairing(
    monkeypatch,
):
    """sync_request rejects unpaired projects and returns event IDs."""
    dispatched = []
    updated = []

    class FakePostgres:
        mode = "unpaired"

        @classmethod
        async def iterate(cls, _query, *_args):
            if cls.mode == "unpaired":
                return
            yield {"kitsu_project_id": "kitsu-123"}

        @classmethod
        async def fetch(cls, query, *_args):
            if "SELECT id FROM events" in query:
                if cls.mode == "existing":
                    return [("req-ev-1",)]
                return []
            if "UPDATE events SET" in query:
                return [("sync-ev-1",)]
            return []

    async def fake_dispatch(topic, **kwargs):
        dispatched.append((topic, kwargs))
        return "new-req-ev-9"

    async def fake_update(event_id, **kwargs):
        updated.append((event_id, kwargs))

    bad_req_cls = _install_ayon_server_stubs(
        monkeypatch,
        FakePostgres,
        {"dispatch_event": fake_dispatch, "update_event": fake_update},
    )
    mod = _load_server_module(
        monkeypatch,
        "init_pairing",
        REPO_ROOT / "server" / "kitsu" / "init_pairing.py",
    )
    user = SimpleNamespace(name="admin")

    # 1. Unpaired project raises BadRequestException
    FakePostgres.mode = "unpaired"
    with pytest.raises(bad_req_cls, match="not paired"):
        _run_coro(mod.sync_request("unpaired_proj", user))

    # 2. First sync dispatches new kitsu.sync_request and returns event_id
    FakePostgres.mode = "new"
    res_new = _run_coro(mod.sync_request("paired_proj", user))
    assert res_new.event_id == "new-req-ev-9"
    assert res_new.sync_event_id is None
    assert res_new.status == "pending"
    assert dispatched[0][0] == "kitsu.sync_request"

    # 3. Repeat sync restarts existing kitsu.sync and returns sync_event_id
    FakePostgres.mode = "existing"
    res_restart = _run_coro(mod.sync_request("paired_proj", user))
    assert res_restart.event_id == "req-ev-1"
    assert res_restart.sync_event_id == "sync-ev-1"
    assert res_restart.status == "restarted"
    assert updated[0][0] == "req-ev-1"


def test_server_get_sync_status_aggregates_project_and_service_state(
    monkeypatch,
):
    """get_sync_status handles retries, expiry, startup precedence, health."""
    now = datetime.now(timezone.utc)
    stale_req = now - timedelta(days=4)
    stale_hb = now - timedelta(minutes=10)
    fresh_hb = now - timedelta(seconds=30)

    class FakePostgres:
        service_rows = [{"is_running": True, "last_seen": stale_hb}]

        @classmethod
        async def fetch(cls, query, *_args):
            if "FROM projects" in query:
                return [
                    {"name": "proj_a", "kitsu_project_id": "kp-a"},
                    {"name": "proj_b", "kitsu_project_id": "kp-b"},
                    {"name": "proj_c", "kitsu_project_id": "kp-c"},
                    {"name": "proj_d", "kitsu_project_id": "kp-d"},
                    {"name": "proj_e", "kitsu_project_id": "kp-e"},
                ]
            if (
                "WHERE topic = 'kitsu.sync'" in query
                and "depends_on = ANY" in query
            ):
                return [
                    # proj_a: active retryable manual job with fresh request
                    {
                        "id": "ev-sync-a",
                        "topic": "kitsu.sync",
                        "project_name": "proj_a",
                        "depends_on": "ev-req-a",
                        "status": "failed",
                        "retries": 1,
                        "description": "Sync failed: timeout",
                        "payload": {"error": "Kitsu HTTP 504"},
                        "updated_at": now,
                    },
                    # proj_d: restarted child job whose parent request expired
                    {
                        "id": "ev-sync-d",
                        "topic": "kitsu.sync",
                        "project_name": "proj_d",
                        "depends_on": "ev-req-d",
                        "status": "restarted",
                        "retries": 0,
                        "description": "Sync queued",
                        "payload": {},
                        "updated_at": stale_req,
                    },
                    # proj_e: failed child job (retries=1) whose parent expired
                    {
                        "id": "ev-sync-e",
                        "topic": "kitsu.sync",
                        "project_name": "proj_e",
                        "depends_on": "ev-req-e",
                        "status": "failed",
                        "retries": 1,
                        "description": "Sync failed",
                        "payload": {"error": "Old transient error"},
                        "updated_at": stale_req,
                    },
                ]
            if "WHERE topic = 'kitsu.sync'" in query:
                return [
                    {
                        "id": "ev-sync-a",
                        "topic": "kitsu.sync",
                        "project_name": "proj_a",
                        "depends_on": "ev-req-a",
                        "status": "failed",
                        "retries": 1,
                        "description": "Sync failed: timeout",
                        "payload": {"error": "Kitsu HTTP 504"},
                        "updated_at": now,
                    },
                    # proj_b: newer startup sync MUST NOT mask unenrolled req
                    {
                        "id": "ev-startup-b",
                        "topic": "kitsu.sync",
                        "project_name": "proj_b",
                        "depends_on": None,
                        "status": "finished",
                        "retries": 0,
                        "description": "Kitsu startup sync finished",
                        "payload": {},
                        "updated_at": now + timedelta(seconds=10),
                    },
                    {
                        "id": "ev-sync-d",
                        "topic": "kitsu.sync",
                        "project_name": "proj_d",
                        "depends_on": "ev-req-d",
                        "status": "restarted",
                        "retries": 0,
                        "description": "Sync queued",
                        "payload": {},
                        "updated_at": stale_req,
                    },
                    {
                        "id": "ev-sync-e",
                        "topic": "kitsu.sync",
                        "project_name": "proj_e",
                        "depends_on": "ev-req-e",
                        "status": "failed",
                        "retries": 1,
                        "description": "Sync failed",
                        "payload": {"error": "Old transient error"},
                        "updated_at": stale_req,
                    },
                ]
            if "WHERE topic = 'kitsu.sync_request'" in query:
                return [
                    {
                        "id": "ev-req-a",
                        "topic": "kitsu.sync_request",
                        "project_name": "proj_a",
                        "status": "finished",
                        "description": "Sync request from Kitsu",
                        "payload": {},
                        "updated_at": now,
                    },
                    {
                        "id": "ev-req-b",
                        "topic": "kitsu.sync_request",
                        "project_name": "proj_b",
                        "status": "finished",
                        "description": "Sync request from Kitsu",
                        "payload": {},
                        "updated_at": now,
                    },
                    {
                        "id": "ev-req-c",
                        "topic": "kitsu.sync_request",
                        "project_name": "proj_c",
                        "status": "finished",
                        "description": "Sync request from Kitsu",
                        "payload": {},
                        "updated_at": stale_req,
                    },
                    {
                        "id": "ev-req-d",
                        "topic": "kitsu.sync_request",
                        "project_name": "proj_d",
                        "status": "finished",
                        "description": "Sync request from Kitsu",
                        "payload": {},
                        "updated_at": stale_req,
                    },
                    {
                        "id": "ev-req-e",
                        "topic": "kitsu.sync_request",
                        "project_name": "proj_e",
                        "status": "finished",
                        "description": "Sync request from Kitsu",
                        "payload": {},
                        "updated_at": stale_req,
                    },
                ]
            if "WHERE topic = 'kitsu.inbound_sync'" in query:
                return []
            if "FROM services" in query:
                return cls.service_rows
            if "WHERE topic = 'log.error'" in query:
                return [
                    {
                        "id": "ev-log-1",
                        "topic": "log.error",
                        "status": "finished",
                        "description": "Kitsu processor error",
                        "payload": {"message": "Kitsu login failed"},
                        "updated_at": now,
                    }
                ]
            return []

    async def _noop(*_a, **_k):
        return None

    _install_ayon_server_stubs(
        monkeypatch,
        FakePostgres,
        {"dispatch_event": _noop, "update_event": _noop},
    )
    mod = _load_server_module(
        monkeypatch,
        "sync_status",
        REPO_ROOT / "server" / "kitsu" / "sync_status.py",
    )

    class FakeAddon:
        name = "kitsu"

    # 1. Stale heartbeat -> processor_running is False
    result = _run_coro(mod.get_sync_status(FakeAddon()))
    assert result.processor_running is False
    assert result.last_service_error.error == "Kitsu login failed"

    proj_a = result.projects["proj_a"]
    assert proj_a.full_sync.status == "failed"
    assert proj_a.full_sync.retryable is True
    assert proj_a.full_sync.error == "Kitsu HTTP 504"

    # proj_b: unenrolled manual request stays pending despite newer startup
    proj_b = result.projects["proj_b"]
    assert proj_b.full_sync.status == "pending"
    assert "waiting for Kitsu processor" in proj_b.full_sync.description

    # proj_c: >3-day unenrolled request is expired (retryable via Sync now)
    proj_c = result.projects["proj_c"]
    assert proj_c.full_sync.status == "expired"
    assert proj_c.full_sync.retryable is False

    # proj_d: restarted child job whose parent expired -> expired/retryable
    proj_d = result.projects["proj_d"]
    assert proj_d.full_sync.status == "expired"
    assert proj_d.full_sync.retryable is False

    # proj_e: failed child job whose parent expired -> terminal failed
    proj_e = result.projects["proj_e"]
    assert proj_e.full_sync.status == "failed"
    assert proj_e.full_sync.retryable is False

    # 2. Fresh heartbeat -> processor_running is True
    FakePostgres.service_rows = [{"is_running": True, "last_seen": fresh_hb}]
    result_live = _run_coro(mod.get_sync_status(FakeAddon()))
    assert result_live.processor_running is True

    # 3. No managed service rows -> processor_running is None (unknown)
    FakePostgres.service_rows = []
    result_unmanaged = _run_coro(mod.get_sync_status(FakeAddon()))
    assert result_unmanaged.processor_running is None


def test_server_sync_status_endpoint_requires_manager(monkeypatch):
    """KitsuAddon.sync_status rejects non-manager users."""
    called = []

    class _ForbiddenException(Exception):
        pass

    class _InvalidSettingsException(Exception):
        pass

    class _BaseServerAddon:
        pass

    fastapi_mod = types.ModuleType("fastapi")
    fastapi_resp_mod = types.ModuleType("fastapi.responses")
    fastapi_resp_mod.JSONResponse = dict
    monkeypatch.setitem(sys.modules, "fastapi", fastapi_mod)
    monkeypatch.setitem(sys.modules, "fastapi.responses", fastapi_resp_mod)

    ayon_server_mod = types.ModuleType("ayon_server")
    addons_mod = types.ModuleType("ayon_server.addons")
    addons_mod.BaseServerAddon = _BaseServerAddon
    api_mod = types.ModuleType("ayon_server.api")
    deps_mod = types.ModuleType("ayon_server.api.dependencies")
    deps_mod.CurrentUser = SimpleNamespace
    exc_mod = types.ModuleType("ayon_server.exceptions")
    exc_mod.ForbiddenException = _ForbiddenException
    exc_mod.InvalidSettingsException = _InvalidSettingsException
    secrets_mod = types.ModuleType("ayon_server.secrets")
    secrets_mod.Secrets = SimpleNamespace

    for name, mod in {
        "ayon_server": ayon_server_mod,
        "ayon_server.addons": addons_mod,
        "ayon_server.api": api_mod,
        "ayon_server.api.dependencies": deps_mod,
        "ayon_server.exceptions": exc_mod,
        "ayon_server.secrets": secrets_mod,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    pkg_name = "_test_kitsu_addon_pkg"
    pkg_mod = types.ModuleType(pkg_name)
    pkg_mod.__path__ = [str(REPO_ROOT / "server")]
    monkeypatch.setitem(sys.modules, pkg_name, pkg_mod)

    kitsu_pkg = types.ModuleType(f"{pkg_name}.kitsu")
    kitsu_pkg.Kitsu = object
    kitsu_pkg.KitsuMock = object
    monkeypatch.setitem(sys.modules, f"{pkg_name}.kitsu", kitsu_pkg)

    init_pairing_mod = types.ModuleType(f"{pkg_name}.kitsu.init_pairing")
    init_pairing_mod.InitPairingRequest = object
    init_pairing_mod.SyncRequestResponseModel = object
    init_pairing_mod.init_pairing = None
    init_pairing_mod.sync_request = None
    monkeypatch.setitem(
        sys.modules, f"{pkg_name}.kitsu.init_pairing", init_pairing_mod
    )

    pairing_list_mod = types.ModuleType(f"{pkg_name}.kitsu.pairing_list")
    pairing_list_mod.PairingItemModel = object
    pairing_list_mod.get_pairing_list = None
    monkeypatch.setitem(
        sys.modules, f"{pkg_name}.kitsu.pairing_list", pairing_list_mod
    )

    async def fake_get_sync_status(_addon):
        called.append(True)
        return {"ok": True}

    sync_status_mod = types.ModuleType(f"{pkg_name}.kitsu.sync_status")
    sync_status_mod.SyncStatusResponseModel = object
    sync_status_mod.get_sync_status = fake_get_sync_status
    monkeypatch.setitem(
        sys.modules, f"{pkg_name}.kitsu.sync_status", sync_status_mod
    )

    user_list_mod = types.ModuleType(f"{pkg_name}.kitsu.user_list")
    user_list_mod.get_user_sync_list = None
    monkeypatch.setitem(
        sys.modules, f"{pkg_name}.kitsu.user_list", user_list_mod
    )

    push_mod = types.ModuleType(f"{pkg_name}.kitsu.push")
    push_mod.PushEntitiesRequestModel = object
    push_mod.RemoveEntitiesRequestModel = object
    push_mod.push_entities = None
    push_mod.remove_entities = None
    monkeypatch.setitem(sys.modules, f"{pkg_name}.kitsu.push", push_mod)

    settings_mod = types.ModuleType(f"{pkg_name}.settings")
    settings_mod.KitsuSettings = object
    settings_mod.DEFAULT_VALUES = {}
    settings_mod.convert_settings_overrides = None
    monkeypatch.setitem(sys.modules, f"{pkg_name}.settings", settings_mod)

    spec = importlib.util.spec_from_file_location(
        f"{pkg_name}.__init__", REPO_ROOT / "server" / "__init__.py"
    )
    addon_mod = importlib.util.module_from_spec(spec)
    addon_mod.__package__ = pkg_name
    monkeypatch.setitem(sys.modules, f"{pkg_name}.__init__", addon_mod)
    spec.loader.exec_module(addon_mod)

    addon = addon_mod.KitsuAddon()
    artist = SimpleNamespace(is_manager=False)
    manager = SimpleNamespace(is_manager=True)

    with pytest.raises(_ForbiddenException, match="Only managers"):
        _run_coro(addon.sync_status(artist))
    assert called == []

    res = _run_coro(addon.sync_status(manager))
    assert res == {"ok": True}
    assert called == [True]


def test_sync_status_expires_abandoned_jobs_without_unlocking_active_ones(
    monkeypatch,
):
    """Stale jobs expire; actively running jobs stay active."""
    now = datetime.now(timezone.utc)
    abandoned_ts = now - timedelta(hours=2)
    running_ts = now - timedelta(minutes=5)
    expired_req_ts = now - timedelta(days=4)

    class FakePostgres:
        @classmethod
        async def fetch(cls, query, *_args):
            if "FROM projects" in query:
                return [
                    {"name": "proj_abandoned", "kitsu_project_id": "kp-1"},
                    {"name": "proj_running", "kitsu_project_id": "kp-2"},
                    {"name": "proj_finished", "kitsu_project_id": "kp-3"},
                ]
            if (
                "WHERE topic = 'kitsu.sync'" in query
                and "depends_on = ANY" in query
            ):
                return [
                    {
                        "id": "ev-sync-abandoned",
                        "topic": "kitsu.sync",
                        "project_name": "proj_abandoned",
                        "depends_on": "ev-req-abandoned",
                        "status": "in_progress",
                        "retries": 0,
                        "description": "Syncing Kitsu to Ayon",
                        "payload": {},
                        "created_at": abandoned_ts,
                        "updated_at": abandoned_ts,
                    },
                    {
                        "id": "ev-sync-running",
                        "topic": "kitsu.sync",
                        "project_name": "proj_running",
                        "depends_on": "ev-req-running",
                        "status": "in_progress",
                        "retries": 0,
                        "description": "Syncing Kitsu to Ayon",
                        "payload": {},
                        "created_at": running_ts,
                        "updated_at": running_ts,
                    },
                ]
            if "WHERE topic = 'kitsu.sync'" in query:
                return [
                    {
                        "id": "ev-sync-abandoned",
                        "topic": "kitsu.sync",
                        "project_name": "proj_abandoned",
                        "depends_on": "ev-req-abandoned",
                        "status": "in_progress",
                        "retries": 0,
                        "description": "Syncing Kitsu to Ayon",
                        "payload": {},
                        "created_at": abandoned_ts,
                        "updated_at": abandoned_ts,
                    },
                    {
                        "id": "ev-sync-running",
                        "topic": "kitsu.sync",
                        "project_name": "proj_running",
                        "depends_on": "ev-req-running",
                        "status": "in_progress",
                        "retries": 0,
                        "description": "Syncing Kitsu to Ayon",
                        "payload": {},
                        "created_at": running_ts,
                        "updated_at": running_ts,
                    },
                    {
                        "id": "ev-sync-finished",
                        "topic": "kitsu.sync",
                        "project_name": "proj_finished",
                        "depends_on": None,
                        "status": "finished",
                        "retries": 0,
                        "description": "Kitsu startup sync finished",
                        "payload": {},
                        "created_at": running_ts,
                        "updated_at": now,
                    },
                ]
            if "WHERE topic = 'kitsu.sync_request'" in query:
                return [
                    {
                        "id": "ev-req-abandoned",
                        "topic": "kitsu.sync_request",
                        "project_name": "proj_abandoned",
                        "status": "finished",
                        "description": "Sync request from Kitsu",
                        "payload": {},
                        "created_at": expired_req_ts,
                        "updated_at": expired_req_ts,
                    },
                    {
                        "id": "ev-req-running",
                        "topic": "kitsu.sync_request",
                        "project_name": "proj_running",
                        "status": "finished",
                        "description": "Sync request from Kitsu",
                        "payload": {},
                        "created_at": expired_req_ts,
                        "updated_at": expired_req_ts,
                    },
                ]
            return []

    async def _noop(*_a, **_k):
        return None

    _install_ayon_server_stubs(
        monkeypatch,
        FakePostgres,
        {"dispatch_event": _noop, "update_event": _noop},
    )
    mod = _load_server_module(
        monkeypatch,
        "sync_status",
        REPO_ROOT / "server" / "kitsu" / "sync_status.py",
    )

    class FakeAddon:
        name = "kitsu"

    result = _run_coro(mod.get_sync_status(FakeAddon()))

    abandoned = result.projects["proj_abandoned"].full_sync
    assert abandoned.status == "expired"
    assert abandoned.retryable is False

    running = result.projects["proj_running"].full_sync
    assert running.status == "in_progress"

    finished = result.projects["proj_finished"].full_sync
    assert finished.status == "finished"
    assert finished.created_at == running_ts.isoformat()
    assert finished.started_at == running_ts.isoformat()

    # Reused manual sync row with payload.started_at prefers attempt start time
    rerun_start = (now - timedelta(minutes=1)).isoformat()
    rerun_info = mod._row_to_event_info(
        {
            "id": "ev-sync-rerun",
            "topic": "kitsu.sync",
            "status": "finished",
            "description": "Kitsu sync finished",
            "payload": {"started_at": rerun_start},
            "created_at": expired_req_ts,
            "updated_at": now,
        }
    )
    assert rerun_info.created_at == expired_req_ts.isoformat()
    assert rerun_info.started_at == rerun_start


def test_processor_init_validates_credentials_before_loading_pairings(
    monkeypatch,
):
    """Missing Kitsu secrets emit log.error before get_pairing_list() runs."""
    client = _RecordingAyonClient()
    call_order = []

    monkeypatch.setattr(ayon_api, "init_service", lambda: None)
    monkeypatch.setattr(ayon_api, "set_timeout", lambda _t: None)
    monkeypatch.setattr(ayon_api, "get_service_addon_name", lambda: "kitsu")
    monkeypatch.setattr(
        ayon_api, "get_service_addon_version", lambda: "1.2.9"
    )
    monkeypatch.setattr(
        ayon_api,
        "get_service_addon_settings",
        lambda: {
            "server": "https://kitsu.example",
            "login_email": "kitsu_email_secret",
            "login_password": "",
        },
    )
    monkeypatch.setattr(ayon_api, "dispatch_event", client.dispatch_event)
    monkeypatch.setattr(ayon_api, "update_event", client.update_event)

    def _fail_if_called_early(self):
        call_order.append("get_pairing_list")
        raise AssertionError("get_pairing_list should not run before auth")

    monkeypatch.setattr(
        KitsuProcessor, "get_pairing_list", _fail_if_called_early
    )

    with pytest.raises(KitsuSettingsError, match="Password secret"):
        KitsuProcessor()

    assert call_order == []
    log_errors = [
        ev for ev in client.events.values() if ev["topic"] == "log.error"
    ]
    assert len(log_errors) == 1
    assert "Password secret" in log_errors[0]["payload"]["message"]


def test_processor_init_reports_pairing_load_failure_after_login(monkeypatch):
    """Failures from get_pairing_list() after login emit log.error."""
    client = _RecordingAyonClient()

    monkeypatch.setattr(ayon_api, "init_service", lambda: None)
    monkeypatch.setattr(ayon_api, "set_timeout", lambda _t: None)
    monkeypatch.setattr(ayon_api, "get_service_addon_name", lambda: "kitsu")
    monkeypatch.setattr(
        ayon_api, "get_service_addon_version", lambda: "1.2.9"
    )
    monkeypatch.setattr(
        ayon_api,
        "get_service_addon_settings",
        lambda: {
            "server": "https://kitsu.example",
            "login_email": "email_sec",
            "login_password": "pwd_sec",
        },
    )
    monkeypatch.setattr(
        ayon_api,
        "get_secret",
        lambda name: {
            "value": "bot@example.com" if name == "email_sec" else "pw"
        },
    )
    monkeypatch.setattr(ayon_api, "dispatch_event", client.dispatch_event)
    monkeypatch.setattr(ayon_api, "update_event", client.update_event)
    monkeypatch.setattr(gazu, "set_host", lambda _url: None)
    monkeypatch.setattr(gazu.client, "host_is_valid", lambda: True)
    monkeypatch.setattr(gazu, "log_in", lambda _e, _p: {})

    def _boom_pairing(self):
        raise AssertionError("/addons/kitsu/1.2.9/pairing failed. 500")

    monkeypatch.setattr(KitsuProcessor, "get_pairing_list", _boom_pairing)

    with pytest.raises(AssertionError, match="/pairing failed"):
        KitsuProcessor()

    log_errors = [
        ev for ev in client.events.values() if ev["topic"] == "log.error"
    ]
    assert len(log_errors) == 1
    assert (
        "Failed to load Kitsu pairing list"
        in log_errors[0]["payload"]["message"]
    )


def test_casting_fetch_failure_recorded_as_inbound_error(monkeypatch):
    """Casting fetch failures propagate to _run_inbound_handler."""
    from processor import update_from_kitsu

    client = _RecordingAyonClient()
    proc = _make_processor(client)
    proc.settings = {"sync_settings": {"sync_casting": {"enabled": True}}}

    monkeypatch.setattr(
        gazu.entity,
        "get_entity",
        lambda _tid: {"id": "sh-1", "type": "Shot"},
    )

    def _boom_casting(_ent):
        raise RuntimeError("Zou 502 Bad Gateway")

    monkeypatch.setattr(gazu.casting, "get_shot_casting", _boom_casting)

    result = proc._run_inbound_handler(
        "shot:casting-update",
        update_from_kitsu.create_or_update_casting,
        {"project_id": "kitsu-p1", "shot_id": "sh-1"},
    )
    assert result is None
    inbound_events = [
        ev
        for ev in client.events.values()
        if ev["topic"] == "kitsu.inbound_sync"
    ]
    assert len(inbound_events) == 1
    assert inbound_events[0]["status"] == "failed"
    assert inbound_events[0]["project"] == "proj1"
    assert "Zou 502 Bad Gateway" in inbound_events[0]["payload"]["error"]

    # Intentional skip (unsupported entity type) does not record an error
    monkeypatch.setattr(
        gazu.entity,
        "get_entity",
        lambda _tid: {"id": "ep-1", "type": "Episode"},
    )
    assert (
        proc._run_inbound_handler(
            "shot:casting-update",
            update_from_kitsu.create_or_update_casting,
            {"project_id": "kitsu-p1", "shot_id": "ep-1"},
        )
        is None
    )
    inbound_events = [
        ev
        for ev in client.events.values()
        if ev["topic"] == "kitsu.inbound_sync"
    ]
    assert len(inbound_events) == 1
