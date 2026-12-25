"""setuptools.build_meta with a fresh build/ for every wheel: setuptools copies into the gitignored build/lib and never
deletes what the source dropped, so a renamed migration would ship under both names.

The Rust extension builds with the `cargo` rustup installs in `~/.cargo/bin`, which only a login shell puts on PATH: a
systemd unit or an agent's shell building this package finds it here.

pyo3 builds against the base interpreter, not uv's throwaway build environment: a new interpreter path each time would
rebuild it, and every crate on it, over a build another checkout already made.

A wheel or editable install built in a repository checkout builds without LTO and in 16 codegen units, so a source
change does not outlast the hook that syncs it; it keeps no incremental state, which every checkout would hold on disk.
A release or CI build names `CARGO_TARGET_DIR`, a finished release holds `.rollout/ready` when its venvs are rebuilt,
and an sdist or archive has no `.git`: those take the profile their environment names, release otherwise. CI's images
name the fast one."""

import os
import shutil
from pathlib import Path

from cargo_sources import recording
from setuptools import build_meta
from setuptools.build_meta import *  # noqa: F403

if not shutil.which("cargo"):
    cargo_home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), str(cargo_home / "bin")])


os.environ.setdefault("SETUPTOOLS_RUST_PEP517_USE_BASE_PYTHON", "1")


release = "CARGO_TARGET_DIR" in os.environ or Path("../.rollout/ready").exists()
if not release and Path("../.git").exists():
    os.environ.setdefault("CARGO_PROFILE_RELEASE_LTO", "off")
    os.environ.setdefault("CARGO_PROFILE_RELEASE_CODEGEN_UNITS", "16")


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    shutil.rmtree("build", ignore_errors=True)
    with recording(Path()):
        return build_meta.build_wheel(wheel_directory, config_settings, metadata_directory)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    with recording(Path()):
        return build_meta.build_editable(wheel_directory, config_settings, metadata_directory)
