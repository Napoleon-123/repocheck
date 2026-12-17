"""Tests for RepoCheck export consistency."""

import json
import csv
import tempfile
from pathlib import Path
import pytest
from repocheck.contracts import (
    AssessmentReport, Requirement, ComparisonItem, Summary, Status,
    ValueType, Origin, LocalEnvironment, RepositoryInfo
)
from repocheck.__main__ import (
    render_report, export_json_report, export_csv_report, export_diff_report
)


@pytest.fixture
def sample_report():
    """Create a sample AssessmentReport for testing."""
    req = Requirement(
        id='runtime.python', category='runtime', key='python',
        minimum='>=3.10', recommended='>=3.11',
        value_type=ValueType.PYTHON_VERSION, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[],
        os={'python_version': '3.12.0'}, tools={}, python_packages={}, collected_at=''
    )
    item = ComparisonItem(
        requirement=req, actual='3.12.0',
        minimum_result=Status.PASS, recommended_result=Status.PASS,
        status=Status.PASS, difference='', reason=''
    )
    return AssessmentReport(
        repository=RepositoryInfo(
            name='test/repo', ref='main', sha='a'*40, source='github', completeness=True
        ),
        local_environment=local,
        requirements=[req],
        comparisons=[item],
        summary=Summary(
            pass_count=1, warn_count=0, fail_count=0, unknown_count=0,
            not_applicable_count=0, overall_status=Status.PASS, total_declared=1
        ),
        diagnostics=None
    )


def test_html_contains_assessment_report(sample_report):
    """HTML output should contain assessment report data."""
    html = render_report(sample_report, format='html')
    # HTML should contain the sections data JavaScript variable
    assert 'sectionsData' in html
    # Should contain the version
    assert 'v0.1.1' in html or '{VERSION}' not in html
    # Should contain the summary data
    assert '总检查项' in html or '总检查项' in html
    # Should contain the comparison data
    assert 'runtime.python' in html or 'python' in html


def test_json_export_matches_report(sample_report):
    """JSON export should match the report structure."""
    with tempfile.NamedTemporaryFile(suffix='.json', delete=False) as f:
        export_json_report(sample_report, f.name)
        with open(f.name) as f2:
            data = json.load(f2)

    assert data['schema_version'] == '2.0'
    assert data['repository']['name'] == 'test/repo'
    assert len(data['comparisons']) == 1
    assert data['comparisons'][0]['status'] == 'pass'
    assert data['summary']['pass_count'] == 1
    # Schema 2.0 must stay backward compatible while adding the new fields.
    assert {'requirement_key', 'evidence_text', 'missing_data', 'dimension',
            'hardness', 'scope', 'hard_gap'} <= set(data['comparisons'][0])
    assert {'machines', 'to_install', 'overall_label', 'project_kind'} <= set(data)


def test_csv_export_rows_match(sample_report):
    """CSV export should contain comparison rows with new format."""
    with tempfile.NamedTemporaryFile(suffix='.csv', delete=False) as f:
        export_csv_report(sample_report, f.name)
        with open(f.name, newline='') as f2:
            rows = list(csv.reader(f2))

    # New format: Section, Requirement, Minimum, Recommended, Actual, Status, Difference, Reason
    assert rows[0] == ['Section', 'Requirement', 'Minimum', 'Recommended', 'Actual', 'Status', 'Difference', 'Reason']
    # Should have header + 1 data row
    assert len(rows) >= 2
    # Check that the comparison row contains expected data
    data_row = rows[1]
    assert data_row[0] == '逐项对照 · runtime'  # Section
    assert data_row[1] == 'python'  # Requirement
    assert data_row[4] == '3.12.0'  # Actual
    assert data_row[5] == 'pass'  # Status


def test_diff_export_matches_text(sample_report):
    """Diff export should contain expected text."""
    with tempfile.NamedTemporaryFile(suffix='.txt', delete=False) as f:
        export_diff_report(sample_report, f.name)
        with open(f.name) as f2:
            text = f2.read()

    assert 'RepoCheck 差异报告' in text
    assert '总计检查项: 1' in text
    assert '✓ 满足: 1' in text


