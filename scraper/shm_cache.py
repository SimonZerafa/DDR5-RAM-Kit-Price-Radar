"""Volatile RAM-only (``/dev/shm`` ``tmpfs``) cache helpers across server restarts.

Stores ephemeral session caches in ``/dev/shm/ddr5-ram-price-radar`` (with ``0700``
directory and ``0600`` file permissions) so state survives ``server.py`` restarts while
remaining strictly in volatile memory (never written to persistent project disk).
Falls back silently to no-ops when ``/dev/shm`` is unavailable.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional


SHM_ROOT = Path("/dev/shm")
SHM_DIR = SHM_ROOT / f"ddr5-ram-price-radar-{os.getuid()}"
_shm_lock = threading.Lock()


def is_shm_available() -> bool:
    """Return True when ``/dev/shm`` exists and is writable."""
    return SHM_ROOT.is_dir() and os.access(SHM_ROOT, os.W_OK)


def shm_load_json(filename: str, shm_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Read a JSON object from ``/dev/shm/ddr5-ram-price-radar/<filename>``, or return None."""
    target_dir = shm_dir or SHM_DIR
    if shm_dir is None and not is_shm_available():
        return None
    path = target_dir / filename
    try:
        if target_dir.is_symlink() or path.is_symlink() or not path.is_file():
            return None
        if target_dir.stat().st_uid != os.getuid() or path.stat().st_uid != os.getuid():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def shm_save_json(filename: str, payload: Dict[str, Any], shm_dir: Optional[Path] = None) -> bool:
    """Atomically write a JSON object to ``/dev/shm/ddr5-ram-price-radar/<filename>``."""
    target_dir = shm_dir or SHM_DIR
    if shm_dir is None and not is_shm_available():
        return False
    path = target_dir / filename
    tmp = path.with_suffix(".tmp")
    try:
        with _shm_lock:
            target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            if target_dir.is_symlink() or target_dir.stat().st_uid != os.getuid():
                return False
            os.chmod(target_dir, 0o700)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False))
            os.chmod(tmp, 0o600)
            tmp.replace(path)
        return True
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return False
