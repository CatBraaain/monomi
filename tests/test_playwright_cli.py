import json
import signal
import subprocess
import sys
from configparser import ConfigParser
from pathlib import Path
from unittest.mock import Mock

import pytest

from stealthserp import cli, serve
from stealthserp.signals import SignalInterrupted

CLI = [sys.executable, "-m", "playwright", "cli"]
ENDPOINT = "ws://127.0.0.1:9379/camoufox"


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PLAYWRIGHT_MCP_CONFIG", raising=False)
    ensure = Mock(return_value=ENDPOINT)
    monkeypatch.setattr(serve, "ensure_server", ensure)
    return ensure


@pytest.mark.parametrize("args", [["--version"], ["open", "--help"], ["unknown-command"]])
def test_returns_builtin_cli_output_and_status_without_starting_server(
    server: Mock, args: list[str], capfd: pytest.CaptureFixture[str]
) -> None:
    expected = subprocess.run([*CLI, *args], capture_output=True, text=True, check=False)
    status = cli.main(["playwright-cli", *args])

    assert status == expected.returncode
    assert capfd.readouterr() == (expected.stdout, expected.stderr)
    server.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["-s=open", "snapshot", "--raw"],
        ["--session", "open", "click", "text with spaces"],
        ["-s", "open", "close"],
        ["eval", "open"],
        ["open", "-h"],
        ["--version", "open"],
        ["open", "--config", "--help"],
        ["open", "--unknown"],
    ],
)
def test_forwards_non_open_commands_verbatim(
    server: Mock, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    run = Mock(return_value=subprocess.CompletedProcess([], 7))
    monkeypatch.setattr(subprocess, "run", run)

    assert cli.main(["playwright-cli", *args]) == 7
    server.assert_not_called()
    run.assert_called_once_with([*CLI, *args], check=False)


@pytest.mark.parametrize(
    "args",
    [
        ["open"],
        ["-s=sample", "open", "about:blank"],
        ["--json", "--session", "sample", "open", "--browser=firefox"],
        ["-s", "sample", "--raw", "open", "--", "--help"],
        ["--", "open", "about:blank"],
    ],
)
def test_open_connects_without_using_a_search_slot_or_emitting_server_output(
    server: Mock,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    slot = Mock(side_effect=AssertionError("unexpected slot"))
    monkeypatch.setattr(serve, "browser_slot", slot)
    paths: list[Path] = []

    def run(command: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        assert command[: len(CLI)] == CLI
        forwarded = command[len(CLI) :]
        config_arg = next(arg for arg in forwarded if arg.startswith("--config="))
        forwarded.remove(config_arg)
        assert forwarded == args
        path = Path(config_arg.partition("=")[2])
        paths.append(path)
        config = json.loads(path.read_text(encoding="utf-8"))
        assert config["browser"]["remoteEndpoint"] == ENDPOINT
        return subprocess.CompletedProcess(command, 9)

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["playwright-cli", *args]) == 9
    server.assert_called_once()
    slot.assert_not_called()
    assert capsys.readouterr() == ("", "")
    assert not paths[0].exists()


@pytest.mark.parametrize("origin", ["explicit", "separate", "workspace", "environment"])
def test_open_overrides_only_connection_settings_and_preserves_relative_script_paths(
    server: Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, origin: str
) -> None:
    local = tmp_path / ".playwright" / "cli.config.json"
    local.parent.mkdir()
    custom = tmp_path / "custom config.json"
    source = local if origin == "workspace" else custom
    monkeypatch.setenv(
        "PLAYWRIGHT_MCP_CONFIG", str(custom if origin == "environment" else "missing")
    )
    if origin in ("explicit", "separate"):
        local.write_text("{}", encoding="utf-8")
    config = {
        "browser": {
            "remoteEndpoint": "ws://other",
            "contextOptions": {"locale": "ja-JP"},
            "initScript": ["setup.js"],
        },
        "timeouts": {"action": 500},
    }
    source.write_text(json.dumps(config), encoding="utf-8-sig")
    options = {"explicit": [f"--config={custom}"], "separate": ["--config", str(custom)]}
    args = ["-s=sample", "open", *options.get(origin, []), "about:blank"]

    def run(command: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        forwarded = command[len(CLI) :]
        if "--config" in forwarded:
            path = Path(forwarded[forwarded.index("--config") + 1])
        else:
            flag = next(arg for arg in forwarded if arg.startswith("--config="))
            path = Path(flag.partition("=")[2])
        merged = json.loads(path.read_text(encoding="utf-8"))
        assert merged["browser"]["remoteEndpoint"] == ENDPOINT
        assert merged["browser"]["initScript"] == [str(source.parent / "setup.js")]
        assert merged["browser"]["contextOptions"] == {"locale": "ja-JP"}
        assert merged["timeouts"] == {"action": 500}
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["playwright-cli", *args]) == 0
    assert json.loads(source.read_text(encoding="utf-8-sig")) == config


@pytest.mark.parametrize(
    ("browser_section", "key"),
    [("", "browser.remoteEndpoint"), ("[browser]", "remoteEndpoint")],
)
def test_open_overrides_ini_endpoint_without_changing_other_sections(
    server: Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser_section: str, key: str
) -> None:
    source = tmp_path / "config.ini"
    content = f"{browser_section}\n{key}=ws://other\n[timeouts]\naction=500\n"
    source.write_text(content, encoding="utf-8")

    def run(command: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        path = Path(command[-1].removeprefix("--config="))
        merged = ConfigParser(strict=False)
        merged.read_string("[root]\n" + path.read_text(encoding="utf-8"))
        assert merged["browser" if browser_section else "root"][key] == ENDPOINT
        assert merged["timeouts"]["action"] == "500"
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["playwright-cli", "open", f"--config={source}"]) == 0
    assert source.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("error", [serve.ServeError("failed\nto start"), TimeoutError("timed out")])
def test_server_failure_reports_one_line_without_running_cli(
    server: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    server.side_effect = error
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)

    assert cli.main(["playwright-cli", "open"]) == 1
    run.assert_not_called()
    out, err = capsys.readouterr()
    assert out == ""
    assert len(err.splitlines()) == 1
    assert " ".join(str(error).split()) in err


def test_interrupted_start_returns_signal_exit_code(server: Mock) -> None:
    server.side_effect = SignalInterrupted(signal.SIGTERM)
    assert cli.main(["playwright-cli", "open"]) == 143
