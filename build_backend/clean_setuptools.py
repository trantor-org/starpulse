"""setuptools.build_meta with a fresh build/ for every wheel: setuptools copies into the gitignored build/lib and never
deletes what the source dropped, so a renamed migration would ship under both names.

The Rust extension builds with the `cargo` rustup installs in `~/.cargo/bin`, which only a login shell puts on PATH: a
systemd unit or an agent's shell building this package finds it here.

pyo3 builds against the base interpreter, not uv's throwaway build environment: a new interpreter path each time would
rebuild it, and every crate on it, over a build another checkout already made."""

import os
import shutil
from pathlib import Path

from setuptools import build_meta
from setuptools.build_meta import *  # noqa: F403

if not shutil.which("cargo"):
    cargo_home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), str(cargo_home / "bin")])


os.environ.setdefault("SETUPTOOLS_RUST_PEP517_USE_BASE_PYTHON", "1")


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    shutil.rmtree("build", ignore_errors=True)
    return build_meta.build_wheel(wheel_directory, config_settings, metadata_directory)
