"""Run-scoped cross-worker cache for deduplicating heavy offline preparation.

When OfflineRenderManager fans out concurrent time-chunk, branch, or batch
workers over the same inputs or corpus, each worker subprocess would otherwise
repeat identical CPU-intensive preparation (corpus wavetable FFT/IRFFT banks,
sinusoidal partial/noise analysis, PADsynth spectra, multi-file corpus packing).

A PrepCache entry is scoped to one render run's temporary directory (cleaned up
automatically by OfflineRenderManager). Concurrent workers coordinate via an
exclusive per-key OS file lock: the first worker (leader) computes and publishes
the exact binary payload atomically via ``os.replace``; waiting followers read
the published bytes directly without re-running any FFT/analysis work.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
import shutil
import tempfile
import uuid

import numpy as np

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None


MAX_CACHE_ENTRY_BYTES = 2 * 1024 ** 3  # 2 GiB hard cap per cached binary entry
_UNSET = object()
_PREP_CACHE_DIR = ContextVar("cecilia_prep_cache_dir", default=_UNSET)
_DEFAULT_CACHE_DIR = None
_PREP_LEADER_WORKERS = ContextVar("cecilia_prep_leader_workers", default=_UNSET)
_DEFAULT_LEADER_WORKERS = 1


def get_prep_cache_dir():
    """Return the active run-scoped preparation cache directory, or None."""
    val = _PREP_CACHE_DIR.get()
    if val is _UNSET:
        return _DEFAULT_CACHE_DIR
    return val


def get_prep_leader_workers():
    """Return the helper-thread budget available to an exclusive cache leader."""
    val = _PREP_LEADER_WORKERS.get()
    if val is _UNSET:
        return _DEFAULT_LEADER_WORKERS
    return val


@contextmanager
def prep_cache_scope(cache_dir, *, leader_workers=1):
    """Bind a preparation cache directory for the current render task and helper threads."""
    global _DEFAULT_CACHE_DIR, _DEFAULT_LEADER_WORKERS
    normalized = cache_dir or None
    lw = max(1, int(leader_workers or 1))
    token = _PREP_CACHE_DIR.set(normalized)
    lw_token = _PREP_LEADER_WORKERS.set(lw)
    prev_default = _DEFAULT_CACHE_DIR
    prev_lw = _DEFAULT_LEADER_WORKERS
    _DEFAULT_CACHE_DIR = normalized
    _DEFAULT_LEADER_WORKERS = lw
    try:
        yield
    finally:
        _DEFAULT_CACHE_DIR = prev_default
        _DEFAULT_LEADER_WORKERS = prev_lw
        _PREP_LEADER_WORKERS.reset(lw_token)
        _PREP_CACHE_DIR.reset(token)


def file_signature(path):
    """Return a canonical (realpath, size, mtime_ns) tuple for cache keying."""
    real = os.path.realpath(path)
    st = os.stat(real)
    return (real, int(st.st_size), int(st.st_mtime_ns))


def make_key(*parts):
    """Hash a JSON-serializable key tuple into a fixed SHA-256 hex digest."""
    payload = json.dumps(parts, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def can_cache_bytes(cache_dir, estimated_bytes):
    """Return True if cache_dir has safe disk headroom for estimated_bytes."""
    if not cache_dir or estimated_bytes < 0 or estimated_bytes > MAX_CACHE_ENTRY_BYTES:
        return False
    try:
        free = shutil.disk_usage(cache_dir).free
    except OSError:
        return False
    return estimated_bytes <= free // 4


@contextmanager
def _exclusive_lock(lock_path, *, on_wait=None):
    """Acquire an exclusive OS file lock; invoke on_wait() if contending."""
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if on_wait is not None:
                    on_wait()
                fcntl.flock(fd, fcntl.LOCK_EX)
        elif msvcrt is not None:  # pragma: no cover - Windows
            # Ensure at least 1 byte exists for msvcrt byte-range locking.
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                if on_wait is not None:
                    on_wait()
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:  # pragma: no cover - Windows
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        os.close(fd)


def _temp_sibling(cache_dir, key_hex, suffix):
    return os.path.join(cache_dir, f"{key_hex}.{os.getpid()}.{uuid.uuid4().hex}{suffix}.tmp")


def cached_file(key_parts, suffix, *, load_fn, compute_and_save_fn, compute_only_fn=None,
                estimated_bytes=0, on_wait=None):
    """Coordinate leader-follower caching of a binary file across worker processes.

    - If no prep cache is active (or disk headroom is insufficient), runs
      ``compute_only_fn()`` directly with zero disk I/O.
    - On a cache hit (either immediately or after waiting on the leader's lock),
      calls ``load_fn(entry_path)`` and returns its result.
    - On a cache miss as leader, calls ``compute_and_save_fn(tmp_path)`` which
      writes the exact binary payload to ``tmp_path`` and returns the in-memory
      result; ``tmp_path`` is then published atomically via ``os.replace``.
    - Any filesystem error falls back gracefully to ``compute_only_fn()``.
    """
    cache_dir = get_prep_cache_dir()
    if not cache_dir or not can_cache_bytes(cache_dir, estimated_bytes):
        return (compute_only_fn or (lambda: compute_and_save_fn(None)))()

    key_hex = make_key(*key_parts)
    entry_path = os.path.join(cache_dir, f"{key_hex}{suffix}")

    # Fast lock-free hit path: completed entries are published atomically.
    if os.path.exists(entry_path):
        try:
            return load_fn(entry_path)
        except Exception:
            pass

    lock_path = os.path.join(cache_dir, f"{key_hex}.lock")
    try:
        lock_ctx = _exclusive_lock(lock_path, on_wait=on_wait)
        lock_ctx.__enter__()
    except OSError:
        return (compute_only_fn or (lambda: compute_and_save_fn(None)))()

    should_load = False
    try:
        if os.path.exists(entry_path):
            should_load = True
        else:
            tmp_path = _temp_sibling(cache_dir, key_hex, suffix)
            try:
                from .RenderMemory import preparation_workers, preparation_worker_scope

                lw = max(preparation_workers(), get_prep_leader_workers())
                with preparation_worker_scope(lw):
                    result = compute_and_save_fn(tmp_path)
                if os.path.exists(tmp_path):
                    try:
                        os.replace(tmp_path, entry_path)
                    except OSError:
                        pass
                return result
            except BaseException:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                raise
    finally:
        lock_ctx.__exit__(None, None, None)

    if should_load:
        try:
            return load_fn(entry_path)
        except Exception:
            return (compute_only_fn or (lambda: compute_and_save_fn(None)))()


def cached_npy(key_parts, compute_fn, *, estimated_bytes=0, on_wait=None):
    """Cache a single NumPy ndarray bit-for-bit in uncompressed .npy format."""
    def _load(path):
        return np.load(path, allow_pickle=False)

    def _compute_and_save(tmp_path):
        arr = compute_fn()
        if tmp_path is not None:
            try:
                with open(tmp_path, "wb") as handle:
                    np.save(handle, arr, allow_pickle=False)
            except OSError:
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except OSError:
                    pass
        return arr

    return cached_file(
        key_parts, ".npy",
        load_fn=_load,
        compute_and_save_fn=_compute_and_save,
        compute_only_fn=compute_fn,
        estimated_bytes=estimated_bytes,
        on_wait=on_wait,
    )


def cached_npz(key_parts, compute_fn, *, pack_fn, unpack_fn, estimated_bytes=0, on_wait=None):
    """Cache a dict of NumPy arrays bit-for-bit in uncompressed .npz format."""
    def _load(path):
        with np.load(path, allow_pickle=False) as archive:
            return unpack_fn(archive)

    def _compute_and_save(tmp_path):
        result = compute_fn()
        if tmp_path is not None:
            try:
                arrays = pack_fn(result)
                with open(tmp_path, "wb") as handle:
                    np.savez(handle, **arrays)
            except OSError:
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except OSError:
                    pass
        return result

    return cached_file(
        key_parts, ".npz",
        load_fn=_load,
        compute_and_save_fn=_compute_and_save,
        compute_only_fn=compute_fn,
        estimated_bytes=estimated_bytes,
        on_wait=on_wait,
    )
