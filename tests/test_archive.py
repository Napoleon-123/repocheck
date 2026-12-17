"""Source-archive collection: bounded, offline and no weight download."""
import gzip
import io
import json
import tarfile

from repocheck import network

PREFIX = 'acme-demo-' + 'a' * 40
LFS = ('version https://git-lfs.github.com/spec/v1\n'
       'oid sha256:' + 'b' * 64 + '\nsize 123456789\n')


def make_tarball(entries, *, header_only=False):
    """entries: list of (relative path, bytes, mode)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w:gz') as archive:
        for path, content, mode in entries:
            info = tarfile.TarInfo(PREFIX + '/' + path)
            info.size = len(content)
            info.mode = mode
            if mode == 'symlink':
                info.type = tarfile.SYMTYPE
                info.mode = 0o777
                info.linkname = '../outside'
                archive.addfile(info)
                continue
            archive.addfile(info, io.BytesIO(content))
    return raw.getvalue()


def test_manifest_is_read_even_after_the_file_budget(tmp_path):
    """Manifests are authoritative, so a crowded root must not push them out.

    A repository with many plugin/CI descriptors fills the 24-file budget before
    `package.json` is reached; before the fix it was recorded as "path only" and the
    report fell back to CI-derived guesses.
    """
    entries = [(f'.plugin{i}/plugin.json', b'{}', 0o644) for i in range(40)]
    entries.append(('package.json', b'{"engines":{"node":">=20"}}', 0o644))
    files, paths, lfs, notes, truncated = network.scan_archive(io.BytesIO(make_tarball(entries)),
                                                   50 * 1024 * 1024)
    assert 'package.json' in files
    assert json.loads(files['package.json'])['engines']['node'] == '>=20'
    # Priority files are chosen first, so the cap counts them instead of
    # letting 24 plugin descriptors crowd the manifest out.
    assert len(files) == network._MAX_FILES


def test_archive_read_is_bounded():
    info = tarfile.TarInfo(PREFIX + '/big.bin')
    info.size = 1024 * 1024 * 1024
    data = gzip.compress(info.tobuf(format=tarfile.PAX_FORMAT) + b'\0' * 1024)
    files, paths, lfs, notes, truncated = network.scan_archive(io.BytesIO(data), 50 * 1024 * 1024)
    assert any('上限' in note for note, _ in notes)
    assert files == {} and lfs == {} and paths == ['big.bin']


def test_kept_files_lfs_and_language_estimate():
    entries = [
        ('pyproject.toml', b'[project]\nname="x"\n', 0o644),
        ('README.md', b'# demo\n', 0o644),
        ('weights/model.gguf', LFS.encode(), 0o644),
        ('src/main.py', b'print(1)\n', 0o644),
        ('src/helper.py', b'x=1\n', 0o644),
    ]
    languages = {}
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024, languages)
    assert notes == []
    assert 'pyproject.toml' in files and 'README.md' in files
    assert files['weights/model.gguf'] == LFS
    assert lfs == {'weights/model.gguf': 123456789}
    assert set(paths) == {path for path, _, _ in entries}
    assert languages['Python'] == len(b'print(1)\n') + len(b'x=1\n')
    assert languages['TOML'] == len(b'[project]\nname="x"\n')
    assert languages['Markdown'] == len(b'# demo\n')
    assert 'src/main.py' not in files  # source paths are kept, contents are not
    assert all(not path.startswith(PREFIX) for path in paths)


def test_unsafe_paths_and_symlinks_are_ignored():
    entries = [
        ('../escape.toml', b'[x]\n', 0o644),
        ('/absolute.toml', b'[x]\n', 0o644),
        ('link.toml', b'', 'symlink'),
        ('node_modules/dep/package.json', b'{}', 0o644),
        ('safe/go.mod', b'module x\n', 0o644),
    ]
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024)
    assert files == {'safe/go.mod': 'module x\n'}
    assert paths == ['safe/go.mod']
    assert lfs == {}
    assert all('不安全路径' in note for note, _ in notes)


def make_commit(sha='a' * 40):
    return json.dumps({'sha': sha}).encode()


def fake_exchange(routes, calls):
    def exchange(host, method, path, limit, deadline):
        calls.append((host, method, path, purpose_of(host, method)))
        status, outcome, detail, body = routes.get(
            (host, path), (200, '可连通', 'HEAD', b''))
        return status, outcome, detail, body
    return exchange


def purpose_of(host, method):
    if host == network._API or host == network._CODELOAD:
        return 'acquire'
    return 'probe'


def test_normal_repo_uses_two_acquire_requests(monkeypatch):
    archive = make_tarball([('pyproject.toml', b'[project]\nname="x"\n', 0o644)])
    sha = 'c' * 40
    routes = {
        (network._API, '/repos/acme/demo/commits/HEAD'): (200, '可连通', 'GET', make_commit(sha)),
        (network._CODELOAD, f'/acme/demo/tar.gz/{sha}'): (200, '可连通', 'GET', archive),
    }
    calls = []
    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange(routes, calls))
    data = network.fetch_repo('acme/demo')
    assert data['complete'] is True, data['notes']
    assert data['sha'] == sha
    assert data['files'] == {'pyproject.toml': '[project]\nname="x"\n'}
    assert data['paths'] == ['pyproject.toml']
    assert data['lfs'] == {}
    assert sum(1 for _, _, _, purpose in calls if purpose == 'acquire') == 2
    assert all(purpose in ('acquire', 'probe') for _, _, _, purpose in calls)
    assert any(row['purpose'] == 'acquire' for row in data['network'])


def test_rate_limit_on_sha_lookup_still_analyses_branch_snapshot(monkeypatch):
    """A refused commit lookup must not end the run: the archive endpoint is not
    governed by the REST quota, and `HEAD` resolves to the default branch."""
    archive = make_tarball([('pyproject.toml', b'[project]\nname="x"\n', 0o644)])
    calls = []
    naps = []
    monkeypatch.setattr(network, 'sleep', naps.append)
    routes = {
        (network._API, '/repos/acme/demo/commits/HEAD'):
            (403, '请求限流', 'GET HTTP 403', None),
        (network._CODELOAD, '/acme/demo/tar.gz/HEAD'):
            (200, '可连通', 'GET', archive),
    }
    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange(routes, calls))
    data = network.fetch_repo('acme/demo')
    assert data['complete'] is True, data['notes']
    assert data['sha'] == ''
    assert data['ref'] == 'HEAD'
    assert data['files'] == {'pyproject.toml': '[project]\nname="x"\n'}
    assert any('限流' in note for note in data['notes'])
    assert any('分支快照' in note for note in data['notes'])
    # The rate limit backs off exponentially (1s, 2s) before giving up on the
    # commit lookup: three acquire attempts on the API, one on the archive.
    assert naps == [1.0, 2.0]
    assert sum(1 for call in calls if call[3] == 'acquire') == 4
    assert all(purpose in ('acquire', 'probe') for _, _, _, purpose in calls)


def test_truncated_archive_that_kept_every_manifest_is_not_incomplete():
    """Hitting the byte budget is only a coverage loss when a manifest was left."""
    entries = [
        ('pyproject.toml', b'[project]\nname="x"\n', 0o644),
        ('data/blob.bin', b'x' * 4096, 0o644),
    ]
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 512)
    assert 'pyproject.toml' in files
    truncated = [(text, flag) for text, flag in notes if '上限' in text]
    assert truncated and all(not flag for _, flag in truncated)
    assert '结论不受影响' in truncated[0][0]


def test_a_manifest_is_read_even_when_the_budget_is_already_gone():
    """Coverage never loses a manifest to the byte budget; the note says so."""
    entries = [
        ('data/blob.bin', b'x' * 4096, 0o644),
        ('sub/requirements.txt', b'requests==2.0\n', 0o644),
    ]
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 512)
    assert files.get('sub/requirements.txt') == 'requests==2.0\n'
    truncated = [(text, flag) for text, flag in notes if '上限' in text]
    assert truncated and all(not flag for _, flag in truncated)


def test_ci_workflow_survives_a_crowded_archive():
    """The matrix is often the only declared version; it must not be budgeted out."""
    entries = [(f'pkg{i}/file.json', b'{}', 0o644) for i in range(60)]
    entries.append(('.github/workflows/ci.yml',
                    b'    matrix:\n      node-version: [18.x, 20.x, 22.x]\n', 0o644))
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024)
    assert '.github/workflows/ci.yml' in files


def test_fixture_with_submodules_says_so(tmp_path):
    from repocheck.fixture import snapshot_from_fixture
    (tmp_path / '.gitmodules').write_text(
        '[submodule "lib"]\n\tpath = lib\n\turl = https://github.com/acme/lib.git\n')
    snapshot = snapshot_from_fixture(tmp_path)
    assert snapshot.complete is True
    assert snapshot.notes and 'submodule' in snapshot.notes[0]


def test_gitmodules_content_is_kept_by_the_archive_reader():
    gitmodules = (b'[submodule "lib"]\n\tpath = lib\n'
                  b'\turl = https://example.com/lib.git\n')
    entries = [('.gitmodules', gitmodules, 0o644), ('README.md', b'# demo\n', 0o644)]
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024)
    assert '.gitmodules' in files


def test_fetch_lists_per_submodule_what_was_not_read(monkeypatch):
    gitmodules = (b'[submodule "lib"]\n\tpath = lib\n\turl = https://example.com/lib.git\n'
                  b'[submodule "tools"]\n\tpath = third_party/tools\n'
                  b'\turl = https://example.com/tools.git\n')
    archive = make_tarball([('.gitmodules', gitmodules, 0o644),
                            ('requirements.txt', b'flask==3.0.0\n', 0o644)])
    sha = 'e' * 40
    routes = {
        (network._API, '/repos/acme/demo/commits/HEAD'): (200, '可连通', 'GET', make_commit(sha)),
        (network._CODELOAD, f'/acme/demo/tar.gz/{sha}'): (200, '可连通', 'GET', archive),
    }
    calls = []
    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange(routes, calls))
    data = network.fetch_repo('acme/demo')
    assert data['complete'] is True, data['notes']
    joined = '\n'.join(data['notes'])
    assert 'submodule「lib」（lib）' in joined
    assert 'submodule「tools」（third_party/tools）' in joined
    assert '未读取' in joined and 'pyproject.toml' in joined


def test_fetch_lists_lfs_pointer_what_was_not_read(monkeypatch):
    pointer = ('version https://git-lfs.github.com/spec/v1\n'
               'oid sha256:' + 'b' * 64 + '\nsize 123456789\n').encode()
    archive = make_tarball([('model.gguf', pointer, 0o644)])
    sha = 'f' * 40
    routes = {
        (network._API, '/repos/acme/demo/commits/HEAD'): (200, '可连通', 'GET', make_commit(sha)),
        (network._CODELOAD, f'/acme/demo/tar.gz/{sha}'): (200, '可连通', 'GET', archive),
    }
    calls = []
    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange(routes, calls))
    data = network.fetch_repo('acme/demo')
    assert data['complete'] is True, data['notes']
    joined = '\n'.join(data['notes'])
    assert 'model.gguf：Git LFS 指针' in joined
    assert '未下载' in joined and '未读取' in joined


def test_fixture_lists_lfs_pointer_and_per_submodule_notes(tmp_path):
    from repocheck.fixture import snapshot_from_fixture
    (tmp_path / '.gitmodules').write_text(
        '[submodule "lib"]\n\tpath = lib\n\turl = https://github.com/acme/lib.git\n')
    (tmp_path / 'model.gguf').write_text(
        'version https://git-lfs.github.com/spec/v1\noid sha256:' + 'b' * 64 + '\nsize 42\n')
    snapshot = snapshot_from_fixture(tmp_path)
    assert snapshot.complete is True
    assert all(isinstance(n, str) for n in snapshot.notes)
    joined = '\n'.join(snapshot.notes)
    assert 'submodule「lib」（lib）' in joined
    assert 'model.gguf：Git LFS 指针' in joined and '42 字节' in joined


def test_head_snapshot_prefix_is_stripped_like_a_sha_archive():
    """The no-sha fallback names the root `<repo>-HEAD`; paths must still be relative."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w:gz') as archive:
        for path, body in [('package.json', b'{"engines":{"node":">=20"}}'),
                           ('.github/workflows/ci.yml',
                            b'        node-version: [18.x, 22.x]\n')]:
            info = tarfile.TarInfo('demo-HEAD/' + path)
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
    files, paths, lfs, notes, truncated = network.scan_archive(io.BytesIO(raw.getvalue()),
                                                    50 * 1024 * 1024)
    assert set(paths) == {'package.json', '.github/workflows/ci.yml'}
    assert '.github/workflows/ci.yml' in files


