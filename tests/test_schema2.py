"""Schema 2.0: every 1.0 key stays, new keys describe evidence, scope and the install list."""
from repocheck.__main__ import report_to_dict
from repocheck.engine import build_assessment_report
from repocheck.contracts import LocalEnvironment, RepoSnapshot, RepositoryInfo

PYPROJECT = ('[project]\nname="x"\nversion="1"\nrequires-python=">=3.9"\n'
             'dependencies=["requests>=2.0"]\n')


def sample_report():
    snapshot = RepoSnapshot(
        repository=RepositoryInfo(name='o/r', ref='main', sha='0' * 40, source='github', completeness=True),
        files={'pyproject.toml': PYPROJECT}, paths=['pyproject.toml'], languages={}, network=[],
        notes=[], complete=True)
    local = LocalEnvironment(cpu={'cores': 8}, memory={'total_gb': 24}, disk={'free_gb': 10}, gpu=[],
                             os={'python_version': '3.12.0'}, tools={'git': '2.49.0'},
                             python_packages={'requests': '2.31.0'}, collected_at='2026-12-09T20:00:00+08:00')
    return build_assessment_report(snapshot, local)


def test_report_dict_keeps_old_keys_and_adds_new():
    data = report_to_dict(sample_report())
    assert data['schema_version'] == '2.0'
    comparison = data['comparisons'][0]
    assert 'requirement_key' in comparison and 'minimum_result' in comparison   # 1.0 keys
    assert isinstance(comparison['evidence_text'], str) and comparison['evidence_text']
    assert comparison['missing_data'] == []
    assert {'dimension', 'hardness', 'scope', 'hard_gap'} <= set(comparison)
    assert 'local_environment' in data and 'machines' in data
    assert data['machines'] and data['machines'][0]['source'] == 'local_probe'
    assert isinstance(data['to_install'], list) and isinstance(data['overall_label'], str)
    assert {'pass_count', 'fail_count', 'unknown_count', 'total_declared', 'to_install_count', 'hard_gaps'} <= set(data['summary'])


def test_requirement_dict_carries_evidence():
    data = report_to_dict(sample_report())
    requirement = data['requirements'][0]
    assert requirement['evidence']['grade'] in 'ABCD'
    assert requirement['evidence']['source'] in ('manifest', 'container_ci', 'doc', 'model_config',
                                                 'runtime_hint', 'local_probe')
    assert requirement['scope'] in ('run', 'build') and requirement['hardness'] in ('hard', 'recommended', 'info')


def test_local_environment_is_still_the_flat_view():
    data = report_to_dict(sample_report())
    env = data['local_environment']
    assert env['python_packages'] == {'requests': '2.31.0'} and env['tools'] == {'git': '2.49.0'}
