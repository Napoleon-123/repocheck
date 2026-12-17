"""B5 golden reports: one fixture per verdict; JSON, sections and HTML agree.

The three fixtures are frozen: same manifests, same machine profile, same
verdict. Any renderer drift — JSON summary vs terminal sections vs embedded
HTML payload — fails here before it can reach a released report.
"""

import json

from repocheck import __main__ as cli
from repocheck.contracts import OVERALL_LABELS, Status, make_machine
from repocheck.fixture import snapshot_from_fixture

PYPROJECT = ('[project]\nname="x"\nversion="1"\nrequires-python=">=3.10"\n'
             'dependencies=["requests>=2.0"]\n')
MACHINE_PASS = dict(os={'system': 'Darwin', 'python_version': '3.12.0'},
                    tools={'python': '3.12.0'},
                    packages={'pip': {'requests': '2.31.0'}})
MACHINE_FAIL = dict(os={'system': 'Darwin', 'python_version': '3.9.0'},
                    tools={'python': '3.9.0'}, packages={'pip': {}})


def _build(tmp_path, files, machine_kwargs):
    fixture = tmp_path / 'repo'
    fixture.mkdir()
    for name, text in files.items():
        path = fixture / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    snap = snapshot_from_fixture(fixture)
    return cli.build_assessment_report(snap, make_machine(**machine_kwargs))


def _assert_formats_agree(report, expected: Status):
    data = json.loads(cli.render_report(report, 'json'))
    assert report.summary.overall_status is expected
    assert data['summary']['overall_status'] == expected.value
    # The summary counts must match the comparison rows they summarize, using
    # the same visibility rule as summarize(): build rows only count when no
    # run-scope row exists.
    rows = data['comparisons']
    run_rows = [c for c in rows if c['scope'] != 'build']
    visible = rows if not run_rows else run_rows
    for status, key in ((Status.PASS, 'pass_count'), (Status.WARN, 'warn_count'),
                        (Status.FAIL, 'fail_count'), (Status.UNKNOWN, 'unknown_count')):
        assert data['summary'][key] == sum(c['status'] == status.value for c in visible)
    assert data['summary']['hard_gaps'] == sum(c['hard_gap'] for c in visible)
    # Terminal sections must state the same verdict and the same four numbers.
    sections = cli.assessment_report_to_sections(report)
    conclusion = sections[0]
    assert conclusion.title == '结论'
    verdict = {row[0]: row[1] for row in conclusion.rows}
    assert verdict['总体结论'] == OVERALL_LABELS[expected] == report.overall_label
    assert verdict['硬性缺口'] == str(data['summary']['hard_gaps'])
    assert verdict['待安装项'] == str(data['summary']['to_install_count'])
    assert verdict['未知项'] == str(data['summary']['unknown_count'])
    # The HTML payload embeds the same assessment JSON.
    html = cli.render_report(report, 'html')
    assert f'"overall_status": "{expected.value}"' in html
    assert OVERALL_LABELS[expected] in html


def test_golden_pass_report(tmp_path):
    report = _build(tmp_path, {'pyproject.toml': PYPROJECT}, MACHINE_PASS)
    _assert_formats_agree(report, Status.PASS)
    assert report.summary.hard_gaps == 0


def test_golden_warn_report(tmp_path):
    machine = {**MACHINE_PASS,
               'tools': {'python': '3.12.0', 'node': '16.20.0'}}
    report = _build(tmp_path, {'pyproject.toml': PYPROJECT, '.nvmrc': '18.0.0\n'}, machine)
    _assert_formats_agree(report, Status.WARN)
    # A warn verdict comes from an unmet recommendation, never a hard gap.
    assert report.summary.hard_gaps == 0
    assert all(c.status is not Status.FAIL for c in report.comparisons)
    assert any(c.requirement.key == 'node' and c.status is Status.WARN
               for c in report.comparisons)


def test_golden_fail_report(tmp_path):
    report = _build(tmp_path, {'pyproject.toml': PYPROJECT}, MACHINE_FAIL)
    _assert_formats_agree(report, Status.FAIL)
    assert report.summary.hard_gaps == 1
    assert any(c.hard_gap and c.requirement.key == 'python'
               for c in report.comparisons)
