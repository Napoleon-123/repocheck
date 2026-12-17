"""On-disk cache for anonymous GitHub fetches.

Caches one extracted snapshot per ``owner/repo`` (the ref is always the default
branch) with a 24-hour TTL, so a repeated run does not spend the anonymous API
quota or re-download the archive. The cache lives in a platform cache directory
(``REPOCHECK_CACHE_DIR`` overrides) and never writes into the evaluated
repository. Corrupt or expired entries are treated as absent.
"""
import json
import os
import sys
import time
from pathlib import Path

_TTL_SECONDS = 24 * 3600
_SNAPSHOT_KEYS = ('sha', 'ref', 'languages', 'files', 'paths', 'lfs', 'truncated',
                  'complete', 'notes')


def cache_dir() -> Path:
    override = os.environ.get('REPOCHECK_CACHE_DIR')
    if override:
        return Path(override)
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Caches' / 'repocheck'
    return Path.home() / '.cache' / 'repocheck'


def _safe_name(repo: str) -> str:
    return ''.join(c if c.isalnum() or c in '-._' else '_' for c in repo)


def snapshot_payload(report: dict) -> dict:
    """The cacheable part of a fetch report: no request log, everything else."""
    return {key: report.get(key) for key in _SNAPSHOT_KEYS}


def load_snapshot(repo: str, *, ttl: int | None = None) -> dict | None:
    path = cache_dir() / (_safe_name(repo) + '.json')
    try:
        age = time.time() - path.stat().st_mtime
        raw = path.read_text(encoding='utf-8')
    except OSError:
        return None
    if age < 0 or age > (_TTL_SECONDS if ttl is None else ttl):
        return None
    try:
        entry = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(entry, dict):
        return None
    snapshot = entry.get('snapshot')
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('files'), dict) \
            or not isinstance(snapshot.get('paths'), list) \
            or not isinstance(snapshot.get('notes'), list):
        return None
    return snapshot


def save_snapshot(repo: str, report: dict, *, ref: str,
                  max_files: int | None = None, max_file_bytes: int | None = None) -> bool:
    """Persist a fetch report; ``max_files``/``max_file_bytes`` record the read
    budget so a later, deeper request can tell this snapshot apart from a
    shallower one instead of being served from cache."""
    payload = snapshot_payload(report)
    if max_files is not None:
        payload['max_files'] = max_files
    if max_file_bytes is not None:
        payload['max_file_bytes'] = max_file_bytes
    entry = {'repo': repo, 'ref': ref, 'saved_at': time.time(),
             'snapshot': payload}
    try:
        directory = cache_dir()
        directory.mkdir(parents=True, exist_ok=True)
        temp = directory / (_safe_name(repo) + '.tmp')
        temp.write_text(json.dumps(entry, ensure_ascii=False), encoding='utf-8')
        os.replace(temp, directory / (_safe_name(repo) + '.json'))
        return True
    except OSError:
        return False


def _workflow_path(target: str) -> Path:
    return cache_dir() / 'workflows' / (_safe_name(target) + '.json')


def load_workflow(target: str, *, ttl: int | None = None) -> str | None:
    """Cached text of one fetched external reusable workflow, or None.

    Same lifecycle rules as the snapshot cache: expired or corrupt entries
    behave as absent, nothing is ever written outside the cache directory.
    """
    path = _workflow_path(target)
    try:
        age = time.time() - path.stat().st_mtime
        raw = path.read_text(encoding='utf-8')
    except OSError:
        return None
    if age < 0 or age > (_TTL_SECONDS if ttl is None else ttl):
        return None
    try:
        entry = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(entry, dict) or entry.get('target') != target:
        return None
    text = entry.get('text')
    return text if isinstance(text, str) and text else None


def save_workflow(target: str, text: str) -> bool:
    """Persist one fetched external workflow; failures simply skip the cache."""
    entry = {'target': target, 'saved_at': time.time(), 'text': text}
    try:
        directory = _workflow_path(target).parent
        directory.mkdir(parents=True, exist_ok=True)
        temp = directory / (_safe_name(target) + '.tmp')
        temp.write_text(json.dumps(entry, ensure_ascii=False), encoding='utf-8')
        os.replace(temp, _workflow_path(target))
        return True
    except OSError:
        return False
