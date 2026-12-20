import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from stealthweb.serve import state as state_module
from stealthweb.serve.state import (
    CorruptState,
    MissingState,
    ProcessSnapshot,
    RecordedChildPids,
    ServeState,
    ServeStateError,
    ValidState,
    cleanup_recorded_processes,
    inspect_process,
    inspect_serve_state,
    is_same_process_alive,
    is_serve_command_argv,
    is_stealthweb_serve_process,
    read_serve_state,
    remove_serve_state,
    write_serve_state,
)


def _sample_state(
    *,
    pid: int = 1001,
    port: int = 9379,
    playwright_server_pid: int = 2002,
    browser_pid: int | None = 3003,
    xvfb_pid: int | None = 4004,
    started_at: str | None = "boot:111",
    command_line: str | None = None,
) -> ServeState:
    return ServeState(
        pid=pid,
        ws_endpoint=f"ws://127.0.0.1:{port}/camoufox",
        playwright_server_pid=playwright_server_pid,
        browser_pid=browser_pid,
        xvfb_pid=xvfb_pid,
        port=port,
        started_at=started_at,
        command_line=command_line,
    )


def test_serve_state_to_dict_omits_xvfb_pid_when_none() -> None:
    state = _sample_state(xvfb_pid=None, started_at=None)

    serialized = state.to_dict()

    assert serialized["pid"] == 1001
    assert serialized["browserPid"] == 3003
    assert serialized["playwrightServerPid"] == 2002
    assert serialized["wsEndpoint"] == "ws://127.0.0.1:9379/camoufox"
    assert "xvfbPid" not in serialized


def test_write_and_read_serve_state_round_trip_with_xvfb(tmp_path: Path) -> None:
    state_path = tmp_path / "serve-9379.json"
    original = _sample_state(
        command_line="/usr/bin/python\x00-m\x00stealthweb.serve.server\x00--port\x009379"
    )

    raw_contents = write_serve_state(original, 9379, state_path)
    loaded = read_serve_state(9379, state_path)
    inspection = inspect_serve_state(9379, state_path)

    assert loaded == original
    assert isinstance(inspection, ValidState)
    assert inspection.raw_contents == raw_contents
    assert inspection.state == original


def test_inspect_serve_state_returns_missing_when_file_absent(tmp_path: Path) -> None:
    inspection = inspect_serve_state(9379, tmp_path / "missing.json")

    assert inspection == MissingState()
    assert read_serve_state(9379, tmp_path / "missing.json") is None


def test_inspect_serve_state_returns_corrupt_on_invalid_json(tmp_path: Path) -> None:
    state_path = tmp_path / "serve-9379.json"
    state_path.write_text("{broken json", encoding="utf-8")

    inspection = inspect_serve_state(9379, state_path)

    assert isinstance(inspection, CorruptState)
    assert inspection.recorded_pids == RecordedChildPids()


