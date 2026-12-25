"""Build twice from a minimal source set, compare bytes and verify a fresh install."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path, PurePosixPath

from release_check import classify
from verify_sdk_package import PACKAGE, exercise, verify

ROOT = Path(__file__).resolve().parents[1]
EPOCH = 1704067200
INPUTS = PACKAGE | {"pyproject.toml", "LICENSE", "docs/SDK.md"}
GENERATED = {"README.md", "PKG-INFO", "setup.cfg"} | {
    "pulso_desktop_sdk.egg-info/" + name
    for name in ("PKG-INFO", "SOURCES.txt", "dependency_links.txt", "top_level.txt")
}


def canonical_sdist(path: Path) -> bytes:
    """Keep backend-produced files and metadata. Normalize tar/gzip envelope only."""
    buf = io.BytesIO()
    prefix = path.name.removesuffix(".tar.gz") + "/"
    seen = set()
    with tarfile.open(path) as src, tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as out:
        for item in sorted(src.getmembers(), key=lambda i: i.name):
            if item.isdir():
                continue
            name = item.name.removeprefix(prefix)
            if (not item.isfile() or not item.name.startswith(prefix) or name in seen
                    or ".." in PurePosixPath(name).parts or "\\" in name or ":" in name
                    or name not in INPUTS | GENERATED or item.size > 2 * 1024 * 1024):
                raise ValueError("unreviewed source distribution content")
            data = src.extractfile(item).read()
            if name in INPUTS or name == "README.md":
                source = ROOT / ("docs/SDK.md" if name == "README.md" else name)
                if data != source.read_text(encoding="utf-8").encode("utf-8"):
                    raise ValueError(f"source distribution drift: {name}")
            if name == "setup.cfg" and data.splitlines() != [b"[egg_info]", b"tag_build = ", b"tag_date = 0", b""]:
                raise ValueError("unexpected generated build settings")
            seen.add(name)
            clean = tarfile.TarInfo(item.name)
            clean.mtime = EPOCH
            clean.size = item.size
            clean.mode = 0o644
            out.addfile(clean, io.BytesIO(data))
    if seen != INPUTS | GENERATED:
        raise ValueError("incomplete source distribution")
    return gzip.compress(buf.getvalue(), compresslevel=9, mtime=EPOCH)


def build(root: Path) -> dict[str, bytes]:
    for name in sorted(INPUTS):
        source = ROOT / name
        if source.is_symlink() or not source.resolve().is_relative_to(ROOT):
            raise ValueError("invalid source path")
        data = source.read_text(encoding="utf-8")
        if any(classify(name, line) for line in data.splitlines()):
            raise ValueError("review source content before packaging")
        output = root / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(data, encoding="utf-8", newline="\n")
    (root / "README.md").write_bytes((root / "docs/SDK.md").read_bytes())
    env = {**os.environ, "SOURCE_DATE_EPOCH": str(EPOCH), "PYTHONHASHSEED": "0"}
    subprocess.run([sys.executable, "-I", "-m", "build", "--no-isolation", "--sdist"],
                   check=True, cwd=root, env=env, timeout=120, stdout=subprocess.DEVNULL)
    (sdist,) = (root / "dist").glob("*.tar.gz")
    data = canonical_sdist(sdist)
    sdist.write_bytes(data)
    # Build the wheel from the exact sdist the consumer receives.
    subprocess.run([sys.executable, "-I", "-m", "pip", "wheel", "--no-cache-dir", "--no-index",
                    "--no-build-isolation", "--no-deps", str(sdist), "-w", "dist"],
                   check=True, cwd=root, env=env, timeout=120, stdout=subprocess.DEVNULL)
    (wheel,) = (root / "dist").glob("*.whl")
    return {sdist.name: data, wheel.name: wheel.read_bytes()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--wheelhouse", type=Path, help="also test direct sdist installation with offline build wheels")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        artifacts = build(root / "one")
        if build(root / "two") != artifacts:
            raise RuntimeError("two builds produced different bytes")
        (wheel,) = (root / "one" / "dist").glob("*.whl")
        result = verify(wheel)
        if args.wheelhouse is not None:
            (sdist,) = wheel.parent.glob("*.tar.gz")
            project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
            source_result = exercise(sdist, project, wheelhouse=args.wheelhouse)
            print(f"Direct sdist consumer: {source_result['passed']}/{source_result['trials']}")
    args.output.mkdir(parents=True, exist_ok=False)
    sums = []
    for name, data in sorted(artifacts.items()):
        (args.output / name).write_bytes(data)
        sums.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
    (args.output / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="ascii", newline="\n")
    print(*sums, sep="\n")
    print(f"Builds matched. Clean consumer checks: {result['passed']}/{result['trials']}")


if __name__ == "__main__":
    main()
