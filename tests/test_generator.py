"""The report and --version carry the build fingerprint board runs gate on."""
import repocheck
from repocheck import __main__ as cli
from repocheck.contracts import RepoSnapshot, RepositoryInfo, make_machine
from repocheck.engine import build_assessment_report


def _report():
    snap = RepoSnapshot(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', True),
        files={'deno.json': '{}'}, paths=['deno.json'], languages={}, network=[],
        notes=[], complete=True)
    machine = make_machine(cpu={}, memory={}, disk={}, gpu=[],
                           os={'system': 'Darwin', 'python_version': '3.12.0'},
                           tools={}, python_packages={}, collected_at='')
    return build_assessment_report(snap, machine)


def test_source_run_has_no_fingerprint_suffix():
    # Tests run from the source tree: no _buildinfo module, plain version only.
    assert repocheck.version_text == repocheck.__version__


def test_report_json_carries_generator():
    data = cli.report_to_dict(_report())
    generator = data['generator']
    assert set(generator) == {'version', 'commit', 'dirty', 'built_at'}
    assert generator['version'] == repocheck.__version__