def test_budget_skipped_files_are_listed_item_by_item():
    """Files the read budget skipped must appear by name, not just as a count."""
    entries = [(f'src/mod{i}.json', b'{}', 0o644) for i in range(10)]
    entries.append(('requirements.txt', b'flask==3.0.0\n', 0o644))
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024, max_files=4)
    assert 'requirements.txt' in files
    listed = [text for text, incomplete in notes if '未读取' in text]
    assert listed and not any(flag for text, flag in notes if '未读取' in text)
    for i in range(4, 10):
        assert f'src/mod{i}.json' in listed[0]
    assert '结论不受影响' in listed[0]


def test_dropped_manifests_are_listed_with_the_skipped_files():
    entries = [(f'pkg{i}/package.json', b'{"engines":{"node":">=20"}}', 0o644)
               for i in range(4)]
    entries += [(f'src/mod{i}.json', b'{}', 0o644) for i in range(3)]
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024, max_files=3)
    dropped = [text for text, incomplete in notes if '覆盖范围不完整' in text]
    assert dropped and any(flag for text, flag in notes if '覆盖范围不完整' in text)
    assert 'pkg3/package.json' in dropped[0]


def test_max_file_bytes_override_shrinks_the_per_file_cap():
    entries = [('requirements.txt', b'flask==3.0.0\n' * 40, 0o644)]
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024, file_bytes=32)
    assert 'requirements.txt' not in files
    assert any('单文件超过 32 字节上限' in text for text, _ in notes)


