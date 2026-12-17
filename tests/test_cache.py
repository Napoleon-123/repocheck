"""On-disk fetch cache: TTL, shape validation, and second-run request savings."""
import io
import json
import os
import tarfile
import time

from repocheck import cache, network

SHA = 'd' * 40


def make_tarball(entries):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w:gz') as archive:
        for path, text in entries.items():
            data = text.encode()
            info = tarfile.TarInfo('acme-demo-' + SHA + '/' + path)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def fake_exchange(routes, calls):
    def exchange(host, method, path, limit, deadline):
        purpose = 'acquire' if host in (network._API, network._CODELOAD) else 'probe'
        calls.append((host, path, purpose))
        return routes.get((host, path), (200, '可连通', 'HEAD', b''))
    return exchange


def routes_for(archive):
    return {
        (network._API, '/repos/acme/demo/commits/HEAD'):
            (200, '可连通', 'GET', json.dumps({'sha': SHA}).encode()),
        (network._CODELOAD, f'/acme/demo/tar.gz/{SHA}'):
            (200, '可连通', 'GET', archive),
    }


def test_cache_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    assert cache.load_snapshot('acme/demo') is None
    report = {'sha': SHA, 'languages': {'Python': 10}, 'files': {'pyproject.toml': 'x'},
              'paths': ['pyproject.toml'], 'lfs': {}, 'complete': True,
              'notes': ['语言占比按源码包文件扩展名估算。']}
    assert cache.save_snapshot('acme/demo', report, ref=SHA) is True
    loaded = cache.load_snapshot('acme/demo')
    assert loaded is not None
    assert loaded['files'] == report['files']
    assert loaded['sha'] == SHA
    # The cache never stores the request log.
    assert 'network' not in loaded


def test_cache_expires_after_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    cache.save_snapshot('acme/demo', {'files': {}, 'paths': [], 'notes': []}, ref=SHA)
    stale = time.time() - 25 * 3600
    os.utime(tmp_path / 'acme_demo.json', (stale, stale))
    assert cache.load_snapshot('acme/demo') is None


def test_corrupt_or_malformed_cache_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    (tmp_path / 'acme_demo.json').write_text('{not json', encoding='utf-8')
    assert cache.load_snapshot('acme/demo') is None
    (tmp_path / 'acme_demo.json').write_text('{"snapshot": {"files": "no"}}', encoding='utf-8')
    assert cache.load_snapshot('acme/demo') is None


def test_second_run_hits_cache_and_skips_github(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    archive = make_tarball({'pyproject.toml': '[project]\nname="x"\n'})
    routes = routes_for(archive)
    calls = []
    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange(routes, calls))
    first = network.fetch_repo('acme/demo', use_cache=True)
    assert first['complete'] is True, first['notes']
    assert sum(1 for _, _, p in calls if p == 'acquire') == 2
    assert (tmp_path / 'acme_demo.json').exists()
    # Second run: the acquire routes are gone; only the cache answers.
    calls.clear()
    routes.clear()
    second = network.fetch_repo('acme/demo', use_cache=True)
    assert second['complete'] is True, second['notes']
    assert second['files'] == first['files']
    assert second['sha'] == SHA
    assert not any(p == 'acquire' for _, _, p in calls)
    assert any('本地缓存' in note for note in second['notes'])


def test_no_cache_never_writes(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    archive = make_tarball({'pyproject.toml': '[project]\nname="x"\n'})
    routes = routes_for(archive)
    calls = []
    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange(routes, calls))
    data = network.fetch_repo('acme/demo')
    assert data['complete'] is True
    assert list(tmp_path.iterdir()) == []


def test_hard_failure_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    calls = []
    routes = {(network._API, '/repos/acme/demo/commits/HEAD'):
              (200, '可连通', 'GET', json.dumps({'sha': SHA}).encode()),
              (network._CODELOAD, f'/acme/demo/tar.gz/{SHA}'):
              (404, '资源不存在或不公开', 'GET HTTP 404', None)}
    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange(routes, calls))
    data = network.fetch_repo('acme/demo', use_cache=True)
    assert data['complete'] is False
    assert cache.load_snapshot('acme/demo') is None


def test_deeper_max_files_bypasses_shallow_cache(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    archive = make_tarball({'pyproject.toml': '[project]\nname="x"\n'})
    routes = routes_for(archive)
    calls = []
    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange(routes, calls))
    first = network.fetch_repo('acme/demo', use_cache=True)
    assert first['complete'] is True, first['notes']
    assert cache.load_snapshot('acme/demo')['max_files'] == network._MAX_FILES
    # Same budget: the acquire routes are gone, only the cache answers.
    calls.clear()
    routes.clear()
    same = network.fetch_repo('acme/demo', use_cache=True)
    assert same['complete'] is True
    assert not any(p == 'acquire' for _, _, p in calls)
    # Deeper budget: the shallow snapshot must be re-fetched, not served.
    calls.clear()
    routes.update(routes_for(archive))
    deeper = network.fetch_repo('acme/demo', use_cache=True, max_files=200)
    assert deeper['complete'] is True, deeper['notes']
    assert cache.load_snapshot('acme/demo')['max_files'] == 200
    # The re-fetch recorded the deeper budget, so a repeat now hits the cache.
    calls.clear()
    routes.clear()
    again = network.fetch_repo('acme/demo', use_cache=True, max_files=200)
    assert again['complete'] is True
    assert not any(p == 'acquire' for _, _, p in calls)
    assert any('本地缓存' in note for note in again['notes'])
    # Legacy snapshots without a recorded budget count as the historical default.
    legacy = {k: v for k, v in cache.load_snapshot('acme/demo').items()
              if k not in ('max_files', 'max_file_bytes')}
    assert network._budget_covers(legacy, None, None)
    assert not network._budget_covers(legacy, 200, None)
