"""Validate the wheel and exercise it in an isolated, dependency-free install."""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import venv
import zipfile
from email.parser import BytesParser
from pathlib import Path

PACKAGE = {"pulso_sdk/py.typed", "pulso_sdk/agent.py", "pulso_sdk/broker.py", "pulso_sdk/mcp.py", "pulso_core.py",
           "pulso_sdk/__init__.py", "pulso_sdk/__main__.py", "pulso_sdk/computer_use.py", "pulso_sdk/session.py",
           "pulso_sdk/simulator.py", "pulso_sdk/benchmark.py", "pulso_sdk/anthropic_computer_use.py"}


def check_wheel(wheel: Path) -> dict:
    """Match the exact payload and RECORD to this trusted checkout before installation."""
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    stem = f"pulso_desktop_sdk-{project['version']}"
    prefix = stem + ".dist-info/"
    record = prefix + "RECORD"
    expected = PACKAGE | {prefix + name for name in (
        "METADATA", "WHEEL", "RECORD", "top_level.txt", "licenses/LICENSE"
    )}
    with zipfile.ZipFile(wheel) as z:
        names = z.namelist()
        if (wheel.name != stem + "-py3-none-any.whl" or len(names) != len(expected)
                or set(names) != expected or sum(f.file_size for f in z.infolist()) > 2 * 1024 * 1024):
            raise ValueError("unexpected wheel name, size or payload")
        rows = list(csv.reader(io.StringIO(z.read(record).decode("utf-8"))))
        if len(rows) != len(expected) or any(len(row) != 3 for row in rows) or {row[0] for row in rows} != expected:
            raise ValueError("incomplete or duplicate RECORD entries")
        for name, digest, size in rows:
            if name == record:
                if digest or size:
                    raise ValueError("invalid RECORD self reference")
                continue
            data = z.read(name)
            encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode("ascii").rstrip("=")
            if digest != "sha256=" + encoded or size != str(len(data)):
                raise ValueError("wheel RECORD mismatch")
            if name in PACKAGE or name == prefix + "licenses/LICENSE":
                source = root / (name if name in PACKAGE else "LICENSE")
                if data != source.read_text(encoding="utf-8").encode("utf-8"):
                    raise ValueError(f"unreviewed wheel content: {name}")
        info = BytesParser().parsebytes(z.read(prefix + "METADATA"))
        if (info.get_all("Name") != ["pulso-desktop-sdk"] or info.get_all("Requires-Dist")
                or info.get_all("Version") != [project["version"]] or info.get_all("License-Expression") != ["MIT"]
                or info.get_all("Requires-Python") != [project["requires-python"]]
                or info.get_all("License-File") != ["LICENSE"]):
            raise ValueError("unexpected distribution or runtime dependency")
    return project


def verify(wheel: Path) -> dict:
    return exercise(wheel, check_wheel(wheel))


def exercise(artifact: Path, project: dict, *, wheelhouse: Path | None = None) -> dict:
    """Install a locally verified archive. Keep build tools outside the consumer."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = root / "venv"
        venv.EnvBuilder(with_pip=False).create(env)
        python = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        pip = [sys.executable, "-I", "-m", "pip", "--isolated", "--python", str(python)]
        archive = shutil.copy2(artifact, root)
        links = ["--find-links", str(wheelhouse.resolve())] if wheelhouse is not None else []
        subprocess.run([*pip, "install", "--no-cache-dir", "--no-deps", "--no-index", *links, str(archive)],
                       cwd=root, check=True, timeout=120)
        subprocess.run([*pip, "check"], cwd=root, check=True, timeout=30)
        subprocess.run([str(python), "-I", "-c",
                        "import sys, pathlib, importlib.metadata as m, pulso_sdk, pulso_core; "
                        "d, = m.distributions(); print('Only distribution:', d.name, d.version); "
                        "assert d.name == 'pulso-desktop-sdk' and not d.requires; "
                        # Windows runners can use an 8.3 alias for the venv's parent.
                        "prefix = pathlib.Path(sys.prefix).resolve(strict=True); "
                        "assert all(pathlib.Path(mod.__file__).resolve(strict=True).is_relative_to(prefix) "
                        "for mod in (pulso_sdk,pulso_core)), 'SDK imported outside the consumer'; "
                        "assert pulso_sdk.__version__ == " + repr(project["version"])],
                       cwd=root, timeout=15, check=True)
        source = Path(__file__).resolve().parents[1]
        tests = root / "tests"
        tests.mkdir()
        for test in (source / "tests").glob("test_sdk*.py"):
            shutil.copy2(test, tests)
        if not list(tests.iterdir()):
            raise ValueError("missing SDK consumer tests")
        subprocess.run([str(python), "-I", "-m", "unittest", "discover", "-s", "tests"],
                       cwd=root, timeout=90, check=True)
        examples = source / "examples"
        for name, decision, readback in (("agent_loop", "", "Tab verified"),
                                         ("host_review", "APPROVE", "[(400, 240)]"),
                                         ("host_review", "DENY", "readback []")):
            example = shutil.copy2(examples / (name + ".py"), root)
            trace = subprocess.check_output([str(python), "-I", str(example)],
                                            text=True, input=decision + "\n", timeout=15, cwd=root)
            if readback not in trace:
                raise RuntimeError("installed example did not verify its expected outcome")
        demo = subprocess.check_output([str(python), "-I", "-m", "pulso_sdk", "demo"], cwd=root, text=True, timeout=30)
        if "replay rejected" not in demo:
            raise RuntimeError("installed demo did not validate replay rejection")
        agent_demo = subprocess.check_output(
            [str(python), "-I", "-m", "pulso_sdk", "agent-demo"], cwd=root, text=True, timeout=30
        )
        if "GOAL_COMPLETED" not in agent_demo or "Unauthorized actions: 0" not in agent_demo:
            raise RuntimeError("installed agent-demo did not validate recovery and zero unauthorized actions")
        report = json.loads(subprocess.check_output(
            [str(python), "-I", "-m", "pulso_sdk", "benchmark", "--iterations", "200"], cwd=root, text=True, timeout=30
        ))
        if report.get("passed") != report.get("trials") or report.get("trials") != 1800:
            raise RuntimeError("installed benchmark failed")
        return report


def main() -> None:
    wheel_dir = Path(sys.argv[1]).resolve()
    wheels = list(wheel_dir.glob("*.whl"))
    if len(wheels) != 1:
        raise ValueError("expected exactly one candidate wheel")
    result = verify(wheels[0])
    output = wheel_dir / "sdk-benchmark.json"
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Clean wheel install: {result['passed']}/{result['trials']} synthetic scenarios passed")


if __name__ == "__main__":
    main()