def test_inspect_serve_state_extracts_child_pids_from_partially_corrupt_json(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "serve-9379.json"
    state_path.write_text(
        json.dumps(
            {
                "pid": "not-an-int",
                "wsEndpoint": "ws://127.0.0.1:9999/wrong",
                "playwrightServerPid": 2222,
                "browserPid": 3333,
                "xvfbPid": 4444,
            }
        ),
        encoding="utf-8",
    )

    inspection = inspect_serve_state(9379, state_path)

    assert isinstance(inspection, CorruptState)
    assert inspection.recorded_pids.playwright_server_pid == 2222
    assert inspection.recorded_pids.browser_pid == 3333
    assert inspection.recorded_pids.xvfb_pid == 4444


@pytest.mark.parametrize(
    "payload",
    [
        {"pid": True, "playwrightServerPid": 2002, "wsEndpoint": "ws://127.0.0.1:9379/camoufox"},
        {"pid": 1001, "playwrightServerPid": 1001, "wsEndpoint": "ws://127.0.0.1:9379/camoufox"},
        {
            "pid": 1001,
            "playwrightServerPid": 2002,
            "browserPid": 2002,
            "wsEndpoint": "ws://127.0.0.1:9379/camoufox",
        },
        {
            "pid": 1001,
            "playwrightServerPid": 2002,
            "xvfbPid": 1001,
            "wsEndpoint": "ws://127.0.0.1:9379/camoufox",
        },
        {
            "pid": 1001,
            "playwrightServerPid": 2002,
            "wsEndpoint": "ws://127.0.0.1:9380/camoufox",
        },
        {
            "pid": 1001,
            "playwrightServerPid": 2002,
            "wsEndpoint": "ws://127.0.0.1:9379/camoufox",
            "port": 9380,
        },
    ],
)
def test_inspect_serve_state_rejects_invalid_state_fields(
    tmp_path: Path,
    payload: dict[str, object],
) -> None:
    state_path = tmp_path / "serve-9379.json"
    state_path.write_text(json.dumps(payload), encoding="utf-8")

    inspection = inspect_serve_state(9379, state_path)

    assert isinstance(inspection, CorruptState), f"payload: {payload}"


def test_remove_serve_state_respects_expected_contents(tmp_path: Path) -> None:
    state_path = tmp_path / "serve-9379.json"
    first_contents = write_serve_state(_sample_state(pid=1001), 9379, state_path)
    second_contents = write_serve_state(_sample_state(pid=1002), 9379, state_path)

    remove_serve_state(9379, state_path, expected_contents=first_contents)
    assert state_path.exists() is True

    remove_serve_state(9379, state_path, expected_contents=second_contents)
    assert state_path.exists() is False


@pytest.mark.parametrize(
    ("argv", "port", "expected"),
    [
        (["/venv/bin/python", "/venv/bin/stealthweb", "serve"], 9379, False),
        (["/venv/bin/python", "/venv/bin/stealthweb", "serve"], 9380, False),
        (["/venv/bin/stealthweb", "serve", "--port", "9400"], 9400, False),
        (["/usr/bin/python", "-m", "stealthweb", "serve", "--port", "9400"], 9400, False),
        (
            ["/usr/bin/python", "-m", "stealthweb.serve.server", "--port", "9400"],
            9400,
            True,
        ),
        (["/usr/bin/python", "-m", "stealthweb.serve.server"], 9379, True),
        (["/venv/bin/stealthweb", "serve", "start", "--port", "9379"], 9379, False),
        (["/venv/bin/stealthweb", "serve", "stop", "--port", "9379"], 9379, False),
        (["python", "-m", "stealthweb.serve.server"], 9380, False),
        (["python", "-m", "stealthweb.serve.server", "--port", "9380"], 9379, False),
        (["python", "-m", "stealthweb.serve.server", "--port", "9379", "stop"], 9379, False),
        (["other", "-m", "stealthweb.serve.server"], 9379, False),
        (["/venv/bin/stealthweb", "server"], 9379, False),
        (["python", "-m", "stealthweb", "server", "start"], 9379, False),
        (["python", "-m", "stealthweb", "server", "stop"], 9379, False),
        (["python", "-m", "stealthweb", "server", "restart"], 9379, False),
        (["/venv/bin/stealthweb", "search", "hello"], 9379, False),
        (["/usr/bin/sleep", "3600"], 9379, False),
        (["echo", "stealthweb", "serve"], 9379, False),
        (["python", "other.py", "stealthweb", "serve"], 9379, False),
        (["python", "-c", "print(1)", "stealthweb", "serve"], 9379, False),
        (["other", "-m", "stealthweb", "serve"], 9379, False),
        (["python", "other.py", "-m", "stealthweb.serve.server"], 9379, False),
        (["/usr/bin/python", "-c", "print(1)", "-m", "stealthweb.serve.server"], 9379, False),
    ],
)
def test_is_serve_command_argv_validates_invocation_and_port(
    argv: list[str],
    port: int,
    expected: bool,
) -> None:
    actual = is_serve_command_argv(argv, port)

    assert actual is expected, f"argv={argv!r} port={port}"


def test_is_stealthweb_serve_process_returns_true_for_matching_live_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cmdline = "/usr/bin/python\x00-m\x00stealthweb.serve.server\x00--port\x009379"
    state = _sample_state(pid=1001, port=9379, started_at="boot:111", command_line=cmdline)

    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: pid == 1001)
    monkeypatch.setattr(
        state_module,
        "inspect_process",
        lambda pid: ProcessSnapshot(
            command_line=cmdline,
            argv=("/usr/bin/python", "-m", "stealthweb.serve.server", "--port", "9379"),
            started_at="boot:111",
        ),
    )

    assert is_stealthweb_serve_process(state, 9379) is True


