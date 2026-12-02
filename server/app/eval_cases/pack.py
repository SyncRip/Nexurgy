"""Pack one case family into a bundle (E3 design §4.3).

    cd server && python -m app.eval_cases.pack --family <name> --out <dir outside the repository> [--cases K1,K2]
        [--version <an earlier set version of the family>]

Standard library only. Exit 0 prints the archive path and its sha256; exit 2 is a refusal and writes nothing: a source
whose sha256 differs from its frozen hash, a kit file that is not the one the kit manifest lists, a case without
``scope.judged``, a case outside the family's list, a version the family does not list, or an output directory inside
the repository or the kit.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any

from .bundle import PackError, tree, write
from .families import FAMILIES, case_set

REPO = Path(__file__).resolve().parents[3]
TOOL = "app.eval_cases.pack/1"


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def git_commit(repo: Path) -> str | None:
    try:
        cp = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return cp.stdout.strip() or None if cp.returncode == 0 else None


def pack(family: str, out: Path, *, repo: Path = REPO, only: tuple[str, ...] | None = None,
         version: str | None = None) -> dict[str, Any]:
    """Pack ``family`` (its current set version, or the earlier ``version``) from the checkout ``repo`` into ``out``;
    ``{tree, archive, sha256, manifest_sha256}``."""
    out = out.expanduser().resolve()
    if _inside(out, repo.resolve()):
        raise PackError("the output directory must be outside the repository (kit bytes may never enter it)")
    cs = case_set(repo, family, only=only, version=version)
    files, _ = tree(cs, {"tool": TOOL, "git_commit": git_commit(repo)})
    root, archive, digest = write(files, cs.family, cs.version, out)
    from .bundle import sha256

    return {"tree": str(root), "archive": str(archive), "sha256": digest, "manifest_sha256": sha256(files["manifest.json"]),
            "cases": len(cs.cases)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.eval_cases.pack", description=__doc__.split("\n\n")[0])
    parser.add_argument("--family", required=True, choices=sorted(FAMILIES))
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cases", default="", help="comma-separated case keys (default: the family's list)")
    parser.add_argument("--version", default=None, help="an earlier set version of the family (default: the current one)")
    args = parser.parse_args(argv)
    only = tuple(k.strip() for k in args.cases.split(",") if k.strip()) or None
    try:
        result = pack(args.family, args.out, only=only, version=args.version)
    except PackError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(f"{result['archive']}  sha256 {result['sha256']}  manifest {result['manifest_sha256']}  cases {result['cases']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
