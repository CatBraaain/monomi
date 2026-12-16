import json
import os
import subprocess
import sys
from collections.abc import Sequence
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile


def run_playwright_cli(args: tuple[str, ...]) -> int:
    config_option = _open_config_option(args)
    if config_option is None:
        return _run_cli(args)

    from stealthserp.serve import ensure_server
    from stealthserp.signals import SignalInterrupted

    try:
        endpoint = ensure_server(stderr=StringIO())
    except SignalInterrupted as interrupted:
        return interrupted.exit_code

    option = args[config_option]
    source = _config_path(option)
    content = source.read_text(encoding="utf-8-sig") if source else "{}"
    if source and (source.suffix == ".ini" or not content.lstrip().startswith("{")):
        config = _ini_with_endpoint(content, endpoint)
        has_init_paths = "initPage" in content or "initScript" in content
        directory = source.parent if has_init_paths else None
        suffix = ".ini"
    else:
        config = _json_with_endpoint(content, source, endpoint)
        directory = None
        suffix = ".json"

    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, suffix=suffix, delete_on_close=False
    ) as temp:
        temp.write(config)
        temp.close()
        forwarded = list(args)
        forwarded[config_option] = (
            ["--config", temp.name] if len(option) == 2 else [f"--config={temp.name}"]
        )
        return _run_cli(forwarded)


def _run_cli(args: Sequence[str]) -> int:
    return subprocess.run(
        [sys.executable, "-m", "playwright", "cli", *args], check=False
    ).returncode


def _open_config_option(args: tuple[str, ...]) -> slice | None:
    positionals: list[str] = []
    config = slice(0, 0)
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            positionals.extend(args[index:])
            break
        if not arg.startswith("-") or arg == "-":
            positionals.append(arg)
            continue

        name, equals, _ = arg.partition("=")
        if name in ("-s", "--session", "--browser", "--device", "--profile", "--config"):
            start = index - 1
            if not equals and index < len(args) and not args[index].startswith("-"):
                index += 1
            if name == "--config":
                config = slice(start, index)
        elif name == "--no-config":
            config = slice(index - 1, index)
        elif name in ("--raw", "--json", "--headed", "--mobile", "--persistent"):
            if equals:
                return None
            if index < len(args) and args[index] in ("true", "false"):
                index += 1
        elif not name.startswith(("--no-", "-s")):
            return None

    if positionals[:1] == ["open"] and len(positionals) <= 2:
        return config
    return None


def _config_path(option: tuple[str, ...]) -> Path | None:
    if option:
        path = option[1] if len(option) == 2 else option[0].partition("=")[2]
        if path:
            return Path(path)
    local = Path(".playwright/cli.config.json")
    if local.exists():
        return local
    env_path = os.environ.get("PLAYWRIGHT_MCP_CONFIG")
    return Path(env_path) if env_path else None


def _json_with_endpoint(content: str, source: Path | None, endpoint: str) -> str:
    config = json.loads(content)
    browser = config.setdefault("browser", {})
    browser.update(browserName="firefox", remoteEndpoint=endpoint)
    if source:
        for key in ("initPage", "initScript"):
            if isinstance(browser.get(key), list):
                browser[key] = [os.path.abspath(source.parent / path) for path in browser[key]]
    return json.dumps(config)


def _ini_with_endpoint(content: str, endpoint: str) -> str:
    lines = content.splitlines()
    sections = [i for i, line in enumerate(lines) if line.startswith("[")]
    if any(lines[i].startswith(("[browser]", "[browser.")) for i in sections):
        return f"{content}\n[browser]\nbrowserName=firefox\nremoteEndpoint={endpoint}\n"
    first_section = sections[0] if sections else len(lines)
    lines.insert(first_section, f"browser.browserName=firefox\nbrowser.remoteEndpoint={endpoint}")
    return "\n".join(lines)
