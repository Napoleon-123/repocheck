"""Report rendering: safe placeholders, conclusion and install evidence."""

from repocheck import __main__ as cli
from repocheck.contracts import (
    make_machine,
)


def fixture_report(tmp_path, files=None):
    fixture = tmp_path / 'repo'
    fixture.mkdir(exist_ok=True)
    (fixture / 'pyproject.toml').write_text(
        '[project]\nname="x"\nversion="1"\nrequires-python=">=3.10"\n'
        'dependencies=["requests>=2.0"]\n', encoding='utf-8')
    for name, text in (files or {}).items():
        path = fixture / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    from repocheck.fixture import snapshot_from_fixture
    snap = snapshot_from_fixture(fixture)
    machine = make_machine(os={'system': 'Darwin', 'python_version': '3.12.0'},
                           tools={'python': '3.12.0'},
                           packages={'pip': {}, 'npm': {}, 'cargo': {}, 'go': {}})
    return cli.build_assessment_report(snap, machine)


def test_fill_template_does_not_rescan_replacements():
    result = cli.fill_template('{A} {B}', {'A': '{B}', 'B': 'done'})
    assert result == '{B} done'


def test_placeholder_in_repo_data_is_not_rewritten(tmp_path):
    fixture = tmp_path / '{VERSION}'
    fixture.mkdir()
    (fixture / 'pyproject.toml').write_text('[project]\nname="x"\nversion="1"\n', encoding='utf-8')
    from repocheck.fixture import snapshot_from_fixture
    snap = snapshot_from_fixture(fixture)
    machine = make_machine(os={'python_version': '3.12.0'}, tools={})
    report = cli.build_assessment_report(snap, machine)
    html = cli.html_report_from_assessment(report)
    assert '{VERSION}' in html  # repo data keeps its literal text
    assert 'v{VERSION}' not in html


def test_conclusion_section_lists_four_numbers(tmp_path):
    report = fixture_report(tmp_path)
    sections = cli.assessment_report_to_sections(report)
    assert sections[0].title == '结论'
    labels = [row[0] for row in sections[0].rows]
    assert {'总体结论', '硬性缺口', '待安装项', '未知项'} <= set(labels)


def test_install_and_build_sections(tmp_path):
    report = fixture_report(tmp_path, {
        '.nvmrc': '18.0.0\n',
        'CMakeLists.txt': 'cmake_minimum_required(VERSION 3.20)\n',
    })
    titles = [s.title for s in cli.assessment_report_to_sections(report)]
    assert any(title.startswith('待安装') for title in titles)
    assert any(title.startswith('构建要求') for title in titles)
    install = next(s for s in cli.assessment_report_to_sections(report)
                   if s.title.startswith('待安装'))
    assert any('pip install' in ' '.join(row) for row in install.rows)


def test_comparison_table_has_evidence_column(tmp_path):
    report = fixture_report(tmp_path)
    sections = cli.assessment_report_to_sections(report)
    comparison = next(s for s in sections if s.title.startswith('逐项对照'))
    assert '证据' in comparison.labels
    assert all(len(row) == len(comparison.labels) for row in comparison.rows)
