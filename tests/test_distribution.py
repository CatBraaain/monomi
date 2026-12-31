import subprocess
import sys
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

import pytest


def test_distribution_licenses_and_wheel_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[1]
    monkeypatch.delenv("PYTHONPATH", raising=False)
    subprocess.run(["uv", "build", "--out-dir", tmp_path], cwd=root, check=True)
    (sdist,) = tmp_path.glob("*.tar.gz")
    (wheel,) = tmp_path.glob("*.whl")
    package = sdist.name.removesuffix(".tar.gz")
    with tarfile.open(sdist) as source, zipfile.ZipFile(wheel) as binary:
        wheel_metadata = BytesParser().parsebytes(binary.read(f"{package}.dist-info/METADATA"))
        dependencies = wheel_metadata.get_all("Requires-Dist", [])
        assert "camoucat==0.5.12" in dependencies
        assert "playwright==1.62.0" in dependencies

        package_info = source.extractfile(f"{package}/PKG-INFO")
        assert package_info is not None
        sdist_metadata = BytesParser().parsebytes(package_info.read())
        license_files = {
            "LICENSE",
            "src/monomi/skills/monomi-browse/LICENSE",
            "src/monomi/skills/monomi-browse/NOTICE",
        }
        for metadata in (sdist_metadata, wheel_metadata):
            assert metadata["License-Expression"] == "MIT AND Apache-2.0"
            assert set(metadata.get_all("License-File", [])) == license_files
        for name in license_files:
            expected = (root / name).read_bytes()
            entry = source.extractfile(f"{package}/{name}")
            assert entry is not None and entry.read() == expected
            assert binary.read(f"{package}.dist-info/licenses/{name}") == expected

        skills = root / "src/monomi/skills"
        for path in skills.rglob("*"):
            if path.is_file():
                name = path.relative_to(root / "src").as_posix()
                entry = source.extractfile(f"{package}/src/{name}")
                assert entry is not None and entry.read() == path.read_bytes()
                assert binary.read(name) == path.read_bytes()

    command = ["uvx", "--isolated", "--python", sys.executable, "--from", wheel, "monomi"]
    help_result = subprocess.run(
        [*command, "--help"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert help_result.stdout.startswith("usage: monomi search")

    # Load the browser dependencies without launching a browser or making a request.
    fetch = subprocess.run(
        [*command, "fetch", "ftp://example.com/"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert fetch.returncode == 1
    assert fetch.stderr.strip().endswith("expected an absolute http or https URL")
