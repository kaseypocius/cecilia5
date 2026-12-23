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
import threading
import uuid
import zlib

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
_SCOPE = ContextVar("cecilia_prep_scope", default=None)
_ACTIVE = {}
_SCOPE_LOCK = threading.Lock()


def _current_scope():
    scope = _SCOPE.get()
    if scope is not None:
        return scope
    # Executor threads do not inherit ContextVars on all Python versions.
    # Only infer the worker's scope when there is one unambiguous owner.
    with _SCOPE_LOCK:
        return next(iter(_ACTIVE.values())) if len(_ACTIVE) == 1 else (None, 1)


def get_prep_cache_dir():
    return _current_scope()[0]


def get_prep_leader_workers():
    return _current_scope()[1]


@contextmanager
def prep_cache_scope(cache_dir, *, leader_workers=1):
    """Bind a preparation cache directory for the current task and helper threads."""
    scope = (cache_dir or None, max(1, int(leader_workers or 1)))
    token = _SCOPE.set(scope)
    key = object()
    with _SCOPE_LOCK:
        _ACTIVE[key] = scope
    try:
        yield
    finally:
        with _SCOPE_LOCK:
            del _ACTIVE[key]
        _SCOPE.reset(token)


def file_signature(path):
    """Return a canonical path, file identity and modification metadata for cache keying."""
    real = os.path.realpath(path)
    st = os.stat(real)
    return (real, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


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
    cache_dir, leader_workers = _current_scope()
    if not cache_dir or not can_cache_bytes(cache_dir, estimated_bytes):
        return (compute_only_fn or (lambda: compute_and_save_fn(None)))()

    key_hex = make_key(*key_parts)
    entry_path = os.path.join(cache_dir, f"{key_hex}{suffix}")

    # Raw native banks and .npy payloads lack an integrity check. Stream a
    # checksum with bounded memory, before allocating any native tables.
    checksum_path = entry_path + ".crc"
    def checksum(path):
        value = 0
        with open(path, 'rb') as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b''):
                value = zlib.crc32(block, value)
        return value.to_bytes(4, 'little')

    def load():
        try:
            with open(checksum_path, 'rb') as handle:
                expected = handle.read(5)
            if checksum(entry_path) == expected:
                return load_fn(entry_path)
        except (InterruptedError, MemoryError):
            raise
        except Exception:
            pass
        return _UNSET

    hit = load()
    if hit is not _UNSET:
        return hit

    lock_path = os.path.join(cache_dir, f"{key_hex}.lock")
    try:
        lock_ctx = _exclusive_lock(lock_path, on_wait=on_wait)
        lock_ctx.__enter__()
    except InterruptedError:
        raise
    except OSError:
        return (compute_only_fn or (lambda: compute_and_save_fn(None)))()

    tmp_path = _temp_sibling(cache_dir, key_hex, suffix)
    try:
        hit = load()
        if hit is not _UNSET:
            return hit
        from .RenderMemory import preparation_worker_scope
        with preparation_worker_scope(leader_workers):
            result = compute_and_save_fn(tmp_path)
        if os.path.exists(tmp_path):
            try:
                # Publish the data last. Readers missing either file retry
                # under this same lock, including after a failed leader.
                digest = checksum(tmp_path)
                with open(checksum_path, 'wb') as handle:
                    handle.write(digest)
                os.replace(tmp_path, entry_path)
            except OSError:
                pass
        return result
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        lock_ctx.__exit__(None, None, None)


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