def test_long_skip_list_is_capped_with_a_total():
    entries = [(f'src/mod{i:03}.json', b'{}', 0o644) for i in range(150)]
    entries.append(('requirements.txt', b'flask==3.0.0\n', 0o644))
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024, max_files=5)
    listed = [text for text, _ in notes if '未读取' in text]
    assert listed
    assert '等 146 个' in listed[0]
    assert 'src/mod149.json' not in listed[0]


def test_oversized_lock_head_is_reported_as_truncated():
    """B3: a head-cut lock is marked truncated; an oversized non-lock is not."""
    uv = 'version = 1\nrequires-python = ">=3.11"\n' + '# pad\n' * 40000
    pl = '{"name":"x","lockfileVersion":3}' + ' ' * 250000
    big = '[project]\nname="x"\n' + '# pad\n' * 40000
    entries = [('uv.lock', uv.encode(), 0o644),
               ('package-lock.json', pl.encode(), 0o644),
               ('pyproject.toml', big.encode(), 0o644),
               ('requirements.txt', b'flask==3.0.0\n', 0o644)]
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024)
    assert set(truncated) == {'uv.lock', 'package-lock.json'}
    assert files['uv.lock'].startswith('version = 1')
    assert 'pyproject.toml' not in files
    uv_note = [text for text, _ in notes if 'uv.lock' in text]
    assert uv_note and '内容不完整（已截断）' in uv_note[0]
    assert '仅读取开头' in uv_note[0]
    # Truncation alone must not mark the run incomplete.
    assert not any(flag for _, flag in notes)


def test_small_file_bytes_override_does_not_mislabel_a_short_lock():
    """B3: a lock the head read in full is never labeled truncated."""
    entries = [('uv.lock', b'requires-python = ">=3.11"\n', 0o644)]
    files, paths, lfs, notes, truncated = network.scan_archive(
        io.BytesIO(make_tarball(entries)), 50 * 1024 * 1024, file_bytes=8)
    assert files['uv.lock'].startswith('requires-python')
    assert truncated == set()
    assert not any('截断' in text for text, _ in notes)