def test_is_stealthweb_serve_process_rejects_pid_reuse_by_start_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cmdline = "/usr/bin/python\x00-m\x00stealthweb.serve.server\x00--port\x009379"
    state = _sample_state(pid=1001, port=9379, started_at="boot:111", command_line=cmdline)

    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: True)
    monkeypatch.setattr(
        state_module,
        "inspect_process",
        lambda pid: ProcessSnapshot(
            command_line=cmdline,
            argv=("/usr/bin/python", "-m", "stealthweb.serve.server", "--port", "9379"),
            started_at="boot:999",
        ),
    )

    assert is_stealthweb_serve_process(state, 9379) is False


def test_is_stealthweb_serve_process_rejects_unrelated_process_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _sample_state(pid=1001, port=9379, started_at=None, command_line=None)

    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: True)
    monkeypatch.setattr(
        state_module,
        "inspect_process",
        lambda pid: ProcessSnapshot(
            command_line="/bin/sleep\x0060",
            argv=("/bin/sleep", "60"),
            started_at="boot:222",
        ),
    )

    assert is_stealthweb_serve_process(state, 9379) is False


def test_inspect_process_parses_linux_proc_stat_and_cmdline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_dir = tmp_path / "proc"
    pid_dir = proc_dir / "4242"
    pid_dir.mkdir(parents=True)
    boot_id_path = tmp_path / "boot_id"
    boot_id_path.write_text("test-boot-id\n", encoding="utf-8")

    stat_fields = ["S"] + ["0"] * 18 + ["987654", "0"]
    (pid_dir / "stat").write_text(f"4242 (python (3)) {' '.join(stat_fields)}\n", encoding="utf-8")
    (pid_dir / "cmdline").write_bytes(b"/usr/bin/python\x00-m\x00stealthweb.serve.server\x00")

    monkeypatch.setattr(state_module.sys, "platform", "linux")
    monkeypatch.setattr(state_module, "_PROC_DIR", proc_dir)
    monkeypatch.setattr(state_module, "_LINUX_BOOT_ID_PATH", boot_id_path)

    snapshot = inspect_process(4242)

    assert snapshot is not None
    assert snapshot.started_at == "test-boot-id:987654"
    assert snapshot.argv == ("/usr/bin/python", "-m", "stealthweb.serve.server")


def test_inspect_process_returns_none_for_linux_zombie(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_dir = tmp_path / "proc"
    pid_dir = proc_dir / "4243"
    pid_dir.mkdir(parents=True)
    stat_fields = ["Z"] + ["0"] * 18 + ["987654", "0"]
    (pid_dir / "stat").write_text(f"4243 (python) {' '.join(stat_fields)}\n", encoding="utf-8")
    (pid_dir / "cmdline").write_bytes(b"/usr/bin/python\x00")

    monkeypatch.setattr(state_module.sys, "platform", "linux")
    monkeypatch.setattr(state_module, "_PROC_DIR", proc_dir)

    assert inspect_process(4243) is None


@pytest.fixture
def child_processes(monkeypatch: pytest.MonkeyPatch) -> dict[int, ProcessSnapshot]:
    children = {
        2002: ProcessSnapshot("node -e __STEALTHWEB_SERVE__:", started_at="boot:node"),
        3003: ProcessSnapshot(
            "camoufox-bin -profile temp -juggler-pipe", started_at="boot:browser"
        ),
        4004: ProcessSnapshot("Xvfb :96", started_at="boot:xvfb"),
    }
    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: pid in children)
    monkeypatch.setattr(state_module, "inspect_process", children.get)
    monkeypatch.setattr(state_module, "process_start_time", lambda pid: children[pid].started_at)
    return children


def _recorded_children() -> RecordedChildPids:
    return RecordedChildPids(
        playwright_server_pid=2002,
        browser_pid=3003,
        xvfb_pid=4004,
        playwright_server_started_at="boot:node",
        browser_started_at="boot:browser",
        xvfb_started_at="boot:xvfb",
    )


def test_cleanup_recorded_processes_stops_alive_children_in_order(
    monkeypatch: pytest.MonkeyPatch, child_processes: dict[int, ProcessSnapshot]
) -> None:
    stopped_order: list[int] = []

    def terminate(pid: int, sig: int) -> None:
        stopped_order.append(pid)
        del child_processes[pid]

    monkeypatch.setattr(state_module.os, "kill", terminate)
    unstopped = cleanup_recorded_processes(_recorded_children())
    assert unstopped == []
    assert stopped_order == [2002, 3003, 4004]


