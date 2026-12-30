"""
ducksdrive/core/rclone_config.py - Module for managing Rclone remote configurations in DucksDrive.

Part of DucksDrive: Modern Rclone GUI & Cloud Drive Client for Linux.
Official Website: https://patopatetico2-lab.github.io/ducksdrive/
Source Repository: https://github.com/Patopatetico2-lab/ducksdrive

Handles listing existing remotes and creating new OAuth-based cloud remotes
in a background thread to prevent blocking the Qt event loop.
"""

import gc
import json
import logging
import os
import re
import select
import shutil
import subprocess
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, QThread, Signal, Slot

from ducksdrive.i18n import tr

logger = logging.getLogger(__name__)


class BackgroundTask(QThread):
    """Runs a single blocking callable off the GUI thread and emits itself when done."""

    completed = Signal(object)  # emits this task; read `.result` afterwards

    def __init__(self, func: Callable[..., Any], *args: Any) -> None:
        super().__init__()
        self._func = func
        self._args = args
        self.result: Any = None
        self.callback: Optional[Callable[[Any], None]] = None

    def run(self) -> None:
        try:
            self.result = self._func(*self._args)
        except Exception as exc:
            logger.error("Background task %s failed: %s", getattr(self._func, "__name__", self._func), exc)
            self.result = None
        self.completed.emit(self)


class TaskRunner(QObject):
    """
    Runs blocking callables one at a time (FIFO) in background threads and delivers each
    result to its callback on the thread that owns the runner (the GUI thread).

    Serial execution keeps ordering guarantees, e.g. "add bookmark" always finishes
    before a following "remove bookmark".
    """

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._queue: Deque[Tuple[Callable[..., Any], Tuple[Any, ...], Optional[Callable[[Any], None]]]] = deque()
        self._current: Optional[BackgroundTask] = None

    def submit(
        self,
        func: Callable[..., Any],
        *args: Any,
        callback: Optional[Callable[[Any], None]] = None,
    ) -> None:
        """Queues `func(*args)`; `callback(result)` runs in the GUI thread (result is None on failure)."""
        self._queue.append((func, args, callback))
        self._start_next()

    def _start_next(self) -> None:
        if self._current is not None or not self._queue:
            return
        func, args, callback = self._queue.popleft()
        task = BackgroundTask(func, *args)
        task.callback = callback
        task.completed.connect(self._on_completed)
        self._current = task
        task.start()

    @Slot(object)
    def _on_completed(self, task: BackgroundTask) -> None:
        if task is not self._current:
            task.callback = None
            task.deleteLater()
            return  # already drained by wait_all()
        task.wait()  # the thread is only returning from run(); this is instantaneous
        self._current = None
        callback = task.callback
        task.callback = None
        task.deleteLater()
        if callback is not None:
            try:
                callback(task.result)
            except Exception:
                logger.exception("Background task callback failed")
        self._start_next()

    def wait_all(self, timeout_ms: int = 5000, run_queued: bool = True) -> None:
        """
        Waits for the active background task (and optionally queued tasks) to finish.
        Pass `run_queued=False` on shutdown when unstarted tasks (e.g. UI refreshes)
        should be discarded instead of spawned.
        """
        if not run_queued:
            self._queue.clear()
        gc.collect()
        deadline = time.monotonic() + timeout_ms / 1000.0
        while self._current is not None or (run_queued and self._queue):
            if self._current is None:
                self._start_next()
                continue
            remaining = int((deadline - time.monotonic()) * 1000)
            if remaining <= 0 or not self._current.wait(remaining):
                logger.warning("Timed out waiting for background tasks to finish.")
                return
            finished_task = self._current
            self._current = None
            finished_task.callback = None
            finished_task.deleteLater()

# Commonly used cloud storage providers supported by Rclone
SUPPORTED_REMOTE_TYPES = [
    {"type": "drive", "label": "Google Drive"},
    {"type": "onedrive", "label": "Microsoft OneDrive"},
    {"type": "dropbox", "label": "Dropbox"},
    {"type": "protondrive", "label": "Proton Drive"},
    {"type": "mega", "label": "Mega"},
    {"type": "box", "label": "Box"},
    {"type": "pcloud", "label": "pCloud"},
    {"type": "s3", "label": "Amazon S3 / R2 / Wasabi / MinIO"},
    {"type": "b2", "label": "Backblaze B2"},
    {"type": "webdav", "label": "Nextcloud / WebDAV"},
    {"type": "smb", "label": "SMB / Samba (NAS Local)"},
    {"type": "ftp", "label": "FTP"},
    {"type": "sftp", "label": "SFTP"},
    {"type": "crypt", "label": "Cofre Criptografado (Rclone Crypt)"},
]

# Ready-to-use S3 provider presets: (label, rclone provider key, region hint, endpoint hint)
S3_PROVIDER_PRESETS: Tuple[Tuple[str, str, str, str], ...] = (
    ("Amazon S3 (AWS)", "AWS", "us-east-1 (ou vazio para padrão)", ""),
    ("Cloudflare R2", "Cloudflare", "auto", "https://<ACCOUNT_ID>.r2.cloudflarestorage.com"),
    ("Wasabi", "Wasabi", "us-east-1 (ex: us-east-1, eu-central-1)", "s3.wasabisys.com"),
    ("MinIO (Self-Hosted)", "Minio", "us-east-1 (opcional)", "https://minio.example.com:9000"),
    ("Outro S3-Compatível", "Other", "us-east-1 (opcional)", "https://s3.example.com"),
)

