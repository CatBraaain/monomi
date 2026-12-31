import json
import re
from importlib.resources import files
from pathlib import Path
from typing import Literal

import pytest

from monomi.browse_skill import SKILLS_DIR
from scripts import generate_skills as browse_skill


def test_managed_skills_match_the_pinned_playwright_generation() -> None:
    expected = browse_skill.generated_files()
    managed = {path for path in SKILLS_DIR.rglob("*") if path.is_file()}
    assert managed == expected.keys()
    for path, content in expected.items():
        assert path.read_bytes() == content, path


@pytest.mark.parametrize(
    "dependencies",
    [
        [],
        ["playwright>=1.62.0"],
        ["playwright==1.62.*"],
        ["playwright==1.61.0"],
        ["playwright==1.62.0", "playwright==1.61.0"],
    ],
)
def test_generation_rejects_missing_loose_or_mismatched_pins(dependencies: list[str]) -> None:
    with pytest.raises(ValueError, match=r"playwright==1\.62\.0"):
        browse_skill.validate_playwright_pin(dependencies, "1.62.0")


@pytest.fixture
def source_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "driver/package/lib/tools/skills/playwright-cli"
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_text(
        "---\nname: playwright-cli\ndescription: Browser actions.\n---\n"
        "\n# Browser Automation with playwright-cli\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(browse_skill, "files", lambda _: tmp_path)
    return root


def test_bundled_skill_exposes_every_file_and_preserves_reference_links() -> None:
    root = files("playwright").joinpath("driver/package/lib/tools/skills/playwright-cli")
    expected = {"SKILL.md"} | {
        f"references/{entry.name}" for entry in root.joinpath("references").iterdir()
    }
    assert len(expected) == 10
    for target in ("cli", "mcp"):
        rendered = browse_skill.render_skill(target)
        assert rendered.keys() == expected
        assert rendered["SKILL.md"].startswith("---\nname: monomi-browse\n")
        assert "allowed-tools:" not in rendered["SKILL.md"]
        assert "shared, persistent browser" in rendered["SKILL.md"]
        assert "same session name" in rendered["SKILL.md"]
        for name in expected - {"SKILL.md"}:
            assert f"]({name})" in rendered["SKILL.md"]
        assert ".playwright-cli/" in rendered["SKILL.md"]
        assert "npm install -g @playwright/cli" not in rendered["SKILL.md"]
        assert "## Installation" not in rendered["SKILL.md"]
        for name, content in rendered.items():
            assert "# Close the browser" not in content, name
            assert len(re.findall(r"(?m)^```", content)) % 2 == 0, name
            assert not re.search(r"(?m)^playwright-cli(?:\s|$)", content), name
            assert not re.search(r"(?m)^.*\bopen\b[^\n]*--browser(?:=|\s)", content), name


def test_every_mcp_command_has_a_json_argument_array() -> None:
    rendered = browse_skill.render_skill("mcp")
    for name, content in rendered.items():
        calls = [
            line.strip() for line in content.splitlines() if line.strip().startswith("browse {")
        ]
        assert calls, name
        for call in calls:
            payload, _ = json.JSONDecoder().raw_decode(call.removeprefix("browse "))
            assert list(payload) == ["args"], name
            assert isinstance(payload["args"], list), name
            assert all(isinstance(arg, str) for arg in payload["args"]), name


def test_cli_preserves_shell_operations_and_original_arguments() -> None:
    rendered = browse_skill.render_skill("cli")
    skill = rendered["SKILL.md"]
    assert 'monomi browse fill e5 "user@example.com"  --submit' in skill
    assert 'monomi browse --raw eval "JSON.stringify(performance.timing)" | jq ' in skill
    assert "TOKEN=$(monomi browse --raw cookie-get session_id)" in skill
    assert "monomi browse --raw snapshot > before.yml" in skill
    assert 'monomi browse click "#main > button.submit"' in skill
    assert "monomi browse attach --cdp=chrome" in rendered["references/session-management.md"]


def test_mcp_converts_real_examples_and_explains_stdout_handling() -> None:
    rendered = browse_skill.render_skill("mcp")
    skill = rendered["SKILL.md"]
    assert 'browse {"args":["fill","e5","user@example.com","--submit"]}' in skill
    assert 'browse {"args":["click","#main > button.submit"]}' in skill
    assert 'browse {"args":["--raw","snapshot"]}  # Handle stdout with shell: > before.yml' in skill
    assert "# Handle stdout with shell: | jq " in skill
    assert "# Store stdout in TOKEN." in skill
    assert 'browse {"args":["-s=mysession","click","e6"]}' in skill
    assert (
        'browse {"args":["attach","--cdp=chrome"]}' in rendered["references/session-management.md"]
    )
    assert (
        '`browse` with `{"args":["generate-locator","<target>"]}`'
        in rendered["references/test-generation.md"]
    )
    assert (
        '`browse` with `{"args":["run-code","--filename","your-script.js"]}`'
        in rendered["references/video-recording.md"]
    )
    assert "## URLs with `&` on Windows" not in skill
    session_guide = rendered["references/session-management.md"]
    assert (
        'browse {"args":["open","https://example.com","--config=.playwright/my-cli.json"]}'
        in session_guide
    )
    assert "# Wait for the calls to finish." in session_guide
    assert "#!/bin/bash" not in session_guide


def test_multiline_source_argument_is_converted_to_one_json_string() -> None:
    content = browse_skill.render_skill("mcp")["references/request-mocking.md"]
    call = next(line for line in content.splitlines() if '"run-code"' in line)
    args = json.loads(call.removeprefix("browse "))["args"]
    assert args == [
        "run-code",
        (
            "async page => {\n"
            "  await page.route('**/api/login', route => {\n"
            "    const body = route.request().postDataJSON();\n"
            "    if (body.username === 'admin') {\n"
            "      route.fulfill({ body: JSON.stringify({ token: 'mock-token' }) });\n"
            "    } else {\n"
            "      route.fulfill({ status: 401, body: JSON.stringify({ error: 'Invalid' }) });\n"
            "    }\n"
            "  });\n"
            "}"
        ),
    ]


def test_mcp_decodes_shell_escapes_and_preserves_quoted_operators() -> None:
    content = browse_skill.render_skill("mcp")["references/running-code.md"]
    call = next(line for line in content.splitlines() if "https://example.com/page/" in line)
    args = json.loads(call.removeprefix("browse "))["args"]
    assert "`https://example.com/page/${i}`" in args[1]
    assert "\\`" not in args[1]
    assert "\\${i}" not in args[1]


def test_files_are_read_again_and_new_reference_is_included(
    source_root: Path,
) -> None:
    ref = source_root / "references/nested/extra.md"
    ref.parent.mkdir()
    ref.write_text("```bash\nplaywright-cli future-command 'one | > two'\n```\n", encoding="utf-8")
    first = browse_skill.render_skill("mcp")
    assert 'browse {"args":["future-command","one | > two"]}' in first["references/nested/extra.md"]
    ref.write_text("Changed", encoding="utf-8")
    assert browse_skill.render_skill("cli")["references/nested/extra.md"] == "Changed"


def test_shell_pipeline_is_not_part_of_mcp_args(source_root: Path) -> None:
    ref = source_root / "references/example.md"
    ref.write_text(
        '```bash\nplaywright-cli future --value="a | b > c" | grep result\n'
        "playwright-cli goto https://example.com/#fragment # comment\n```\n",
        encoding="utf-8",
    )
    cli = browse_skill.render_skill("cli")["references/example.md"]
    mcp = browse_skill.render_skill("mcp")["references/example.md"]
    assert 'monomi browse future --value="a | b > c" | grep result' in cli
    assert 'browse {"args":["future","--value=a | b > c"]}' in mcp
    assert "# Handle stdout with shell: | grep result" in mcp
    assert 'browse {"args":["goto","https://example.com/#fragment"]}  # comment' in mcp


def test_open_options_in_other_command_arguments_are_preserved(source_root: Path) -> None:
    ref = source_root / "references/example.md"
    ref.write_text(
        '```bash\nplaywright-cli fill e1 "open --browser=firefox"\n'
        "playwright-cli fill e2 'open --browser=firefox'\n```\n",
        encoding="utf-8",
    )
    cli = browse_skill.render_skill("cli")["references/example.md"]
    mcp = browse_skill.render_skill("mcp")["references/example.md"]
    assert 'monomi browse fill e1 "open --browser=firefox"' in cli
    assert "monomi browse fill e2 'open --browser=firefox'" in cli
    assert 'browse {"args":["fill","e1","open --browser=firefox"]}' in mcp
    assert 'browse {"args":["fill","e2","open --browser=firefox"]}' in mcp


def test_quoted_shell_escapes_are_preserved_in_mcp_args(source_root: Path) -> None:
    ref = source_root / "references/example.md"
    ref.write_text(
        r"""```bash
playwright-cli run-code "say \"hi\" with \$x and \`ticks\`"
playwright-cli fill e1 '\$x'
```
""",
        encoding="utf-8",
    )
    mcp = browse_skill.render_skill("mcp")["references/example.md"]
    calls = [
        line.removeprefix("browse ") for line in mcp.splitlines() if line.startswith("browse {")
    ]
    assert json.loads(calls[0])["args"] == ["run-code", 'say "hi" with $x and `ticks`']
    assert json.loads(calls[1])["args"] == ["fill", "e1", r"\$x"]


@pytest.mark.parametrize("target", ["cli", "mcp"])
def test_missing_linked_reference_reports_target_and_cause(
    source_root: Path, target: Literal["cli", "mcp"]
) -> None:
    skill = source_root / "SKILL.md"
    skill.write_text(
        skill.read_text(encoding="utf-8")
        + "\n[available](references/available.md)\n[missing](references/missing.md)\n",
        encoding="utf-8",
    )
    (source_root / "references/available.md").write_text("available", encoding="utf-8")
    with pytest.raises(
        OSError, match=r"references/missing\.md.*referenced by.*SKILL\.md.*not found"
    ):
        browse_skill.render_skill(target)


def test_missing_source_reports_path_and_cause(source_root: Path) -> None:
    (source_root / "SKILL.md").unlink()
    with pytest.raises(OSError, match=r"SKILL\.md.*No such file"):
        browse_skill.render_skill("cli")


def test_invalid_frontmatter_reports_source_and_cause(source_root: Path) -> None:
    (source_root / "SKILL.md").write_text("missing frontmatter", encoding="utf-8")
    with pytest.raises(ValueError, match=r"SKILL\.md.*frontmatter"):
        browse_skill.render_skill("cli")


def test_bad_encoding_reports_source_and_cause(source_root: Path) -> None:
    (source_root / "references/bad.md").write_bytes(b"\xff")
    with pytest.raises(ValueError, match=r"bad\.md.*decode"):
        browse_skill.render_skill("mcp")


def test_invalid_shell_example_reports_source_and_cause(source_root: Path) -> None:
    (source_root / "references/bad.md").write_text(
        '```bash\nplaywright-cli fill "unclosed\n```\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match=r"bad\.md.*unterminated"):
        browse_skill.render_skill("mcp")