def test_cleanup_avoids_unverified_reused_and_unrelated_pids(
    monkeypatch: pytest.MonkeyPatch,
    child_processes: dict[int, ProcessSnapshot],
) -> None:
    child_processes[2002] = ProcessSnapshot("/bin/sleep 60", started_at="boot:node")
    child_processes[3003] = ProcessSnapshot(
        "camoufox-bin -profile other -juggler-pipe", started_at="boot:new"
    )
    monkeypatch.setattr(state_module.os, "kill", lambda *args: pytest.fail("unrelated PID"))
    recorded = RecordedChildPids(
        playwright_server_pid=2002,
        browser_pid=3003,
        xvfb_pid=4004,
        playwright_server_started_at="boot:node",
        browser_started_at="boot:browser",
    )
    assert cleanup_recorded_processes(recorded) == ["Xvfb (pid 4004)"]
    assert cleanup_recorded_processes(RecordedChildPids(browser_pid=os.getpid())) == []


def test_cleanup_rechecks_identity_before_force_kill(
    monkeypatch: pytest.MonkeyPatch,
    child_processes: dict[int, ProcessSnapshot],
) -> None:
    sent = []

    def replace_child(pid: int, sig: int) -> None:
        sent.append(pid)
        child_processes[pid] = ProcessSnapshot("Xvfb :2", started_at="boot:reused")

    monkeypatch.setattr(state_module.os, "kill", replace_child)
    assert cleanup_recorded_processes(_recorded_children(), term_timeout_sec=0) == []
    assert sent == [2002, 3003, 4004]


def test_cleanup_recorded_processes_reports_processes_that_fail_to_stop(
    monkeypatch: pytest.MonkeyPatch,
    child_processes: dict[int, ProcessSnapshot],
) -> None:
    del child_processes[2002]
    monkeypatch.setattr(state_module.os, "kill", lambda *args: None)
    unstopped = cleanup_recorded_processes(
        _recorded_children(), term_timeout_sec=0, kill_timeout_sec=0
    )
    assert unstopped == ["browser (pid 3003)", "Xvfb (pid 4004)"]


@pytest.mark.parametrize(
    "browser", [{}, {"browserPid": None}, {"browserPid": False}, {"browserPid": 2**64}]
)
def test_browser_pid_is_required_for_valid_state(tmp_path: Path, browser: dict) -> None:
    target = tmp_path / "state.json"
    target.write_text(
        json.dumps(
            {
                "pid": 123,
                "playwrightServerPid": 234,
                "wsEndpoint": "ws://127.0.0.1:9379/camoufox",
                **browser,
            }
        )
    )
    assert isinstance(inspect_serve_state(9379, target), CorruptState)


def test_child_inspection_failure_preserves_unconfirmed_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state_module.sys, "platform", "linux")
    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: True)
    monkeypatch.setattr(state_module, "inspect_process", lambda pid: None)
    monkeypatch.setattr(state_module.os, "kill", lambda *args: pytest.fail("unverified process"))
    children = RecordedChildPids(browser_pid=3003, browser_started_at="boot:browser")
    assert cleanup_recorded_processes(children) == ["browser (pid 3003)"]


def test_child_inspection_error_preserves_unconfirmed_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_inspect(pid: int) -> ProcessSnapshot | None:
        raise ServeStateError(f"Could not inspect process {pid}.")

    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: True)
    monkeypatch.setattr(state_module, "inspect_process", fail_inspect)
    monkeypatch.setattr(state_module.os, "kill", lambda *args: pytest.fail("unverified process"))
    children = RecordedChildPids(browser_pid=3003, browser_started_at="boot:browser")
    assert cleanup_recorded_processes(children) == ["browser (pid 3003)"]


