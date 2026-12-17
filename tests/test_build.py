"""The single build script: one wheel and one runnable zipapp, both carrying the template."""
import subprocess
import sys
import zipfile

import pytest

from scripts.build import build


@pytest.fixture(scope='module')
def built(tmp_path_factory):
    directory = tmp_path_factory.mktemp('dist')
    return directory, build(directory)


def test_build_outputs_wheel_and_zipapp(built):
    directory, out = built
    names = [p.name for p in out]
    assert 'repocheck' in names
    wheel = next(p for p in out if p.suffix == '.whl')
    assert wheel.name.startswith('repocheck-')
    assert 'repocheck/templates/report.html' in zipfile.ZipFile(wheel).namelist()


def test_zipapp_runs_and_reports_the_source_version(built):
    """The zipapp reports the source version plus the injected build fingerprint."""
    import re
    import repocheck
    directory, _ = built
    proc = subprocess.run([sys.executable, str(directory / 'repocheck'), '--version'],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    pattern = (rf'repocheck {re.escape(repocheck.__version__)}'
               r'\+[0-9a-f]+\.\d{8}T\d{6}Z(\.dirty)?')
    assert re.fullmatch(pattern, proc.stdout.strip()), proc.stdout


def test_zipapp_shebang_is_portable(built):
    """The shipped CLI must never leak the build machine's interpreter path."""
    directory, _ = built
    first = (directory / 'repocheck').read_bytes().split(b'\n', 1)[0].decode()
    assert first == '#!/usr/bin/env python3 -I'
    assert sys.executable not in (directory / 'repocheck').read_bytes().decode('utf-8', 'replace')


def test_zipapp_vendors_packaging_with_license(built):
    """The zipapp is self-contained: `packaging` and its dist-info ship inside."""
    directory, _ = built
    names = zipfile.ZipFile(directory / 'repocheck').namelist()
    assert any(n.startswith('packaging/') for n in names)
    dist_info = next(n for n in names if n.startswith('packaging-') and n.endswith('.dist-info/'))
    license_files = [n for n in names if n.startswith(dist_info) and 'LICENSE' in n]
    assert license_files, 'vendored packaging must keep its license file'
