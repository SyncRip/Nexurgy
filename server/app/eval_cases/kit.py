"""The evaluation kit (``cad-evaluation-set-16`` v0.3.1), read from the committed zip and never extracted into the
repository (E3 design §4.3, §5.2). Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

#: The kit's manifest (``validation/cad-ai/harness/kit16.py`` ``KIT_MANIFEST_SHA256``; a test pins the two together).
KIT_MANIFEST_SHA256 = "9c12e0e59ccbd45399958d50c674b43f0444e626b744838a6a8d168866b532fa"
KIT_ZIP = ".trellis/tasks/11-08-cad-reliability-delivery/evidence/Evaluation-Fixtures.zip"
KIT_PREFIX = "cad-evaluation-set-16-20261107-v0.3.1/"
#: scorer -> (kit script, report file, case ids); ``kit16.SCORERS``
SCORERS = {
    "references": ("tools/verify_references.py", "candidate-validation.json",
                   ("B01", "B02", "R03", "R04", "S05", "S06", "C07", "C08", "F09", "F10", "M11", "M12")),
    "composites": ("tools/verify_composites.py", "composite-candidate-validation.json", ("X13", "X14", "X15", "X16")),
}
#: The header under which an edit case's parameter file is given as context (the harness attached it as a project file).
CONTEXT_HEADER = "Attached file input-parameters.json:\n"


class KitError(Exception):
    pass


def scorer_of(kid: str) -> str:
    return next(name for name, (_, _, ids) in SCORERS.items() if kid in ids)


class Kit:
    """The kit's files, each checked against its manifest on read."""

    def __init__(self, zip_path: Path) -> None:
        self.zip_path = zip_path
        self._zip = zipfile.ZipFile(zip_path)
        manifest = self._zip.read(KIT_PREFIX + "manifest.json")
        if hashlib.sha256(manifest).hexdigest() != KIT_MANIFEST_SHA256:
            raise KitError("the kit manifest is not the frozen one")
        self.manifest_bytes = manifest
        self.files = {f["path"]: f["sha256"] for f in json.loads(manifest)["files"]}

    def read(self, path: str) -> bytes:
        if path == "manifest.json":
            return self.manifest_bytes
        if path == "manifest.sha256":
            return self._zip.read(KIT_PREFIX + path)
        data = self._zip.read(KIT_PREFIX + path)
        if self.files.get(path) != hashlib.sha256(data).hexdigest():
            raise KitError(f"kit file {path} differs from the kit manifest")
        return data

    def case(self, kid: str) -> dict[str, Any]:
        return json.loads(self.read(f"cases/{kid}/case.json"))

    def grading_files(self) -> dict[str, bytes]:
        """What the two scorers read: themselves, the authoring contracts, every expected file, the edit cases' inputs,
        and the manifest with its hash file."""
        keep = [p for p in self.files if p in ("tools/verify_references.py", "tools/verify_composites.py")
                or p.startswith(("authoring/", "expected/")) or (p.startswith("cases/") and p.endswith("/input.step"))]
        out = {p: self.read(p) for p in sorted(keep)}
        out["manifest.json"] = self.manifest_bytes
        out["manifest.sha256"] = self.read("manifest.sha256")
        return out
