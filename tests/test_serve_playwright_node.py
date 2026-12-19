import io
import json
import os
import subprocess
import threading
from importlib.metadata import distribution
from pathlib import Path

import pytest

from stealthweb.serve import playwright_node as node_module
from stealthweb.serve.playwright_node import (
    PlaywrightCoreNotFoundError,
    PlaywrightLaunchInterruptedError,
    PlaywrightLaunchTimeoutError,
    PlaywrightNodeError,
    PortInUseError,
    build_ws_endpoint,
    launch_playwright_server,
    resolve_node_executable,
    resolve_playwright_core,
    run_launch_step,
)


def _create_fake_playwright_core(package_root: Path, *, index_js: str) -> Path:
    package_root.mkdir()
    entry = package_root / "index.js"
    entry.write_text(index_js, encoding="utf-8")
    return entry


def test_build_ws_endpoint_formats_loopback_camoufox_url() -> None:
    assert build_ws_endpoint(9379) == "ws://127.0.0.1:9379/camoufox"
    assert build_ws_endpoint(9444) == "ws://127.0.0.1:9444/camoufox"


def test_bundled_node_loads_matching_core_without_external_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", "")
    package = distribution("playwright")
    driver = package.locate_file("playwright/driver")
    assert isinstance(driver, Path)
    node = resolve_node_executable()
    entry = resolve_playwright_core()
    assert Path(node).parent.samefile(driver)
    assert entry.parent.samefile(driver / "package")
    manifest = json.loads((entry.parent / "package.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "playwright-core"
    assert manifest["version"] == package.version
    result = subprocess.run(
        [
            node,
            "-e",
            "console.log(typeof require(process.argv[1]).firefox.launchServer)",
            str(entry),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "function"


def test_missing_bundled_node_is_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(node_module, "_DRIVER_DIR", tmp_path)
    with pytest.raises(PlaywrightNodeError, match="Node.js bundled"):
        resolve_node_executable()


def test_missing_bundled_core_is_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(node_module, "_DRIVER_DIR", tmp_path)
    with pytest.raises(PlaywrightCoreNotFoundError, match="playwright-core bundled"):
        resolve_playwright_core()


def test_launch_playwright_server_passes_options_strips_pwdebug_and_closes_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    capture_file = tmp_path / "captured.json"
    log_file = tmp_path / "serve.log"
    monkeypatch.setenv("DEBUG", "pw:protocol")
    monkeypatch.setenv("PWDEBUG", "1")
    monkeypatch.setenv("npm_config_pwdebug", "1")
    monkeypatch.setenv("npm_package_config_pwdebug", "1")

    stub_js = f"""
const fs = require("node:fs");
const EventEmitter = require("node:events");
module.exports = {{
  firefox: {{
    async launchServer(options) {{
      console.log("noisy stdout line that must not break protocol");
      console.error("stub-node-stderr-line");
      fs.writeFileSync({json.dumps(str(capture_file))}, JSON.stringify({{
        options,
        debug: process.env.DEBUG ?? null,
        pwdebug: process.env.PWDEBUG ?? null,
        npmPwdebug: process.env.npm_config_pwdebug ?? null,
        npmPkgPwdebug: process.env.npm_package_config_pwdebug ?? null,
      }}));
      const emitter = new EventEmitter();
      return Object.assign(emitter, {{
        wsEndpoint: () => `ws://${{options.host}}:${{options.port}}/${{options.wsPath}}`,
        process: () => ({{ pid: 43210, exitCode: null, signalCode: null }}),
        close: async () => {{ emitter.emit("close"); }},
        kill: async () => {{ emitter.emit("close"); }},
      }});
    }},
  }},
}};
"""
    core_entry = _create_fake_playwright_core(tmp_path / "pw", index_js=stub_js)
    node_exe = resolve_node_executable()

    handle = launch_playwright_server(
        node_executable=node_exe,
        playwright_core_entry=core_entry,
        port=19401,
        launch_options={"headless": True, "firefoxUserPrefs": {"demo.pref": True}},
        timeout_sec=10.0,
        log_file=log_file,
        start_new_session=True,
    )

    try:
        assert handle.ws_endpoint == "ws://127.0.0.1:19401/camoufox"
        assert handle.browser_pid == 43210
        assert handle.is_running() is True
        if os.name != "nt":
            assert os.getpgid(handle.pid) != os.getpgrp()

        captured = json.loads(capture_file.read_text(encoding="utf-8"))
        assert captured["options"]["host"] == "127.0.0.1"
        assert captured["options"]["port"] == 19401
        assert captured["options"]["wsPath"] == "camoufox"
        assert captured["options"]["headless"] is True
        assert captured["options"]["firefoxUserPrefs"] == {"demo.pref": True}
        assert captured["options"]["handleSIGINT"] is False
        assert captured["options"]["handleSIGTERM"] is False
        assert captured["options"]["handleSIGHUP"] is False
        assert captured["debug"] is None
        assert captured["pwdebug"] is None
        assert captured["npmPwdebug"] is None
        assert captured["npmPkgPwdebug"] is None
    finally:
        closed_ok, close_error = handle.close()

    assert closed_ok is True
    assert close_error is None
    assert handle.is_running() is False
    assert "stub-node-stderr-line" in log_file.read_text(encoding="utf-8")


def test_launch_playwright_server_maps_unloadable_core_to_core_not_found(tmp_path: Path) -> None:
    core_entry = _create_fake_playwright_core(
        tmp_path / "broken-pw",
        index_js='throw new Error("corrupt module");\n',
    )

    with pytest.raises(PlaywrightCoreNotFoundError) as exc_info:
        launch_playwright_server(
            node_executable=resolve_node_executable(),
            playwright_core_entry=core_entry,
            port=19402,
            launch_options={},
            timeout_sec=10.0,
        )

    assert "playwright-core bundled" in str(exc_info.value)
    assert "corrupt module" in str(exc_info.value)


def test_browser_launch_timeout_is_preserved_across_node_protocol(tmp_path: Path) -> None:
    stub_js = """
module.exports.firefox = {
  async launchServer() {
    throw Object.assign(new Error("Launch deadline reached"), {name: "TimeoutError"});
  },
};
"""
    core_entry = _create_fake_playwright_core(tmp_path / "timeout", index_js=stub_js)
    with pytest.raises(PlaywrightLaunchTimeoutError, match="Launch deadline reached"):
        launch_playwright_server(
            node_executable=resolve_node_executable(),
            playwright_core_entry=core_entry,
            port=19403,
            launch_options={},
            timeout_sec=10.0,
        )


def test_launch_playwright_server_maps_eaddrinuse_to_port_in_use_error(tmp_path: Path) -> None:
    stub_js = """
module.exports = {
  firefox: {
    async launchServer() {
      const err = new Error("listen EADDRINUSE");
      err.code = "EADDRINUSE";
      throw err;
    },
  },
};
"""
    core_entry = _create_fake_playwright_core(tmp_path / "port-in-use-pw", index_js=stub_js)

    with pytest.raises(PortInUseError) as exc_info:
        launch_playwright_server(
            node_executable=resolve_node_executable(),
            playwright_core_entry=core_entry,
            port=19403,
            launch_options={},
            timeout_sec=10.0,
        )

    assert str(exc_info.value) == (
        "Port 19403 is already in use. Use --port to choose another port."
    )


@pytest.mark.parametrize("fail_close", [False, True])
def test_launch_playwright_server_rejects_unexpected_ws_endpoint(
    tmp_path: Path, fail_close: bool
) -> None:
    stub_js = """
const EventEmitter = require("node:events");
module.exports = {
  firefox: {
    async launchServer({ failClose }) {
      const emitter = new EventEmitter();
      return Object.assign(emitter, {
        wsEndpoint: () => "ws://127.0.0.1:9999/wrong",
        process: () => ({ pid: 12345, exitCode: null, signalCode: null }),
        close: async () => { if (failClose) process.exit(0); },
        kill: async () => {},
      });
    },
  },
};
"""
    core_entry = _create_fake_playwright_core(tmp_path / "wrong-ws-pw", index_js=stub_js)

    err = io.StringIO()
    with pytest.raises(PlaywrightNodeError, match="Unexpected WebSocket endpoint"):
        launch_playwright_server(
            node_executable=resolve_node_executable(),
            playwright_core_entry=core_entry,
            port=19404,
            launch_options={"failClose": fail_close},
            timeout_sec=10.0,
            stderr=err,
        )
    if fail_close:
        assert "Warning: Could not confirm browser exit." in err.getvalue()
    else:
        assert err.getvalue() == ""


def test_launch_playwright_server_detects_unexpected_close_event(tmp_path: Path) -> None:
    stub_js = """
const EventEmitter = require("node:events");
module.exports = {
  firefox: {
    async launchServer(options) {
      const emitter = new EventEmitter();
      setTimeout(() => emitter.emit("close"), 100);
      return Object.assign(emitter, {
        wsEndpoint: () => `ws://${options.host}:${options.port}/${options.wsPath}`,
        process: () => ({ pid: 54321, exitCode: null, signalCode: null }),
        close: async () => {},
        kill: async () => {},
      });
    },
  },
};
"""
    core_entry = _create_fake_playwright_core(tmp_path / "crash-pw", index_js=stub_js)

    handle = launch_playwright_server(
        node_executable=resolve_node_executable(),
        playwright_core_entry=core_entry,
        port=19405,
        launch_options={},
        timeout_sec=10.0,
    )
    try:
        outcome = handle.wait_for_close_or_stop(threading.Event(), poll_interval_sec=0.02)
        assert outcome == "closed"
    finally:
        handle.close()


@pytest.mark.parametrize("close_result", ["success", "failure", "no acknowledgement"])
def test_interrupted_browser_launch_waits_for_close_and_warns_only_if_unconfirmed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, close_result: str
) -> None:
    marker = tmp_path / "closed"
    stub = f"""
const fs = require("node:fs");
exports.firefox = {{
  launchServer() {{
    process.stdout.write('__STEALTHWEB_SERVE__:{{"type":"launching"}}\\n');
    return new Promise(resolve => process.stdin.once("end", () => resolve({{
      async close() {{
        fs.writeFileSync({json.dumps(str(marker))}, "closed");
        const result = {json.dumps(close_result)};
        if (result === "no acknowledgement") process.exit(0);
        if (result === "failure") throw new Error("close failed");
      }},
      async kill() {{ throw new Error("kill failed"); }}
    }})));
  }}
}};
"""
    entry = _create_fake_playwright_core(tmp_path / "pw", index_js=stub)
    stop = threading.Event()
    await_ready = node_module._await_ready_event

    def interrupt_launch(**kwargs):
        assert kwargs["events"].get(timeout=3) == {"type": "launching"}
        stop.set()
        return await_ready(**kwargs)

    monkeypatch.setattr(node_module, "_await_ready_event", interrupt_launch)
    err = io.StringIO()
    with pytest.raises(PlaywrightLaunchInterruptedError):
        launch_playwright_server(
            node_executable=resolve_node_executable(),
            playwright_core_entry=entry,
            port=9379,
            launch_options={},
            timeout_sec=5,
            stop_event=stop,
            stderr=err,
        )
    assert marker.exists()
    if close_result == "success":
        assert err.getvalue() == ""
    else:
        assert "Warning:" in err.getvalue()
        assert "browser" in err.getvalue()


def test_launch_playwright_server_times_out_when_launch_hangs(tmp_path: Path) -> None:
    stub_js = """
module.exports = {
  firefox: {
    launchServer() {
      return new Promise(() => {});
    },
  },
};
"""
    core_entry = _create_fake_playwright_core(tmp_path / "hang-pw", index_js=stub_js)

    with pytest.raises(PlaywrightLaunchTimeoutError, match="timed out"):
        launch_playwright_server(
            node_executable=resolve_node_executable(),
            playwright_core_entry=core_entry,
            port=19406,
            launch_options={},
            timeout_sec=0.2,
        )


def test_launch_playwright_server_aborts_when_stop_event_fires_during_launch(
    tmp_path: Path,
) -> None:
    stub_js = """
module.exports = {
  firefox: {
    launchServer() {
      return new Promise(() => {});
    },
  },
};
"""
    core_entry = _create_fake_playwright_core(tmp_path / "interrupt-pw", index_js=stub_js)
    stop_event = threading.Event()
    timer = threading.Timer(0.1, stop_event.set)
    timer.start()
    try:
        with pytest.raises(PlaywrightLaunchInterruptedError):
            launch_playwright_server(
                node_executable=resolve_node_executable(),
                playwright_core_entry=core_entry,
                port=19407,
                launch_options={},
                timeout_sec=10.0,
                stop_event=stop_event,
            )
    finally:
        timer.cancel()


def test_handle_close_falls_back_to_kill_and_reports_failure_when_both_fail(
    tmp_path: Path,
) -> None:
    stub_js = """
const EventEmitter = require("node:events");
module.exports = {
  firefox: {
    async launchServer(options) {
      const emitter = new EventEmitter();
      return Object.assign(emitter, {
        wsEndpoint: () => `ws://${options.host}:${options.port}/${options.wsPath}`,
        process: () => ({ pid: 65432, exitCode: null, signalCode: null }),
        close: async () => { throw new Error("close failed"); },
        kill: async () => { throw new Error("kill failed"); },
      });
    },
  },
};
"""
    core_entry = _create_fake_playwright_core(tmp_path / "unclosable-pw", index_js=stub_js)

    handle = launch_playwright_server(
        node_executable=resolve_node_executable(),
        playwright_core_entry=core_entry,
        port=19408,
        launch_options={},
        timeout_sec=10.0,
    )
    closed_ok, close_error = handle.close(close_timeout_sec=0.2, kill_timeout_sec=0.2)

    assert closed_ok is False
    assert close_error is not None
    assert "kill failed" in close_error


def test_server_without_browser_pid_is_not_ready(tmp_path: Path) -> None:
    stub = """
    const EventEmitter = require("node:events");
    exports.firefox = { launchServer: async () => Object.assign(new EventEmitter(), {
        process: () => null,
        wsEndpoint: () => "ws://127.0.0.1:9379/camoufox",
        close: async () => {},
    }) };
    """
    entry = _create_fake_playwright_core(tmp_path / "pw", index_js=stub)
    with pytest.raises(PlaywrightNodeError, match="process ID"):
        launch_playwright_server(
            node_executable=resolve_node_executable(),
            playwright_core_entry=entry,
            port=9379,
            launch_options={},
            timeout_sec=5,
        )


@pytest.mark.parametrize("blocked_step", ["spawn", "send"])
def test_startup_deadline_covers_blocked_node_steps(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    blocked_step: str,
) -> None:
    release = threading.Event()
    cleaned = threading.Event()

    def spawn(*args, **kwargs):
        if blocked_step == "spawn":
            release.wait(3)
        return object()

    monkeypatch.setattr(node_module.subprocess, "Popen", spawn)
    monkeypatch.setattr(node_module, "_start_stdout_reader", lambda *args: None)
    monkeypatch.setattr(node_module, "_write_startup_config", lambda **kwargs: release.wait(3))
    monkeypatch.setattr(node_module, "_abort_launch_process", lambda *args: cleaned.set())
    try:
        with pytest.raises(PlaywrightLaunchTimeoutError):
            launch_playwright_server(
                node_executable="node",
                playwright_core_entry=tmp_path,
                port=9379,
                launch_options={},
                timeout_sec=0.1,
            )
    finally:
        release.set()
    assert cleaned.wait(1)


def test_interrupted_spawn_warns_when_cleanup_wait_expires_and_discards_late_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(node_module, "_RESOURCE_CLEANUP_TIMEOUT_SEC", 0.05)
    stop = threading.Event()
    release = threading.Event()
    cleaned = threading.Event()
    warned = threading.Event()

    def spawn() -> object:
        stop.set()
        assert release.wait(2)
        return object()

    try:
        with pytest.raises(PlaywrightLaunchInterruptedError):
            run_launch_step(
                spawn,
                deadline=node_module.time.monotonic() + 5,
                stop_event=stop,
                discard=lambda _: cleaned.set(),
                on_unconfirmed=warned.set,
            )
        assert warned.is_set()
        assert not cleaned.is_set()
    finally:
        release.set()
    assert cleaned.wait(1)


def test_run_launch_step_discards_late_result_and_ignores_discard_failure() -> None:
    release = threading.Event()
    discarded: list[dict[str, str]] = []
    discard_done = threading.Event()

    def build_value() -> dict[str, str]:
        release.wait(3)
        return {"key": "late"}

    def discard_value(item: dict[str, str]) -> None:
        discarded.append(item)
        item.clear()
        discard_done.set()
        raise RuntimeError("discard error must not leak")

    try:
        with pytest.raises(PlaywrightLaunchTimeoutError):
            run_launch_step(
                build_value,
                deadline=node_module.time.monotonic() + 0.05,
                stop_event=None,
                discard=discard_value,
            )
    finally:
        release.set()

    assert discard_done.wait(2)
    assert discarded == [{}]


def test_run_launch_step_discards_completed_value_when_signal_arrives_at_completion() -> None:
    stop_event = threading.Event()
    discarded: list[dict[str, str]] = []

    def build_and_signal() -> dict[str, str]:
        stop_event.set()
        return {"key": "completed"}

    def discard_value(item: dict[str, str]) -> None:
        discarded.append(dict(item))
        item.clear()

    with pytest.raises(PlaywrightLaunchInterruptedError):
        run_launch_step(
            build_and_signal,
            deadline=node_module.time.monotonic() + 5.0,
            stop_event=stop_event,
            discard=discard_value,
        )

    assert discarded == [{"key": "completed"}]