def test_linux_zombie_stat_is_treated_as_exited_even_when_is_pid_alive_returns_true(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_dir = tmp_path / "proc"
    pid_dir = proc_dir / "4244"
    pid_dir.mkdir(parents=True)
    stat_fields = ["Z"] + ["0"] * 18 + ["987654", "0"]
    (pid_dir / "stat").write_text(
        f"4244 (camoufox-bin) {' '.join(stat_fields)}\n", encoding="utf-8"
    )
    (pid_dir / "cmdline").write_bytes(b"")

    monkeypatch.setattr(state_module.sys, "platform", "linux")
    monkeypatch.setattr(state_module, "_PROC_DIR", proc_dir)
    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: True)
    monkeypatch.setattr(state_module.os, "kill", lambda *args: pytest.fail("zombie signaled"))

    assert is_same_process_alive(4244, "boot:987654") is False
    assert (
        cleanup_recorded_processes(
            RecordedChildPids(browser_pid=4244, browser_started_at="boot:987654")
        )
        == []
    )
    zombie_state = _sample_state(pid=4244, started_at="boot:987654")
    assert is_stealthweb_serve_process(zombie_state, 9379) is False


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc zombie verification")
def test_real_unreaped_linux_zombie_child_is_treated_as_exited() -> None:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 5.0
        stat_path = Path(f"/proc/{child.pid}/stat")
        became_zombie = False
        while time.monotonic() < deadline:
            text = stat_path.read_text(encoding="utf-8", errors="replace")
            fields = text[text.rfind(") ") + 2 :].strip().split(" ")
            if fields and fields[0] == "Z":
                became_zombie = True
                break
            time.sleep(0.01)
        assert became_zombie is True
        assert is_same_process_alive(child.pid, "boot:12345") is False
        assert (
            cleanup_recorded_processes(
                RecordedChildPids(browser_pid=child.pid, browser_started_at="boot:12345")
            )
            == []
        )
    finally:
        child.wait(timeout=5.0)


def test_windows_is_same_process_alive_exercises_real_inspect_windows_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state_module.sys, "platform", "win32")
    responses: list[subprocess.CompletedProcess[str]] = [
        subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=0,
            stdout=json.dumps(
                {
                    "startedAt": "638000000000000000",
                    "commandLine": "python.exe -m stealthweb.serve.server --port 9379",
                }
            ),
            stderr="",
        ),
        subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=0,
            stdout=json.dumps(
                {
                    "startedAt": "638000000000000999",
                    "commandLine": "python.exe -m stealthweb.serve.server --port 9379",
                }
            ),
            stderr="",
        ),
        subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=0,
            stdout="",
            stderr="",
        ),
        subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=1,
            stdout="",
            stderr="access denied",
        ),
    ]
    invocations: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        invocations.append(cmd)
        return responses.pop(0)

    monkeypatch.setattr(state_module.subprocess, "run", fake_run)

    assert is_same_process_alive(9000, "638000000000000000") is True
    assert is_same_process_alive(9000, "638000000000000000") is False
    assert is_same_process_alive(9000, "638000000000000000") is False
    with pytest.raises(ServeStateError, match="Could not inspect process 9000"):
        is_same_process_alive(9000, "638000000000000000")
    assert len(invocations) == 4
    assert all(cmd[0] == "powershell.exe" for cmd in invocations)


def test_windows_inspect_process_keeps_a_process_without_a_readable_command_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state_module.sys, "platform", "win32")
    payloads = [
        {"startedAt": "638000000000000000", "commandLine": None},
        {"startedAt": "638000000000000000", "commandLine": None},
        {"startedAt": "638000000000000000", "commandLine": ""},
    ]
    responses = [
        subprocess.CompletedProcess(
            args=["powershell.exe"], returncode=0, stdout=json.dumps(payload), stderr=""
        )
        for payload in payloads
    ]

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return responses.pop(0)

    monkeypatch.setattr(state_module.subprocess, "run", fake_run)

    first = state_module.inspect_process(4321)
    assert first is not None
    assert first.command_line == ""
    assert first.argv == ()
    assert first.started_at == "638000000000000000"
    assert state_module.is_same_process_alive(4321, "638000000000000000") is True

    second = state_module.inspect_process(4322)
    assert second is not None
    assert second.argv == ()


def test_windows_is_stealthweb_serve_process_raises_for_an_unreadable_command_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state_module.sys, "platform", "win32")
    response = subprocess.CompletedProcess(
        args=["powershell.exe"],
        returncode=0,
        stdout=json.dumps({"startedAt": "638000000000000000", "commandLine": None}),
        stderr="",
    )
    monkeypatch.setattr(state_module.subprocess, "run", lambda cmd, **_kwargs: response)
    state = _sample_state(pid=4321, started_at="638000000000000000")

    with pytest.raises(ServeStateError, match="Could not verify process 4321"):
        state_module.is_stealthweb_serve_process(state, 9379)
