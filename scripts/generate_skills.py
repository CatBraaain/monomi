import json
import re
import shlex
import tomllib
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from typing import Literal

from monomi.browse_skill import BUNDLES, SKILL_NAME, SKILLS_DIR, read_attribution, read_skill_files

_NOTICE = "Adapted by monomi from Microsoft Playwright under the Apache License 2.0.\n\n"

_FENCE = re.compile(r"(?ms)^```([^\n]*)\n(.*?)^```[ \t]*$")
_INLINE = re.compile(r"`playwright-cli(?: ([^`\n]+))?`")
_COMMAND = re.compile(
    r"(?m)^(?P<prefix>[ \t]*(?:> )?(?:[A-Za-z_][A-Za-z_0-9]*=\$\()?)playwright-cli(?=\s|$)"
)
_COMMAND_NAME = re.compile(r"(?<![\w./-])playwright-cli(?![\w/-])")


def main() -> None:
    for path, content in generated_files().items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def generated_files() -> dict[Path, bytes]:
    manifest = Path(__file__).resolve().parents[1] / "pyproject.toml"
    dependencies = tomllib.loads(manifest.read_text(encoding="utf-8"))["project"]["dependencies"]
    validate_playwright_pin(dependencies, version("playwright"))

    attribution = read_attribution(files("playwright").joinpath("driver/package"))
    generated = {}
    for target in ("cli", "mcp"):
        directory, entry = BUNDLES[target]
        contents = render_skill(target)
        contents[entry] = contents.pop("SKILL.md")
        for name, content in (contents | attribution).items():
            generated[SKILLS_DIR / directory / name] = content.encode("utf-8")
    return generated


def validate_playwright_pin(dependencies: list[str], installed: str) -> None:
    requirements = [
        requirement.strip()
        for requirement in dependencies
        if re.match(r"\s*playwright(?![\w.-])", requirement, re.IGNORECASE)
    ]
    if len(requirements) != 1 or not re.fullmatch(
        rf"playwright\s*==\s*{re.escape(installed)}", requirements[0], re.IGNORECASE
    ):
        raise ValueError(
            f"Expected playwright=={installed} in pyproject.toml, found {requirements}"
        )


def render_skill(target: Literal["cli", "mcp"]) -> dict[str, str]:
    if target not in BUNDLES:
        raise ValueError(f"unknown skill target: {target}")

    root = files("playwright").joinpath("driver/package/lib/tools/skills/playwright-cli")
    rendered = {}
    for name, content in read_skill_files(root).items():
        try:
            converted = _render_file(name, content, target)
            if name != "SKILL.md" and converted != content:
                converted = _NOTICE + converted
            rendered[name] = converted
        except ValueError as error:
            raise ValueError(f"cannot convert skill file {root.joinpath(name)}: {error}") from error
    return rendered


def _remove_section(content: str, heading: str) -> str:
    level = len(heading) - len(heading.lstrip("#"))
    pattern = rf"(?ms)^{re.escape(heading)}\n.*?(?=^#{{2,{level}}} |\Z)"
    return re.sub(pattern, "", content)


