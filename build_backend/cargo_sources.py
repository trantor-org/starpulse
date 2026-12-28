"""Which Rust sources cargo's kept build was made from, by content: cargo judges a source by its modified time alone.

A release build records a hash of every input beside its artifacts. Every install dates an input whose content differs
from that record so cargo compiles it, whatever time it carried. A new checkout, whose target is a fresh copy of a
kept build, also dates each matching input before that build (`reuse`), so cargo keeps what it built. A target in use
may hold what a hand-run cargo built since the record, so it dates none back, unless `KEPT_CARGO_TARGET` says only
recorded builds write it: then every build of a new checkout does."""

import hashlib
import json
import os
import re
import sys
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path

RECORD = "starpulse-sources.json"
BUILT = 946_684_800  # before any kept build: cargo takes a source dated here as unchanged
SKIPPED = {"__pycache__", "build", "node_modules", "static", "target"}


def _record(package: Path) -> Path:
    return package / os.environ.get("CARGO_TARGET_DIR", "target") / "release" / RECORD


def _inputs(package: Path) -> Iterator[Path]:
    """Every Rust source, manifest and lockfile, every file of a crate, and each packaged file a build script names."""
    crates: set[Path] = set()
    for folder, folders, files in package.walk():
        folders[:] = [name for name in folders if name not in SKIPPED]
        in_crate = folder.parent in crates or (folder != package and "Cargo.toml" in files)
        if in_crate:
            crates.add(folder)
        for name in files:
            if in_crate or name.endswith(".rs") or name in ("Cargo.toml", "Cargo.lock"):
                yield folder / name
        if in_crate and "build.rs" in files:
            script = (folder / "build.rs").read_text()
            for named in re.findall(r'"(\w+/[\w.-]+\.(?:json|yaml))"', script):
                if (packaged := package / "starpulse" / named).is_file():
                    yield packaged


def _hashes(package: Path) -> dict[str, str]:
    paths = sorted(_inputs(package))  # a folder lists in any order, and the name of a kept build must not
    return {str(path.relative_to(package)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def _name(hashes: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(hashes).encode()).hexdigest()


def _recorded(record: Path) -> dict[str, str]:
    return json.loads(record.read_text()) if record.is_file() else {}


def _write(record: Path, hashes: dict[str, str]) -> None:
    """Replaced whole: an install killed partway must not leave a record the next one cannot read."""
    partial = record.with_name(f"{record.name}.{os.getpid()}")
    partial.write_text(json.dumps(hashes))
    partial.replace(record)


def _date(package: Path, *, reuse: bool) -> dict[str, str]:
    """Date the inputs for cargo's next build and answer with their hashes. A target with no record dates them all."""
    record = _record(package)
    hashes = _hashes(package)
    if not record.parent.is_dir():
        return hashes
    recorded = _recorded(record)
    last_build = record.stat().st_mtime if record.is_file() else float("inf")
    for name, digest in hashes.items():
        path = package / name
        if recorded.get(name) != digest:
            # one already newer is compiled as it is: touching it would move uv's cache key and build twice
            if path.stat().st_mtime <= last_build:
                os.utime(path)
        elif reuse:
            os.utime(path, (BUILT, BUILT))
    return hashes


def _forget(record: Path, hashes: dict[str, str]) -> None:
    """Drop each recorded input that `hashes` gives another content: the target may hold artifacts of either."""
    if record.is_file():
        _write(record, {name: digest for name, digest in _recorded(record).items() if hashes.get(name) == digest})


@contextmanager
def recording(package: Path) -> Generator[None]:
    """Wrap one build of `package`: date its inputs, and record them only if they held through a successful build."""
    hashes = _date(package, reuse=bool(os.environ.get("KEPT_CARGO_TARGET")))
    record = _record(package)
    # a failed build leaves some artifacts of the changed sources, so no record of those holds
    _forget(record, hashes)
    try:
        yield
    finally:
        after = _hashes(package)
        _forget(record, after)
    if after == hashes and record.parent.is_dir():
        _write(record, hashes)


def main(command: str, package: Path) -> None:
    """`name` the checkout's sources, `held` names them only when the target was built from them, `reuse` a copy."""
    if command == "reuse":
        _date(package, reuse=True)
        return
    hashes = _hashes(package)
    if command == "name" or _recorded(_record(package)) == hashes:
        print(_name(hashes))


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