def test_all_exports_consistent_summary(sample_report):
    """All four export formats should have consistent summary counts."""
    with tempfile.TemporaryDirectory() as d:
        json_path = Path(d) / 'r.json'
        csv_path = Path(d) / 'r.csv'
        diff_path = Path(d) / 'r.txt'

        export_json_report(sample_report, json_path)
        export_csv_report(sample_report, csv_path)
        export_diff_report(sample_report, diff_path)

        # JSON summary
        with open(json_path) as f:
            j = json.load(f)
        json_total = (j['summary']['pass_count'] + j['summary']['warn_count'] +
                      j['summary']['fail_count'] + j['summary']['unknown_count'])

        # CSV: count comparison rows (skip header and local env rows)
        with open(csv_path, newline='') as f:
            csv_rows = list(csv.reader(f))
        # New format: data rows have 8 columns, first col starts with '逐项对照'
        csv_comparisons = sum(1 for r in csv_rows if len(r) == 8 and r[0] and r[0].startswith('逐项对照'))

        # Diff text total
        with open(diff_path) as f:
            diff_text = f.read()
        import re
        diff_match = re.search(r'总计检查项: (\d+)', diff_text)
        assert diff_match, "Diff text should contain total count"
        diff_total = int(diff_match.group(1))

        # All should match the declared total
        assert json_total == csv_comparisons == diff_total == sample_report.summary.total_declared


def test_multiple_comparisons_consistency():
    """Test consistency with multiple comparisons of different statuses."""
    reqs = [
        Requirement(id='r1', category='runtime', key='python', minimum='>=3.10', recommended=None,
                    value_type=ValueType.PYTHON_VERSION, unit=None, origin=Origin.DECLARED, source=''),
        Requirement(id='r2', category='package', key='requests', minimum='>=2.31', recommended=None,
                    value_type=ValueType.SEMVER, unit=None, origin=Origin.DECLARED, source=''),
        Requirement(id='r3', category='hardware', key='cpu', minimum='16', recommended='32',
                    value_type=ValueType.NUMBER, unit='core', origin=Origin.DECLARED, source=''),
    ]
    local = LocalEnvironment(
        cpu={'cores': 8}, memory={}, disk={}, gpu=[],
        os={'python_version': '3.12.0'}, tools={},
        python_packages={'requests': '2.30.0'}, collected_at=''
    )
    items = [
        ComparisonItem(requirement=reqs[0], actual='3.12.0', minimum_result=Status.PASS, recommended_result=Status.PASS,
                       status=Status.PASS, difference='', reason=''),
        ComparisonItem(requirement=reqs[1], actual='2.30.0', minimum_result=Status.FAIL, recommended_result=Status.PASS,
                       status=Status.FAIL, difference='', reason=''),
        ComparisonItem(requirement=reqs[2], actual='8', minimum_result=Status.FAIL, recommended_result=Status.WARN,
                       status=Status.FAIL, difference='', reason=''),
    ]
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local,
        requirements=reqs,
        comparisons=items,
        summary=Summary(
            pass_count=1, warn_count=0, fail_count=2, unknown_count=0,
            not_applicable_count=0, overall_status=Status.FAIL, total_declared=3
        ),
        diagnostics=None
    )

    with tempfile.TemporaryDirectory() as d:
        json_path = Path(d) / 'r.json'
        csv_path = Path(d) / 'r.csv'
        diff_path = Path(d) / 'r.txt'

        export_json_report(report, json_path)
        export_csv_report(report, csv_path)
        export_diff_report(report, diff_path)

        with open(json_path) as f:
            j = json.load(f)
        json_total = j['summary']['pass_count'] + j['summary']['fail_count']

        with open(csv_path, newline='') as f:
            csv_rows = list(csv.reader(f))
        # New format: data rows have 8 columns, first col starts with '逐项对照'
        csv_comparisons = sum(1 for r in csv_rows if len(r) == 8 and r[0] and r[0].startswith('逐项对照'))

        with open(diff_path) as f:
            diff_text = f.read()
        import re
        diff_total = int(re.search(r'总计检查项: (\d+)', diff_text).group(1))

        assert json_total == csv_comparisons == diff_total == 3
