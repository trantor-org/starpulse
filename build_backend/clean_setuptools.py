"""setuptools.build_meta with a fresh build/ for every wheel: setuptools copies into the gitignored build/lib and never
deletes what the source dropped, so a renamed migration would ship under both names."""

import shutil

from setuptools import build_meta
from setuptools.build_meta import *  # noqa: F403


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    shutil.rmtree("build", ignore_errors=True)
    return build_meta.build_wheel(wheel_directory, config_settings, metadata_directory)
