"""Stage all emitters, then publish only managed files, with rollback on error."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .utils import sha256_file

INVENTORY = ".pinmux-files.json"
SNAPSHOT = "pinmux_spec.snapshot.yaml"
TARGETS = ("rtl", "csr", "pnr", "sdc", "upf", "verify", "pkg_pcb", "manifest", "html", "wrappers", "sw")


def source_digest() -> str:
    root = Path(__file__).parent
    digest = hashlib.sha256()
    paths = [p for p in root.rglob("*.py") if p.is_file()]
    assets_dir = root / "assets"
    if assets_dir.is_dir():
        for ext in ("*.html", "*.css", "*.js"):
            paths.extend(p for p in assets_dir.rglob(ext) if p.is_file())
    for path in sorted(set(paths), key=lambda p: p.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(sha256_file(path).encode())
    return digest.hexdigest()


def hashes(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): sha256_file(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


def _checked_path(root: Path, name: str) -> Path:
    path = Path(name)
    if name != SNAPSHOT and (
        len(path.parts) < 2 or path.parts[0] not in TARGETS or ".." in path.parts or path.as_posix() != name
    ):
        raise ValueError(f"Invalid managed path {name!r}")
    dest = root
    for part in path.parts:
        dest = dest / part
        if dest.is_symlink():
            raise ValueError(f"Refusing managed symlink {dest}")
    return dest


def publish(stage: Path, out: Path, targets: set[str]) -> None:
    """Only replace unmodified managed files. Leave unrelated files intact."""
    inventory = out / INVENTORY
    if out.is_symlink() or inventory.is_symlink():
        raise ValueError(f"Refusing symlink output or inventory: {out}")
    previous = json.loads(inventory.read_text(encoding="utf-8")) if inventory.exists() else {}
    if not isinstance(previous, dict) or any(not isinstance(v, str) for v in previous.values()):
        raise ValueError(f"Invalid inventory: {inventory}")
    if any(p.is_symlink() for p in stage.rglob("*")):
        raise ValueError("Generated outputs must be regular files")
    fresh = hashes(stage)
    keep = {}
    for name, checksum in previous.items():
        _checked_path(out, name)
        if name != SNAPSHOT and Path(name).parts[0] not in targets | {"manifest"}:
            keep[name] = checksum
    if keep and previous.get(SNAPSHOT) != fresh[SNAPSHOT]:
        raise ValueError(
            "Inputs or generator changed. Use --targets all or a separate output directory to avoid mixing builds."
        )
    # A manifest describes a single invocation. Invalidate it on partial rebuild.
    changed = sorted((previous.keys() - keep.keys()) | fresh.keys())
    for name in changed:
        dest = _checked_path(out, name)
        if dest.exists() and (not dest.is_file() or sha256_file(dest) not in {previous.get(name), fresh.get(name)}):
            raise ValueError(f"Refusing to replace modified or unmanaged file {dest}")
    (stage / INVENTORY).write_text(
        json.dumps({**keep, **fresh}, sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    if not out.exists():
        stage.replace(out)
        return
    backup = stage.parent / "previous"
    moved = []
    published = []
    try:
        for name in [*changed, INVENTORY]:
            dest = out / name
            if dest.exists():
                old = backup / name
                old.parent.mkdir(parents=True, exist_ok=True)
                dest.replace(old)
                moved.append(name)
            if (stage / name).is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                (stage / name).replace(dest)
                published.append(dest)
    except BaseException:
        for path in reversed(published):
            path.unlink()
        for name in reversed(moved):
            (backup / name).replace(out / name)
        raise