PROVIDER_WEB_URLS: Dict[str, str] = {
    "drive": "https://drive.google.com/",
    "onedrive": "https://onedrive.live.com/",
    "dropbox": "https://www.dropbox.com/home",
    "protondrive": "https://drive.proton.me/",
    "mega": "https://mega.nz/fm",
    "box": "https://app.box.com/",
    "pcloud": "https://my.pcloud.com/",
    "b2": "https://secure.backblaze.com/b2_buckets.htm",
}


_SENSITIVE_PARAMS = {
    "pass",
    "password",
    "password2",
    "secret_access_key",
    "access_key_id",
    "account",
    "key",
    "token",
    "client_secret",
    "service_account_credentials",
    "2fa",
    "--rc-pass",
    "--password-command",
}

_SENSITIVE_FLAG_SUFFIXES = (
    "-pass",
    "-password",
    "-password2",
    "-secret",
    "-secret-access-key",
    "-access-key-id",
    "-client-secret",
    "-service-account-credentials",
    "-token",
    "-2fa",
    "-b2-key",
    "-b2-account",
    "-password-command",
)

_URL_CREDENTIALS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@\s]+:)([^@\s]+)(@)")


def _is_sensitive_arg(token: str) -> bool:
    """Returns True if an argument key or CLI flag carries sensitive credentials."""
    low = token.lower()
    if low in _SENSITIVE_PARAMS:
        return True
    return low.startswith("--") and any(low.endswith(sfx) for sfx in _SENSITIVE_FLAG_SUFFIXES)


def mask_command(cmd: List[str]) -> str:
    """Returns the command line as a string with sensitive values, flags, and URL credentials hidden."""
    masked: List[str] = []
    for i, arg in enumerate(cmd):
        if i > 0 and _is_sensitive_arg(cmd[i - 1]):
            masked.append("******")
        elif "=" in arg and _is_sensitive_arg(arg.split("=", 1)[0]):
            key = arg.split("=", 1)[0]
            masked.append(f"{key}=******")
        else:
            masked.append(_URL_CREDENTIALS_RE.sub(r"\1******\3", arg))
    return " ".join(masked)



_REMOTE_NAMES_CACHE: Optional[Tuple[str, int, int, List[str]]] = None
_REMOTE_TYPES_CACHE: Dict[str, str] = {}
_REMOTE_TYPES_STAMP: Optional[Tuple[str, int, int]] = None
_RCLONE_CONF_PATH_CACHE: Optional[Tuple[Optional[str], str]] = None
_RCLONE_VERSION_CACHE: Optional[Tuple[int, int, int]] = None


