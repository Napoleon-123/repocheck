"""RepoCheck - Compare GitHub project requirements with local environment."""

__version__ = "0.1.2"

# scripts/build.py injects _buildinfo.py into the shipped zipapp. Source
# checkouts and pip installs have no build info and fall back to the plain
# version; a build from a dirty tree says so instead of pretending.
try:
    from ._buildinfo import BUILT_AT, COMMIT, DIRTY
except ImportError:
    BUILT_AT, COMMIT, DIRTY = '', '', False

version_text = f'{__version__}+{COMMIT}.{BUILT_AT}' if COMMIT else __version__
if COMMIT and DIRTY:
    version_text += '.dirty'
