"""Synthetic archives. Never install an intentionally inconsistent wheel."""
import base64
import hashlib
import io
import sys
import tarfile
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import verify_sdk_package as packages
from build_release import GENERATED, INPUTS, canonical_sdist


class WheelChecks(unittest.TestCase):
    def test_sdist_rejects_unreviewed_sources_and_settings(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        archive = folder / "candidate.tar.gz"
        contents = {name: b"" for name in GENERATED}
        contents.update({name: (ROOT / name).read_text(encoding="utf-8").encode() for name in INPUTS})
        contents["README.md"] = contents["docs/SDK.md"]
        contents["setup.cfg"] = b"[egg_info]\ntag_build = \ntag_date = 0\n\n"
        for change in ({}, {"pyproject.toml": b""}, {"setup.cfg": b"unexpected"},
                       {"pulso_desktop_sdk.egg-info/unexpected": b""}, {"pulso_core.py": b""}):
            with self.subTest(changed=list(change)), tarfile.open(archive, "w:gz") as out:
                for name, data in (contents | change).items():
                    item = tarfile.TarInfo("candidate/" + name)
                    item.size = len(data)
                    out.addfile(item, io.BytesIO(data))
            if change:
                with self.assertRaises(ValueError):
                    canonical_sdist(archive)
            else:
                self.assertTrue(canonical_sdist(archive))

    def build(self, mutation):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        version = project["version"]
        prefix = f"pulso_desktop_sdk-{version}.dist-info/"
        files = {n: (ROOT / n).read_text(encoding="utf-8").encode() for n in packages.PACKAGE}
        files[prefix + "WHEEL"] = b"Wheel-Version: 1.0\nTag: py3-none-any\n"
        files[prefix + "top_level.txt"] = b"pulso_core\npulso_sdk\n"
        files[prefix + "METADATA"] = (
            f"Name: pulso-desktop-sdk\nVersion: {version}\nLicense-Expression: MIT\n"
            f"Requires-Python: {project['requires-python']}\nLicense-File: LICENSE\n\n"
        ).encode()
        if mutation != "no license":
            files[prefix + "licenses/LICENSE"] = (ROOT / "LICENSE").read_text().encode()
        if mutation == "different source":
            files["pulso_core.py"] += b"\n# unreviewed change\n"
        record = prefix + "RECORD"
        rows = []
        for name, payload in files.items():
            digest = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).decode().rstrip("=")
            rows.append(f"{name},sha256={digest},{len(payload)}\n")
        if mutation == "duplicate record":
            rows.append(rows[0])
        files[record] = ("".join(rows) + record + ",,\n").encode()
        if mutation == "wrong digest":
            files[prefix + "WHEEL"] += b"extra\n"
        folder = self.enterContext(tempfile.TemporaryDirectory())
        wheel = Path(folder) / f"pulso_desktop_sdk-{version}-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            for name, payload in files.items():
                archive.writestr(name, payload)
        return wheel

    def test_exact_archive_is_accepted(self):
        self.assertEqual(packages.check_wheel(self.build(None))["name"], "pulso-desktop-sdk")

    def test_integrity_checked_before_consumer_install(self):
        for mutation in ("no license", "different source", "duplicate record", "wrong digest"):
            with self.subTest(mutation=mutation), patch.object(
                packages.venv, "EnvBuilder", side_effect=AssertionError("reached installation")
            ), self.assertRaises(ValueError):
                packages.verify(self.build(mutation))