def _get_conf_stamp(conf_path: str) -> Optional[Tuple[str, int, int]]:
    try:
        st = os.stat(conf_path)
        return (conf_path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _sync_remote_types_cache_stamp(conf_path: str) -> Optional[Tuple[str, int, int]]:
    """Invalidates `_REMOTE_TYPES_CACHE` whenever `rclone.conf` path, mtime, or size changes."""
    global _REMOTE_TYPES_STAMP
    stamp = _get_conf_stamp(conf_path)
    if stamp != _REMOTE_TYPES_STAMP:
        _REMOTE_TYPES_CACHE.clear()
        _REMOTE_TYPES_STAMP = stamp
    return stamp


def invalidate_rclone_caches() -> None:
    """Clears in-memory rclone config/version caches (call after settings or remote mutations)."""
    global _REMOTE_NAMES_CACHE, _REMOTE_TYPES_STAMP, _RCLONE_CONF_PATH_CACHE
    _REMOTE_NAMES_CACHE = None
    _REMOTE_TYPES_STAMP = None
    _REMOTE_TYPES_CACHE.clear()
    _RCLONE_CONF_PATH_CACHE = None


def _get_default_rclone_conf_path() -> str:
    """Returns the default, legacy (~/.rclone.conf), or RCLONE_CONFIG path without spawning a subprocess."""
    env_path = os.environ.get("RCLONE_CONFIG")
    if env_path:
        return os.path.expanduser(env_path)
    xdg = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    primary = os.path.join(xdg, "rclone", "rclone.conf")
    if os.path.isfile(primary):
        return primary
    legacy = os.path.expanduser("~/.rclone.conf")
    if os.path.isfile(legacy):
        return legacy
    return primary


def get_clean_env(include_keyring: bool = True) -> Dict[str, str]:
    """
    Returns a clean environment for external subprocesses (browsers, file managers, rclone)
    stripped of AppImage/PyInstaller/bundled Qt library overrides.
    """
    env = os.environ.copy()
    for var in (
        "LD_LIBRARY_PATH",
        "APPDIR",
        "QT_PLUGIN_PATH",
        "QML2_IMPORT_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "PYTHONHOME",
    ):
        env.pop(var, None)
    if include_keyring:
        try:
            from ducksdrive.system.keyring_manager import get_password_command, is_keyring_available
            from ducksdrive.core.rclone_settings import load_config

            if load_config().get("use_system_keyring"):
                if is_keyring_available():
                    env["RCLONE_PASSWORD_COMMAND"] = get_password_command()
        except Exception:
            pass
    return env


def get_rclone_conf_path() -> str:
    """Returns the active rclone config path (RCLONE_CONFIG, cached `rclone config file`, or the default)."""
    global _RCLONE_CONF_PATH_CACHE
    env_path = os.environ.get("RCLONE_CONFIG")
    if env_path:
        return os.path.expanduser(env_path)
    if _RCLONE_CONF_PATH_CACHE is not None and _RCLONE_CONF_PATH_CACHE[0] == env_path:
        return _RCLONE_CONF_PATH_CACHE[1]
    try:
        res = subprocess.run(
            [get_rclone_path(), "config", "file"],
            capture_output=True,
            text=True,
            timeout=5,
            env=get_clean_env(include_keyring=False),
        )
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        if res.returncode == 0 and lines:
            resolved = lines[-1]
            _RCLONE_CONF_PATH_CACHE = (env_path, resolved)
            return resolved
    except Exception:
        pass
    fallback = _get_default_rclone_conf_path()
    _RCLONE_CONF_PATH_CACHE = (env_path, fallback)
    return fallback


def get_rclone_path() -> str:
    """
    Locates the rclone executable in the system PATH.

    Returns:
        str: Absolute path to the rclone executable.

    Raises:
        FileNotFoundError: If rclone binary is not found.
    """
    path = shutil.which("rclone")
    if not path:
        raise FileNotFoundError("The 'rclone' executable was not found in system PATH.")
    return path


def list_remotes() -> Dict[str, Dict[str, Any]]:
    """
    Retrieves configured remotes using `rclone config dump`.

    Returns:
        Dict[str, Dict[str, Any]]: Dictionary mapping remote names to their configuration.
    """
    rclone_bin = get_rclone_path()
    try:
        result = subprocess.run(
            [rclone_bin, "config", "dump"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
            env=get_clean_env()
        )
        data = json.loads(result.stdout)
        if isinstance(data, dict):
            for rem_name, rem_data in data.items():
                if isinstance(rem_data, dict) and rem_data.get("type"):
                    _REMOTE_TYPES_CACHE[rem_name.rstrip(":")] = str(rem_data["type"]).strip().lower()
            return data
    except (subprocess.CalledProcessError, json.JSONDecodeError, subprocess.TimeoutExpired) as err:
        logger.warning("Failed to dump rclone config as JSON: %s. Falling back to listremotes.", err)

    # Fallback to `rclone listremotes`
    try:
        result = subprocess.run(
            [rclone_bin, "listremotes"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
            env=get_clean_env()
        )
        remotes: Dict[str, Dict[str, Any]] = {}
        for line in result.stdout.splitlines():
            name = line.strip().rstrip(":")
            if name:
                remotes[name] = {"type": "unknown"}
        return remotes
    except Exception as exc:
        logger.error("Failed to list rclone remotes: %s", exc)
        return {}


def _list_remote_names_from_conf_fast() -> Optional[List[str]]:
    """
    Reads remote names directly from an unencrypted rclone.conf using an mtime+size cache.
    Returns None if the config file is missing, encrypted, or has no sections.
    """
    global _REMOTE_NAMES_CACHE
    conf_path = _get_default_rclone_conf_path()
    stamp = _sync_remote_types_cache_stamp(conf_path)
    if stamp is None:
        return None
    _, mtime_ns, size = stamp

    if (
        _REMOTE_NAMES_CACHE is not None
        and _REMOTE_NAMES_CACHE[0] == conf_path
        and _REMOTE_NAMES_CACHE[1] == mtime_ns
        and _REMOTE_NAMES_CACHE[2] == size
    ):
        return list(_REMOTE_NAMES_CACHE[3])

    names: List[str] = []
    seen_section = False
    current_section: Optional[str] = None
    try:
        with open(conf_path, "r", encoding="utf-8", errors="ignore") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or line.startswith(";"):
                    if "RCLONE ENCRYPTED" in line.upper():
                        return None
                    continue
                if "RCLONE_ENCRYPT" in line or "RCLONE ENCRYPTED" in line.upper():
                    return None
                if line.startswith("[") and line.endswith("]") and len(line) > 2:
                    seen_section = True
                    section_name = line[1:-1].strip()
                    current_section = section_name or None
                    if section_name:
                        names.append(section_name)
                elif not seen_section:
                    return None
                elif current_section and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip().lower() == "type":
                        _REMOTE_TYPES_CACHE[current_section] = v.strip().lower()
    except OSError:
        return None

    if not seen_section:
        return None

    result = sorted(set(names))
    _REMOTE_NAMES_CACHE = (conf_path, mtime_ns, size, result)
    return list(result)


def list_remote_names() -> List[str]:
    """
    Returns a sorted list of configured remote names (without trailing colons).

    Returns:
        List[str]: List of remote names.
    """
    fast_names = _list_remote_names_from_conf_fast()
    if fast_names is not None:
        return fast_names
    remotes = list_remotes()
    return sorted(list(remotes.keys()))


def get_remote_type_fast(remote_name: str) -> Optional[str]:
    """
    Reads the remote backend `type` directly from rclone.conf without spawning a subprocess,
    falling back to the in-memory type cache populated by `list_remotes()` (works with encrypted configs).
    Safe to call on the GUI thread.
    """
    clean_name = remote_name.rstrip(":")
    conf_path = _get_default_rclone_conf_path()
    _sync_remote_types_cache_stamp(conf_path)

    if os.path.isfile(conf_path):
        in_section = False
        try:
            with open(conf_path, "r", encoding="utf-8", errors="ignore") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or line.startswith(";"):
                        continue
                    if "RCLONE_ENCRYPT" in line or "RCLONE ENCRYPTED" in line.upper():
                        break
                    if line.startswith("[") and line.endswith("]"):
                        in_section = (line[1:-1].strip() == clean_name)
                        continue
                    if in_section and "=" in line:
                        k, v = line.split("=", 1)
                        if k.strip().lower() == "type":
                            rtype = v.strip().lower()
                            _REMOTE_TYPES_CACHE[clean_name] = rtype
                            return rtype
        except OSError:
            pass
    return _REMOTE_TYPES_CACHE.get(clean_name)


def has_custom_drive_client_id(remote_name: str) -> bool:
    """Returns True if the given Google Drive remote configures its own OAuth `client_id` in rclone.conf."""
    cid, _ = get_drive_client_credentials(remote_name)
    return bool(cid)


def get_drive_client_credentials(remote_name: str) -> Tuple[str, str]:
    """
    Reads (client_id, client_secret) for the given remote directly from an unencrypted rclone.conf.
    Safe to call on the GUI thread. Returns ("", "") if not present or encrypted.
    """
    clean_name = remote_name.rstrip(":")
    conf_path = _get_default_rclone_conf_path()
    _sync_remote_types_cache_stamp(conf_path)
    if not os.path.isfile(conf_path):
        return "", ""
    in_section = False
    client_id = ""
    client_secret = ""
    try:
        with open(conf_path, "r", encoding="utf-8", errors="ignore") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or line.startswith(";"):
                    continue
                if "RCLONE_ENCRYPT" in line or "RCLONE ENCRYPTED" in line.upper():
                    return "", ""
                if line.startswith("[") and line.endswith("]"):
                    in_section = (line[1:-1].strip() == clean_name)
                    continue
                if in_section and "=" in line:
                    k, v = line.split("=", 1)
                    key = k.strip().lower()
                    if key == "client_id":
                        client_id = v.strip()
                    elif key == "client_secret":
                        client_secret = v.strip()
    except OSError:
        return "", ""
    return client_id, client_secret


def get_remote_oauth_health(remote_name: str) -> Optional[str]:
    """
    Checks OAuth token health directly from an unencrypted rclone.conf (safe on GUI thread).
    Returns 'invalid_token', 'expiring_no_refresh', or None when healthy/unknown/encrypted.
    Never logs token contents.
    """
    clean_name = remote_name.rstrip(":")
    conf_path = _get_default_rclone_conf_path()
    _sync_remote_types_cache_stamp(conf_path)
    if not os.path.isfile(conf_path):
        return None
    in_section = False
    raw_token = ""
    try:
        with open(conf_path, "r", encoding="utf-8", errors="ignore") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or line.startswith(";"):
                    continue
                if "RCLONE_ENCRYPT" in line or "RCLONE ENCRYPTED" in line.upper():
                    return None
                if line.startswith("[") and line.endswith("]"):
                    in_section = line[1:-1].strip() == clean_name
                    continue
                if in_section and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip().lower() == "token":
                        raw_token = v.strip()
                        break
    except OSError:
        return None

    if not raw_token:
        return None
    try:
        tok = json.loads(raw_token)
    except Exception:
        return "invalid_token"
    if not isinstance(tok, dict):
        return "invalid_token"

    refresh_token = str(tok.get("refresh_token") or "").strip()
    expiry_raw = str(tok.get("expiry") or "").strip()
    if not refresh_token and expiry_raw:
        # Sanitize Go/rclone RFC3339 nanosecond timestamps and trailing 'Z' for Python 3.10 fromisoformat().
        expiry_norm = re.sub(r"\.(\d{6})\d+", r".\1", expiry_raw)
        if expiry_norm.endswith(("Z", "z")):
            expiry_norm = expiry_norm[:-1] + "+00:00"
        try:
            exp_dt = datetime.fromisoformat(expiry_norm)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            if (exp_dt.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds() <= 86400:
                return "expiring_no_refresh"
        except ValueError:
            return None
    return None


def backup_rclone_conf(use_subprocess: bool = False, conf_path: Optional[str] = None, keep: int = 5) -> Optional[str]:
    """
    Creates a timestamped, mode-0600 backup copy of `rclone.conf` before mutations,
    keeping up to `keep` recent rotated backups alongside the original `.bak` fallback.
    """
    target = conf_path or (get_rclone_conf_path() if use_subprocess else _get_default_rclone_conf_path())
    if not os.path.isfile(target):
        return None
    bak_latest = f"{target}.bak"
    try:
        if not os.path.exists(bak_latest):
            shutil.copy2(target, bak_latest)
            os.chmod(bak_latest, 0o600)
        ts = time.strftime("%Y%m%d-%H%M%S")
        rotated = f"{target}.{ts}.bak"
        idx = 1
        while os.path.exists(rotated):
            rotated = f"{target}.{ts}-{idx}.bak"
            idx += 1
        shutil.copy2(target, rotated)
        os.chmod(rotated, 0o600)
        # Prune oldest rotated backups beyond `keep`
        parent = os.path.dirname(target) or "."
        base = os.path.basename(target)
        prefix = f"{base}."
        candidates = [
            os.path.join(parent, name)
            for name in os.listdir(parent)
            if name.startswith(prefix) and name.endswith(".bak") and name != f"{base}.bak"
        ]
        candidates.sort(key=lambda p: (os.path.getmtime(p), p), reverse=True)
        for old_bak in candidates[max(1, keep) :]:
            try:
                os.remove(old_bak)
            except OSError:
                pass
        return rotated
    except Exception as exc:
        logger.warning("Failed to backup rclone.conf: %s", exc)
        return None


def _backup_rclone_conf(use_subprocess: bool = False) -> None:
    """Backward-compatible wrapper around `backup_rclone_conf`."""
    backup_rclone_conf(use_subprocess=use_subprocess)


def build_backend_tuning_flags(
    remote_name: str,
    remote_type: Optional[str] = None,
    transfers: int = 4,
) -> List[str]:
    """
    Returns backend-specific rclone chunk size, pacer, and upload concurrency flags
    shared between `RcloneDaemon` (FUSE mount) and `TurboTransferWorker` (parallel copy).
    """
    clean_name = remote_name.rstrip(":")
    rtype = (remote_type or get_remote_type_fast(clean_name) or "").strip().lower()
    transfers_int = max(1, int(transfers))

    if rtype == "drive":
        if has_custom_drive_client_id(clean_name):
            return [
                "--drive-pacer-min-sleep",
                "10ms",
                "--drive-pacer-burst",
                "200",
                "--drive-chunk-size",
                "64M",
            ]
        # Gentler pacer for rclone's shared Google Drive client_id to avoid 403 rate-limit stalls
        return [
            "--drive-pacer-min-sleep",
            "50ms",
            "--drive-pacer-burst",
            "100",
            "--drive-chunk-size",
            "32M",
        ]
    if rtype == "onedrive":
        return ["--onedrive-chunk-size", "60M"]
    if rtype == "s3":
        s3_conc = str(max(4, min(16, transfers_int)))
        return ["--s3-chunk-size", "16M", "--s3-upload-concurrency", s3_conc]
    if rtype == "dropbox":
        return ["--dropbox-chunk-size", "48M"]
    if rtype == "b2":
        return ["--b2-chunk-size", "64M", "--b2-upload-cutoff", "64M"]
    if rtype in ("google cloud storage", "gcs"):
        return ["--gcs-chunk-size", "32M"]
    return []


def get_rclone_version_cached(rclone_bin: Optional[str] = None) -> Optional[Tuple[int, int, int]]:
    """
    Executes `rclone version` at most once per session and caches the `(major, minor, patch)` tuple.
    """
    global _RCLONE_VERSION_CACHE
    if _RCLONE_VERSION_CACHE is not None:
        return _RCLONE_VERSION_CACHE
    try:
        binary = rclone_bin or get_rclone_path()
        res = subprocess.run(
            [binary, "version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            env=get_clean_env(include_keyring=False),
        )
        match = re.search(r"rclone v?(\d+)\.(\d+)\.(\d+)(?:-[a-zA-Z0-9.-]+)?", res.stdout)
        if match:
            _RCLONE_VERSION_CACHE = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
            return _RCLONE_VERSION_CACHE
    except Exception as exc:
        logger.error("Could not determine rclone version: %s", exc)
    return None


def update_drive_client_credentials(remote_name: str, client_id: str, client_secret: str) -> Tuple[bool, str]:
    """
    Updates `client_id` and `client_secret` on an existing Google Drive remote via
    `rclone config update --non-interactive` without triggering an interactive OAuth browser flow.
    """
    global _REMOTE_NAMES_CACHE
    clean_name = remote_name.rstrip(":")
    if not clean_name:
        return False, tr("O nome da nuvem não pode estar vazio.")
    try:
        rclone_bin = get_rclone_path()
    except FileNotFoundError as exc:
        return False, tr(str(exc))

    _backup_rclone_conf(use_subprocess=True)
    cmd = [
        rclone_bin,
        "config",
        "update",
        "--non-interactive",
        "--",
        clean_name,
        "client_id",
        client_id.strip(),
        "client_secret",
        client_secret.strip(),
    ]
    logger.info("Updating Drive OAuth client credentials: %s", mask_command(cmd))
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            env=get_clean_env(),
        )
        _REMOTE_NAMES_CACHE = None
        if res.returncode == 0:
            return True, tr("Credenciais OAuth atualizadas para '%s'.") % clean_name
        err = (res.stderr or res.stdout or "").strip() or (tr("Código de erro: %d") % res.returncode)
        return False, err
    except Exception as exc:
        return False, str(exc)


_VFS_CHUNK_STREAMS_SUPPORT_CACHE: Optional[bool] = None


def supports_vfs_read_chunk_streams(rclone_bin: Optional[str] = None) -> bool:
    """
    Returns True if the installed rclone supports `--vfs-read-chunk-streams` (rclone >= 1.66.0).
    Result is cached in memory so `rclone version` is invoked at most once per session.
    """
    global _VFS_CHUNK_STREAMS_SUPPORT_CACHE
    if _VFS_CHUNK_STREAMS_SUPPORT_CACHE is not None:
        return _VFS_CHUNK_STREAMS_SUPPORT_CACHE
    ver = get_rclone_version_cached(rclone_bin)
    if ver is not None:
        _VFS_CHUNK_STREAMS_SUPPORT_CACHE = (ver[0], ver[1]) >= (1, 66)
        return _VFS_CHUNK_STREAMS_SUPPORT_CACHE
    _VFS_CHUNK_STREAMS_SUPPORT_CACHE = False
    return False


_SENSITIVE_OUTPUT_KEY_RE = re.compile(
    r"^(?:token|client_secret|pass|password|password2|secret_access_key|service_account_credentials)\s*=",
    re.IGNORECASE,
)


def _is_sensitive_output_line(line: str) -> bool:
    """Returns True if an rclone output line contains plaintext secret configuration values."""
    stripped = line.strip()
    if _SENSITIVE_OUTPUT_KEY_RE.match(stripped):
        return True
    low = stripped.lower()
    return '"access_token"' in low or '"refresh_token"' in low


def _format_creation_error(
    remote_type: str,
    extra_params: Dict[str, str],
    ret_code: Optional[int],
    output_lines: List[str],
) -> str:
    """Builds a concise error message for failed remote creation with actionable OAuth 403 hints."""
    meaningful: List[str] = []
    non_boilerplate: List[str] = []
    in_usage_block = False
    for line in output_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped in ("Usage:", "Flags:"):
            in_usage_block = True
            continue
        if stripped.startswith('Use "rclone '):
            in_usage_block = True
            continue
        if in_usage_block:
            if stripped.startswith("Error:") or "Fatal error:" in stripped:
                in_usage_block = False
            else:
                continue
        non_boilerplate.append(stripped)
        if any(
            marker in stripped
            for marker in ("Error:", "Description:", "Code:", "Fatal error:")
        ):
            meaningful.append(stripped)

    summary_lines = meaningful[-4:] if meaningful else non_boilerplate[-5:]
    err_summary = "\n".join(summary_lines) if summary_lines else tr("Erro desconhecido")
    msg = tr("Falha na configuração (código %s):\n%s") % (ret_code, err_summary)

    joined_low = "\n".join(output_lines).lower()
    if remote_type == "drive":
        if "redirect_uri_mismatch" in joined_low:
            msg += "\n\n" + tr(
                "Dica (redirect_uri_mismatch): no Google Cloud Console, crie o Client ID do tipo 'App para computador' (Desktop app) ou adicione http://127.0.0.1:53682/ nos URIs de redirecionamento autorizados."
            )
        elif "access_denied" in joined_low or "403" in joined_low:
            if extra_params.get("client_id"):
                msg += "\n\n" + tr(
                    "Dica (Erro 403 / access_denied): no Google Cloud Console -> Tela de permissão OAuth, adicione seu Gmail em 'Usuários de teste' (ou publique o app), confirme que o Client ID é do tipo 'App para computador' (Desktop app) e que a Google Drive API está ativada."
                )
            else:
                msg += "\n\n" + tr(
                    "Dica (Erro 403): o Client ID compartilhado do Rclone pode ser bloqueado ou sofrer rate-limit pelo Google. Informe seu próprio Client ID + Client Secret ou use o modo 'Token OAuth Manual' (rclone authorize) / 'Conta de Serviço'."
                )
    return msg


class RemoteCreationThread(QThread):
    """
    Background worker thread to run `rclone config create` asynchronously,
    preventing the GUI from freezing during OAuth browser authorization.
    """
    started_creation = Signal(str)
    output_line = Signal(str)
    finished_creation = Signal(bool, str)

    def __init__(
        self,
        remote_name: str,
        remote_type: str,
        extra_params: Optional[Dict[str, str]] = None,
        timeout: int = 300,
        parent: Optional[Any] = None,
    ) -> None:
        super().__init__(parent)
        self.remote_name = remote_name
        self.remote_type = remote_type
        self.extra_params = extra_params or {}
        self.timeout = timeout
        self._process: Optional[subprocess.Popen[bytes]] = None
        self._is_cancelled = False

    @staticmethod
    def _obscure_password_via_stdin(rclone_bin: str, password: str) -> Optional[str]:
        """Obscures a password through stdin so plaintext never appears in process argv."""
        try:
            res = subprocess.run(
                [rclone_bin, "obscure", "-"],
                input=password,
                text=True,
                capture_output=True,
                timeout=5,
                env=get_clean_env(include_keyring=False),
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except Exception as exc:
            logger.debug("Failed to pre-obscure password via stdin: %s", exc)
        return None

    @property
    def is_cancelled(self) -> bool:
        """True if the user cancelled the remote creation."""
        return self._is_cancelled

    def run(self) -> None:
        """Executes the remote configuration command and streams log messages."""
        global _REMOTE_NAMES_CACHE
        self.started_creation.emit(self.remote_name)
        try:
            rclone_bin = get_rclone_path()
        except FileNotFoundError as fnf:
            self.finished_creation.emit(False, tr(str(fnf)))
            return

        clean_name = self.remote_name.rstrip(":")
        names_before = _list_remote_names_from_conf_fast()
        _backup_rclone_conf(use_subprocess=False)

        has_direct_auth = any(
            bool(str(self.extra_params.get(k) or "").strip())
            for k in ("token", "service_account_file", "service_account_credentials")
        )

        params: Dict[str, str] = {}
        if self.remote_type in ("drive", "onedrive", "dropbox", "box", "pcloud") and not has_direct_auth:
            params["config_is_local"] = "true"
        if self.remote_type == "drive" and "scope" not in self.extra_params:
            params["scope"] = "drive"
        params.update(self.extra_params)

        cmd = [rclone_bin, "config", "create", "--no-output"]
        obscure_keys_by_type: Dict[str, Tuple[str, ...]] = {
            "mega": ("pass",),
            "ftp": ("pass",),
            "sftp": ("pass",),
            "webdav": ("pass",),
            "smb": ("pass",),
            "protondrive": ("password",),
            "crypt": ("password", "password2"),
        }
        secret_keys = obscure_keys_by_type.get(self.remote_type, ())
        present_secret_keys = [k for k in secret_keys if k in params and str(params[k])]
        if present_secret_keys:
            all_obscured = True
            obscured_map: Dict[str, str] = {}
            for k in present_secret_keys:
                obscured = self._obscure_password_via_stdin(rclone_bin, str(params[k]))
                if obscured is not None:
                    obscured_map[k] = obscured
                else:
                    all_obscured = False
                    break
            if all_obscured and len(obscured_map) == len(present_secret_keys):
                params.update(obscured_map)
                cmd.append("--no-obscure")
            else:
                cmd.append("--obscure")
        cmd.extend(["--", self.remote_name, self.remote_type])
        for key, value in params.items():
            cmd.extend([key, str(value)])

        def _cleanup_partial_remote() -> None:
            names_after = _list_remote_names_from_conf_fast()
            if (
                names_after is not None
                and clean_name in names_after
                and (names_before is None or clean_name not in names_before)
            ):
                logger.info("Removing incomplete remote '%s' after failed/cancelled setup.", clean_name)
                delete_remote(clean_name)

        logger.info("Starting background creation: %s", mask_command(cmd))
        try:
            self._process = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                env=get_clean_env()
            )

            output_lines: List[str] = []
            timed_out = False
            if self._process.stdout:
                fd = self._process.stdout.fileno()
                os.set_blocking(fd, False)
                deadline = time.time() + self.timeout
                buffer = b""

                def _drain_buffer(flush_rest: bool = False) -> None:
                    nonlocal buffer
                    while b"\n" in buffer:
                        line_bytes, buffer = buffer.split(b"\n", 1)
                        decoded = line_bytes.decode("utf-8", errors="replace").strip()
                        if decoded and not _is_sensitive_output_line(decoded):
                            output_lines.append(decoded)
                            self.output_line.emit(decoded)
                    if flush_rest and buffer.strip():
                        decoded = buffer.decode("utf-8", errors="replace").strip()
                        if decoded and not _is_sensitive_output_line(decoded):
                            output_lines.append(decoded)
                            self.output_line.emit(decoded)
                        buffer = b""

                while True:
                    if self._is_cancelled:
                        if self._process.poll() is None:
                            try:
                                self._process.terminate()
                            except Exception:
                                pass
                        break
                    if time.time() > deadline:
                        timed_out = True
                        self._process.kill()
                        break

                    ready, _, _ = select.select([fd], [], [], 1.0)
                    if ready:
                        try:
                            chunk = os.read(fd, 4096)
                            if not chunk:  # EOF
                                _drain_buffer(flush_rest=True)
                                break
                            buffer += chunk
                            _drain_buffer(flush_rest=False)
                        except BlockingIOError:
                            pass
                    elif self._process.poll() is not None:
                        # Drain any remaining bytes written just before process exit
                        while True:
                            try:
                                tail = os.read(fd, 4096)
                                if not tail:
                                    break
                                buffer += tail
                            except (BlockingIOError, OSError):
                                break
                        _drain_buffer(flush_rest=True)
                        break

                self._process.stdout.close()

            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    self._process.kill()
                    self._process.wait(timeout=2)
                except Exception:
                    pass
            ret_code = self._process.returncode
            _REMOTE_NAMES_CACHE = None
            _REMOTE_TYPES_CACHE.pop(clean_name, None)

            if timed_out:
                _cleanup_partial_remote()
                self.finished_creation.emit(False, tr("A operação excedeu o tempo limite de %ds.") % self.timeout)
                return

            if self._is_cancelled:
                _cleanup_partial_remote()
                self.finished_creation.emit(False, tr("A criação de '%s' foi cancelada.") % self.remote_name)
                return

            if ret_code == 0:
                self.finished_creation.emit(True, tr("Nuvem '%s' configurada com sucesso.") % self.remote_name)
            else:
                _cleanup_partial_remote()
                self.finished_creation.emit(
                    False,
                    _format_creation_error(self.remote_type, self.extra_params, ret_code, output_lines),
                )

        except subprocess.TimeoutExpired:
            self.cancel()
            _cleanup_partial_remote()
            self.finished_creation.emit(False, tr("A operação excedeu o tempo limite de %ds.") % self.timeout)
        except Exception as exc:
            _cleanup_partial_remote()
            self.finished_creation.emit(False, tr("Erro inesperado ao configurar nuvem: %s") % str(exc))

    def cancel(self) -> None:
        """Cancels and terminates the active process if running."""
        self._is_cancelled = True
        if self._process and self._process.poll() is None:
            try:
                self._process.terminate()
            except Exception:
                pass


def delete_remote(remote_name: str) -> bool:
    """
    Safely deletes an rclone remote by calling `rclone config delete <remote_name>`.

    Args:
        remote_name: Name of the remote to delete.

    Returns:
        bool: True if deleted successfully, False otherwise.
    """
    _backup_rclone_conf(use_subprocess=True)

    try:
        rclone_bin = get_rclone_path()
        clean_name = remote_name.rstrip(":")
        cmd = [rclone_bin, "config", "delete", "--", clean_name]
        logger.info("Executing rclone config delete: %s", " ".join(cmd))
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, env=get_clean_env())
        if res.returncode == 0:
            global _REMOTE_NAMES_CACHE
            _REMOTE_NAMES_CACHE = None
            _REMOTE_TYPES_CACHE.pop(clean_name, None)
            logger.info("Remote '%s' deleted successfully.", clean_name)
            return True
        logger.error("Failed to delete remote '%s': %s", clean_name, res.stderr.strip() or res.stdout.strip())
        return False
    except Exception as exc:
        logger.error("Exception deleting remote '%s': %s", remote_name, exc)
        return False


def check_remote_connection(remote_name: str) -> Tuple[bool, str, bool]:
    """
    Executes 'rclone about <remote>: --json --timeout 5s --contimeout 5s --retries 1 --low-level-retries 1'
    with stdin=subprocess.DEVNULL to test remote connectivity and OAuth health.

    Returns:
        Tuple[is_healthy: bool, message: str, is_oauth_expired: bool]
    """
    rclone_bin = get_rclone_path()
    clean_name = remote_name.rstrip(":")
    formatted = f"{clean_name}:"
    cmd = [
        rclone_bin,
        "about",
        formatted,
        "--json",
        "--timeout", "5s",
        "--contimeout", "5s",
        "--retries", "1",
        "--low-level-retries", "1",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=8,
            env=get_clean_env(),
        )
        if res.returncode == 0:
            return True, tr("A conexão com '%s' está saudável e autenticada com sucesso.") % clean_name, False

        err = (res.stderr or "").lower()
        is_oauth = any(
            x in err
            for x in (
                "invalid_grant",
                "token expired",
                "token has expired",
                "token revoked",
                "oauth",
                "empty token",
                "invalid_client",
                "unauthorized_client",
                "access_denied",
            )
        )
        if is_oauth:
            msg = tr("O token de autenticação OAuth para '%s' está expirado ou revogado (invalid_grant).") % clean_name
            return False, msg, True
        else:
            clean_err = res.stderr.strip() if res.stderr else tr("Código de erro: %d") % res.returncode
            return False, tr("Falha na conexão com '%s':\n%s") % (clean_name, clean_err), False
    except subprocess.TimeoutExpired:
        return False, tr("Tempo limite esgotado (timeout de 5s) ao conectar com '%s'. Verifique a sua conexão com a internet.") % clean_name, False
    except Exception as exc:
        return False, tr("Erro ao testar conexão com '%s': %s") % (clean_name, exc), False


def reconnect_remote(remote_name: str) -> Tuple[int, str]:
    """
    Reauthorizes an OAuth remote via `rclone config reconnect <remote>: --auto-confirm`.

    Returns:
        Tuple[returncode: int, output_or_error: str]
    """
    global _REMOTE_NAMES_CACHE
    rclone_bin = get_rclone_path()
    clean_name = remote_name.rstrip(":")
    formatted = f"{clean_name}:"
    cmd = [rclone_bin, "config", "reconnect", formatted, "--auto-confirm"]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
            timeout=120,
            env=get_clean_env(),
        )
        if res.returncode == 0:
            _REMOTE_NAMES_CACHE = None
        return res.returncode, res.stderr or res.stdout or ""
    except Exception as exc:
        return -1, str(exc)


def get_provider_web_url(remote_name: str) -> Optional[str]:
    """Returns the web dashboard URL for a configured cloud remote, or None if not applicable."""
    rtype = get_remote_type_fast(remote_name.rstrip(":"))
    if not rtype:
        return None
    return PROVIDER_WEB_URLS.get(rtype.lower())


def create_public_link(remote_name: str, remote_rel_path: str = "", timeout: float = 20.0) -> Tuple[bool, str]:
    """
    Generates a shareable public URL for a file or folder via `rclone link <remote>:<path>`.

    Returns:
        Tuple[bool, str]: (True, share_url) on success, or (False, error_message) on failure.
    """
    clean_name = remote_name.rstrip(":")
    if not clean_name:
        return False, tr("O nome da nuvem não pode estar vazio.")
    try:
        rclone_bin = get_rclone_path()
    except FileNotFoundError as exc:
        return False, tr(str(exc))

    clean_rel = remote_rel_path.lstrip("/")
    remote_subpath = ""
    try:
        from ducksdrive.core.rclone_settings import get_remote_config

        remote_subpath = str(get_remote_config(clean_name).get("remote_path") or "").strip().strip("/")
    except Exception:
        remote_subpath = ""
    if remote_subpath and clean_rel:
        joined_rel = f"{remote_subpath}/{clean_rel}"
    else:
        joined_rel = remote_subpath or clean_rel
    target = f"{clean_name}:{joined_rel}" if joined_rel else f"{clean_name}:"
    cmd = [rclone_bin, "link", target]
    logger.info("Generating shareable link: %s", mask_command(cmd))
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=get_clean_env(),
        )
        if res.returncode == 0 and res.stdout.strip():
            lines = [ln.strip() for ln in res.stdout.strip().splitlines() if ln.strip()]
            return True, lines[-1] if lines else res.stdout.strip()
        err = (res.stderr or res.stdout or "").strip() or (tr("Código de erro: %d") % res.returncode)
        return False, tr("Este provedor ou caminho não suporta links compartilháveis:\n%s") % err
    except subprocess.TimeoutExpired:
        return False, tr("Tempo limite esgotado ao gerar link compartilhável para '%s'.") % target
    except Exception as exc:
        return False, tr("Erro ao gerar link compartilhável: %s") % str(exc)
