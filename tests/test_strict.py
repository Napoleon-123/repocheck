"""`--strict` must set the exit code no matter how the CLI is launched."""
import os
import subprocess
import sys
from pathlib import Path


SRC = str(Path(__file__).resolve().parent.parent / 'src')


def run(args):
    # Run the working tree, not a copy that happens to be installed on this machine.
    env = {**os.environ, 'PYTHONPATH': SRC, 'PYTHONDONTWRITEBYTECODE': '1'}
    return subprocess.run([sys.executable, '-m', 'repocheck', *args],
                          capture_output=True, text=True, env=env)


def test_unsatisfied_requirement_exits_1_via_module(tmp_path):
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nname="x"\nversion="1"\nrequires-python=">=999"\n', encoding='utf-8')
    assert run(['--fixture', str(tmp_path), '--strict']).returncode == 1


def test_satisfied_requirements_exit_0_via_module(tmp_path):
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nname="x"\nversion="1"\nrequires-python=">=3.0"\n', encoding='utf-8')
    assert run(['--fixture', str(tmp_path), '--strict']).returncode == 0


def test_nothing_to_compare_exits_3_via_module(tmp_path):
    assert run(['--fixture', str(tmp_path), '--strict']).returncode == 3


def test_without_strict_the_exit_code_is_always_0(tmp_path):
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nname="x"\nversion="1"\nrequires-python=">=999"\n', encoding='utf-8')
    assert run(['--fixture', str(tmp_path)]).returncode == 0