def _render_file(name: str, content: str, target: Literal["cli", "mcp"]) -> str:
    if name == "SKILL.md":
        if not re.search(r"\A---\nname: playwright-cli\n.*?\n---\n", content, re.DOTALL):
            raise ValueError("expected playwright-cli skill frontmatter")
        if not re.search(r"(?m)^# Browser Automation with playwright-cli$", content):
            raise ValueError("expected browser automation heading")
        content = _remove_section(content, "## Installation")
        if target == "mcp":
            content = _remove_section(content, "## URLs with `&` on Windows")
        content = re.sub(
            r"(?ms)^# Use specific browser when creating session\n.*?(?=^# Connect to browser via Playwright Extension)",
            "",
            content,
        )
        content = content.replace("name: playwright-cli", f"name: {SKILL_NAME}", 1)
        content = re.sub(
            r"^allowed-tools:.*\n",
            "",
            content,
            count=1,
            flags=re.MULTILINE,
        )
        intro = (
            "The `open` command connects to the shared, persistent browser. "
            "Use the same session name for each operation on the same page; "
            "without a name, use the default session. `close` closes the selected session.\n"
        )
        if target == "mcp":
            intro += (
                "Examples show the `browse` tool followed by its JSON input. "
                "Handle stdout in the caller; shell commands shown separately run in a shell.\n"
            )
        content = re.sub(
            r"(?m)^# Browser Automation with playwright-cli$",
            rf"# Browser Automation\n\n{_NOTICE}{intro}",
            content,
            count=1,
        )
        content = content.replace(
            '# create new browser session named "mysession" with persistent profile\n'
            "playwright-cli -s=mysession open example.com --persistent\n"
            "# same with manually specified profile directory (use when requested explicitly)\n"
            "playwright-cli -s=mysession open example.com --profile=/path/to/profile",
            '# open a session named "mysession"\nplaywright-cli -s=mysession open example.com',
        )
    elif name == "references/session-management.md":
        content = _remove_section(content, "### Persistent Profile")
        content = content.replace(
            "# Open with specific browser\n"
            "playwright-cli open https://example.com --browser=firefox\n\n"
            "# Open in headed mode\n"
            "playwright-cli open https://example.com --headed\n\n"
            "# Open with persistent profile\n"
            "playwright-cli open https://example.com --persistent\n",
            "",
        )
        if target == "mcp":
            content = content.replace(
                "Set a default browser session name via environment variable:",
                "Set a default browser session name in the MCP server environment before starting it:",
            )

    content = content.replace("# open new browser", "# open a browser session")
    content = content.replace("# close the browser", "# close the session")
    content = content.replace("# Close the browser", "# Close the session")
    content = content.replace(
        "# Stop a browser session (close the browser)", "# Close a browser session"
    )
    content = content.replace("# stop the default browser", "# close the default session")
    content = content.replace("# stop a named browser", "# close a named session")
    content = content.replace("# Stops default browser", "# Closes the default session")
    content = content.replace("# Start all browsers", "# Open all sessions")
    content = content.replace("# Stop browsers when done", "# Close sessions when done")
    content = content.replace("# Close all browsers", "# Close all sessions")
    content = content.replace(
        "# Forcefully kill all browser processes", "# Forcefully stop all sessions"
    )
    if target == "cli":
        return _COMMAND_NAME.sub("monomi browse", content)

    content = content.replace(
        "Use it to pipe command output into other tools.",
        "Use the returned stdout as input to other tools.",
    )
    content = content.replace(
        "// Generated code from playwright-cli session:",
        "// Generated code from browse session:",
    )
    content = content.replace(
        "3) Use playwright-cli run-code --filename your-script.js",
        "3) Use `playwright-cli run-code --filename your-script.js`",
    )
    parts = []
    previous = 0
    for match in _FENCE.finditer(content):
        parts.append(_render_prose(content[previous : match.start()]))
        language, body = match.group(1), match.group(2)
        if language in ("bash", "batch", "powershell") and _COMMAND.search(body):
            body = _render_commands(body)
            body = body.replace("#!/bin/bash\n", "")
            body = re.sub(r"(?m)^wait$", "# Wait for the calls to finish.", body)
            language = "text"
        parts.append(f"```{language}\n{body}```")
        previous = match.end()
    parts.append(_render_prose(content[previous:]))
    return "".join(parts)


def _render_prose(content: str) -> str:
    def replace(match: re.Match[str]) -> str:
        if match.group(1) is None:
            return "`browse`"
        return f"`browse` with `{_json_input(match.group(1))}`"

    return _COMMAND_NAME.sub("browse", _INLINE.sub(replace, content))


def _json_input(command: str) -> str:
    try:
        args = shlex.split(command, comments=False, posix=True)
    except ValueError as error:
        raise ValueError(f"invalid command {command!r}: {error}") from error
    return json.dumps({"args": args}, ensure_ascii=False, separators=(",", ":"))


def _command_text(content: str, start: int, in_substitution: bool) -> tuple[str, int]:
    result = []
    quote = ""
    index = start
    while index < len(content):
        char = content[index]
        if char == "\\" and quote != "'" and index + 1 < len(content):
            following = content[index + 1]
            if quote == '"' and following in "$`":
                result.append(following)
            else:
                result.extend((char, following))
            index += 2
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif (
            char in "\n|&;<>"
            or (in_substitution and char == ")")
            or (char == "#" and (index == start or content[index - 1].isspace()))
        ):
            break
        result.append(char)
        index += 1
    if quote:
        raise ValueError(f"unterminated {quote} quote in command: {content[start : start + 100]!r}")
    return "".join(result).strip(), index


def _render_commands(content: str) -> str:
    result = []
    position = 0
    while match := _COMMAND.search(content, position):
        result.append(content[position : match.start()])
        prefix = match.group("prefix")
        substitution = "=$(" in prefix
        start = match.end()
        command, end = _command_text(content, start, substitution)
        call = f"browse {_json_input(command)}"
        line_end = content.find("\n", end)
        if line_end == -1:
            line_end = len(content)
        suffix = content[end:line_end].strip()
        if substitution:
            if not suffix.startswith(")"):
                raise ValueError(f"unclosed command substitution: {prefix}{command}{suffix}")
            variable = prefix.strip().partition("=")[0]
            suffix = f"# Store stdout in {variable}." + suffix[1:]
        elif suffix.startswith(("|", ">", "<")):
            suffix = f"# Handle stdout with shell: {suffix}"
        elif suffix.startswith("&"):
            suffix = "# Start this call concurrently." + suffix[1:]
        if suffix:
            call += f"  {suffix}"
        result.append(prefix[: len(prefix) - len(prefix.lstrip())] + call)
        position = line_end
    result.append(content[position:])
    return "".join(result)


if __name__ == "__main__":
    main()
