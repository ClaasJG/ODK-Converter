"""Convert ODK Central submissions into Word/Excel documents from templates."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("odk-converter")
except PackageNotFoundError:  # running from a source checkout without install
    __version__ = "0.0.0"
