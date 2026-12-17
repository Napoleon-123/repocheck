"""A failure reads differently when the toolchain is absent or merely too old."""
from repocheck.contracts import make_machine
from repocheck.detect.manifests import analyze
from repocheck.engine import compare
from repocheck.engine.summary import summarize


def machine():
    return make_machine(cpu={}, memory={}, disk={}, gpu=[],
                        os={'system': 'Darwin', 'python_version': '3.12.0'},
                        tools={}, python_packages={}, collected_at='')


def item_for(path: str, text: str, key: str):
    reqs = analyze({path: text}, [path], True)
    return compare(next(r for r in reqs if r.key == key), machine())


def test_outdated_version_is_named():
    item = item_for('pyproject.toml', '[project]\nname="x"\nrequires-python=">=99"\n',
                    'python')
    assert item.status.value == 'fail'
    assert '版本不满足' in item.reason
    assert '3.12.0' in item.reason


def test_missing_toolchain_is_named():
    item = item_for('package.json', '{"engines": {"node": ">=20"}}', 'node')
    assert item.status.value == 'fail'
    assert '缺少工具链' in item.reason


def test_summary_counts_the_two_kinds_apart():
    items = [
        item_for('pyproject.toml', '[project]\nname="x"\nrequires-python=">=99"\n', 'python'),
        item_for('package.json', '{"engines": {"node": ">=20"}}', 'node'),
    ]
    summary = summarize(items, complete=True, network_failed=False, include_build=True)
    assert (summary.fail_missing, summary.fail_outdated) == (1, 1)
