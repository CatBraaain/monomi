import re
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Literal

SKILL_NAME = "monomi-browse"
SKILLS_DIR = Path(__file__).with_name("skills")
BUNDLES = {
    "cli": (SKILL_NAME, "SKILL.md"),
    "mcp": ("mcp", "SKILL.mcp.md"),
}


def load_skill(target: Literal["cli", "mcp"]) -> dict[str, str]:
    directory, entry = BUNDLES[target]
    root = SKILLS_DIR / directory
    return read_skill_files(root, entry) | read_attribution(root)


def read_attribution(root: Traversable) -> dict[str, str]:
    return {name: _read_text(root.joinpath(name)) for name in ("LICENSE", "NOTICE")}


def read_skill_files(root: Traversable, entry: str = "SKILL.md") -> dict[str, str]:
    try:
        sources = {"SKILL.md": root.joinpath(entry)}
        sources.update(_reference_files(root.joinpath("references")))
    except OSError as error:
        raise OSError(f"cannot list skill files at {root}: {error}") from error

    contents = {name: _read_text(source) for name, source in sources.items()}
    for reference in re.findall(r"\]\((references/[^)\s#]+)(?:#[^)\s]*)?\)", contents["SKILL.md"]):
        if reference not in sources:
            raise OSError(
                f"cannot read skill file {root.joinpath(reference)}: "
                f"referenced by {root.joinpath(entry)} but not found"
            )
    return contents


def _read_text(source: Traversable) -> str:
    try:
        return source.read_text(encoding="utf-8")
    except OSError as error:
        raise OSError(f"cannot read skill file {source}: {error}") from error
    except UnicodeError as error:
        raise ValueError(f"cannot decode skill file {source}: {error}") from error


def _reference_files(directory: Traversable, prefix: str = "references") -> dict[str, Traversable]:
    if not directory.is_dir():
        raise FileNotFoundError(f"reference directory not found: {directory}")
    result = {}
    for child in sorted(directory.iterdir(), key=lambda entry: entry.name):
        name = f"{prefix}/{child.name}"
        if child.is_dir():
            result.update(_reference_files(child, name))
        elif child.is_file():
            result[name] = child
    return result
