"""
ducksdrive/core/rclone_daemon.py - Virtual drive lifecycle and FUSE mount daemon for DucksDrive.

Part of DucksDrive: Modern Rclone GUI & Cloud Drive Client for Linux.
Official Website: https://patopatetico2-lab.github.io/ducksdrive/
Source Repository: https://github.com/Patopatetico2-lab/ducksdrive

Manages the background `rclone mount` subprocess with VFS cache controls,
random in-memory Remote Control (RC) credentials, and robust FUSE unmounting
with dynamic fallback to fusermount3 or fusermount.
"""

import base64
import glob
import hashlib
import logging
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, List, Optional

from PySide6.QtCore import QObject, Signal, Slot, QTimer, QCoreApplication, QThread

from ducksdrive.i18n import tr
from ducksdrive.core.rclone_config import (
    build_backend_tuning_flags,
    get_clean_env,
    get_rclone_path,
    get_remote_type_fast,
    mask_command,
    supports_vfs_read_chunk_streams,
)
from ducksdrive.core.rclone_settings import (
    _allocated_ports,
    allocate_rc_port,
    get_remote_config,
    release_rc_port,
)

logger = logging.getLogger(__name__)

DEFAULT_MOUNT_POINT = os.path.expanduser("~/CloudDrives")
DEFAULT_RC_HOST = "127.0.0.1"
DEFAULT_RC_PORT = 5572
DEFAULT_STARTUP_TIMEOUT = 30.0
xdg_data = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
LOG_DIR = os.path.join(xdg_data, "ducksdrive")


@dataclass(frozen=True)
class RCCredentials:
    """Stores in-memory credentials and connection details for Rclone RC API."""
    user: str
    password: str
    host: str = DEFAULT_RC_HOST
    port: int = DEFAULT_RC_PORT
    auth_header: str = ""
    socket_path: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.auth_header:
            b64_auth = base64.b64encode(f"{self.user}:{self.password}".encode("utf-8")).decode("ascii")
            object.__setattr__(self, "auth_header", f"Basic {b64_auth}")

    @property
    def url(self) -> str:
        """Returns the base HTTP URL for the RC server."""
        if self.socket_path:
            return "http://localhost"
        return f"http://{self.host}:{self.port}"

    @property
    def is_unix_socket(self) -> bool:
        """True if the RC server is bound to a local Unix domain socket."""
        return bool(self.socket_path)


def get_rc_socket_dir() -> str:
    """
    Returns the dedicated, user-private directory for DucksDrive Unix domain sockets.
    Prioritizes $XDG_RUNTIME_DIR/ducksdrive (/run/user/$UID/ducksdrive), with permissions 0700.
    Falls back to /tmp/ducksdrive-$UID only after validating ownership and rejecting symlinks.
    """
    uid = os.getuid() if hasattr(os, "getuid") else None
    candidates: list[str] = []
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir and os.path.isdir(runtime_dir):
        candidates.append(os.path.join(runtime_dir, "ducksdrive"))
    candidates.append(os.path.join("/tmp", f"ducksdrive-{uid if uid is not None else '1000'}"))

    for sock_dir in candidates:
        try:
            if not os.path.exists(sock_dir) and not os.path.islink(sock_dir):
                os.makedirs(sock_dir, mode=0o700, exist_ok=True)
            st = os.lstat(sock_dir)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                logger.warning("Rejecting unsafe socket dir (symlink or non-directory): %s", sock_dir)
                continue
            if uid is not None and st.st_uid != uid:
                logger.warning("Rejecting socket dir owned by another UID (%d != %d): %s", st.st_uid, uid, sock_dir)
                continue
            if stat.S_IMODE(st.st_mode) != 0o700:
                os.chmod(sock_dir, 0o700)
            return sock_dir
        except OSError as exc:
            logger.debug("Socket dir %s unavailable: %s", sock_dir, exc)

    from ducksdrive.core.rclone_settings import CONFIG_DIR

    fallback_dir = os.path.join(CONFIG_DIR, "sockets")
    os.makedirs(fallback_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(fallback_dir, 0o700)
    except OSError:
        pass
    return fallback_dir


def generate_rc_credentials(
    host: str = DEFAULT_RC_HOST,
    port: int = DEFAULT_RC_PORT,
    remote_name: Optional[str] = None,
    use_unix_socket: bool = True,
) -> RCCredentials:
    """
    Generates cryptographically secure, random in-memory credentials for the RC interface,
    bound by default to a dedicated private Unix domain socket per remote.

    Args:
        host: Host binding for the RC server (fallback for TCP mode).
        port: Port number for the RC server (fallback for TCP mode).
        remote_name: Name of the remote cloud storage (used to name the socket).
        use_unix_socket: If True, binds to a dedicated Unix domain socket.

    Returns:
        RCCredentials: In-memory credentials object.
    """
    user = f"rc_user_{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(24)
    socket_path: Optional[str] = None
    if use_unix_socket:
        clean_remote = remote_name.rstrip(":").replace("/", "_") if remote_name else "default"
        sock_dir = get_rc_socket_dir()
        candidate = os.path.join(sock_dir, f"rc-{clean_remote}.sock")
        # Linux AF_UNIX sun_path cap is 108 bytes (including NUL terminator)
        if len(candidate.encode("utf-8")) > 103:
            digest = hashlib.sha256(clean_remote.encode("utf-8")).hexdigest()[:16]
            candidate = os.path.join(sock_dir, f"rc-{digest}.sock")
        socket_path = candidate
    return RCCredentials(
        user=user,
        password=password,
        host=host,
        port=port,
        socket_path=socket_path,
    )




def get_unmount_binary() -> Optional[str]:
    """
    Finds the appropriate FUSE unmount tool available on the system.
    Prioritizes fusermount3, then fusermount, then umount.

    Returns:
        Optional[str]: Path to the unmount executable, or None if none found.
    """
    for binary_name in ("fusermount3", "fusermount", "umount"):
        path = shutil.which(binary_name)
        if path:
            return path
    return None


def unmount_fuse_path(mount_path: str, lazy: bool = False, fallback_lazy: bool = True) -> bool:
    """
    Unmounts a FUSE mount path using the dynamically detected unmount tool.

    Args:
        mount_path: Directory path to unmount.
        lazy: Whether to attempt lazy unmount immediately.
        fallback_lazy: Whether to retry with lazy unmount (-uz or -l) if normal unmount fails.

    Returns:
        bool: True if unmounted successfully or path wasn't mounted, False otherwise.
    """
    mount_path = os.path.abspath(os.path.expanduser(mount_path))
    if not is_path_mounted(mount_path):
        return True

    unmount_bin = get_unmount_binary()
    if not unmount_bin:
        logger.error("No unmount tool (fusermount3, fusermount, umount) found in PATH.")
        return False

    tool_name = os.path.basename(unmount_bin)
    cmd: List[str] = [unmount_bin]

    if "fusermount" in tool_name:
        cmd.extend(["-uz" if lazy else "-u", mount_path])
    else:  # standard umount
        if lazy:
            cmd.extend(["-l", mount_path])
        else:
            cmd.append(mount_path)

    logger.info("Executing unmount: %s", " ".join(cmd))
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, env=get_clean_env(include_keyring=False))
        if res.returncode == 0:
            logger.info("Successfully unmounted %s", mount_path)
            return True
        logger.warning("Unmount failed with return code %d: %s", res.returncode, res.stderr.strip())
    except Exception as exc:
        logger.error("Error executing unmount: %s", exc)

    # Retry with lazy unmount if first attempt failed and fallback_lazy is enabled
    if not lazy and fallback_lazy:
        lazy_flag = "-uz" if "fusermount" in tool_name else "-l"
        logger.info("Retrying with lazy unmount (%s)...", lazy_flag)
        try:
            lazy_res = subprocess.run(
                [unmount_bin, lazy_flag, mount_path],
                capture_output=True,
                text=True,
                timeout=5,
                env=get_clean_env(include_keyring=False),
            )
            return lazy_res.returncode == 0
        except Exception as exc:
            logger.error("Lazy unmount failed: %s", exc)

    return False


def unescape_mount_path(p: str) -> str:
    r"""Unescapes octal and special character sequences in /proc/mounts paths (e.g. \040)."""
    return (
        p.replace(r"\040", " ")
         .replace(r"\011", "\t")
         .replace(r"\012", "\n")
         .replace(r"\134", "\\")
    )


_RCLONE_LOG_RE = re.compile(r"^rclone-(.+)-(\d+)(?:-\d+)?\.log$")


def compute_reconnect_backoff_ms(attempt: int) -> int:
    """Computes capped exponential backoff delay in milliseconds (3s, 6s, 12s, 24s, 30s)."""
    return min(30000, 3000 * (2 ** max(0, int(attempt) - 1)))


def prune_old_logs(keep: int = 5) -> None:
    """Keeps the `keep` most recent per-mount rclone logs for each remote separately in LOG_DIR."""
    if keep < 0:
        keep = 0
    try:
        groups: dict[str, list[str]] = {}
        for path in glob.glob(os.path.join(LOG_DIR, "rclone-*.log")):
            base = os.path.basename(path)
            m = _RCLONE_LOG_RE.match(base)
            key = m.group(1) if m else "__other__"
            groups.setdefault(key, []).append(path)

        for group_files in groups.values():
            group_files.sort(key=lambda p: (os.path.getmtime(p), p), reverse=True)
            for old in group_files[keep:]:
                try:
                    os.remove(old)
                except OSError:
                    pass
    except Exception as exc:
        logger.debug("Failed to prune old rclone logs: %s", exc)


def is_path_mounted(path: str) -> bool:
    """
    Checks if a given path is an active mount point.

    Args:
        path: Path to check.

    Returns:
        bool: True if the path is an active mount point.
    """
    path = os.path.abspath(os.path.expanduser(path))
    real_parent = os.path.realpath(os.path.dirname(path))
    real_target = os.path.normpath(os.path.join(real_parent, os.path.basename(path)))
    targets = {path, real_target}

    # Read /proc/mounts first (in-memory kernel procfs; never blocks on FUSE stat in D-state)
    if os.path.exists("/proc/mounts"):
        try:
            with open("/proc/mounts", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2:
                        mount_point_in_proc = os.path.abspath(unescape_mount_path(parts[1]))
                        if mount_point_in_proc in targets:
                            return True
            return False
        except Exception:
            pass

    return os.path.ismount(path) or (real_target != path and os.path.ismount(real_target))


def _unpause_rc_before_stop(creds: Optional[RCCredentials]) -> None:
    """Restores unlimited bandwidth on a user-paused mount before shutdown so VFS metadata flush never stalls."""
    if creds is None:
        return
    try:
        from ducksdrive.core.rclone_stats import rc_request
        rc_request(creds, "/core/bwlimit", {"rate": "off"}, timeout=1.5)
    except Exception:
        pass


def _teardown_mount(
    process: Optional["subprocess.Popen[str]"],
    mount_point: str,
    creds: Optional[RCCredentials] = None,
    was_paused: bool = False,
) -> bool:
    """
    Blocking part of stopping a mount: unpause RC if user paused transfers, unmount the FUSE path,
    terminate rclone (15s grace period for the VFS cache metadata flush, then SIGKILL) and run a
    final lazy unmount if the path is still reported as mounted.

    Takes up to ~25s in the worst case, so it must never run on the GUI thread
    (except during application shutdown). Touches no Qt objects.

    Returns:
        bool: True if the first (non-lazy) unmount succeeded.
    """
    # 0. If user had paused transfers, restore bandwidth before flushing and unmounting
    if was_paused and creds is not None and process and process.poll() is None:
        _unpause_rc_before_stop(creds)

    # 1. First attempt a clean (non-lazy) unmount via FUSE tool without forcing -uz while rclone is flushing
    unmounted = unmount_fuse_path(mount_point, lazy=False, fallback_lazy=False)

    # 2. Terminate the subprocess with extended timeout (15s) for safe VFS metadata flushing
    if process and process.poll() is None:
        try:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                logger.warning("Process did not terminate within 15s, sending SIGKILL...")
                process.kill()
                process.wait(timeout=3)
        except Exception as exc:
            logger.warning("Error terminating rclone process: %s", exc)

    # 3. Final fallback unmount if still reported as mounted
    if is_path_mounted(mount_point):
        unmounted = unmount_fuse_path(mount_point, lazy=True) or unmounted

    # 4. Clean up Unix domain socket if present
    if creds and creds.socket_path and os.path.exists(creds.socket_path):
        try:
            os.unlink(creds.socket_path)
            logger.info("Cleaned up RC Unix socket %s", creds.socket_path)
        except OSError:
            pass

    return unmounted


class _TeardownWorker(QThread):
    """Runs `_teardown_mount` in a background thread so the GUI never freezes while unmounting."""

    def __init__(
        self,
        process: Optional["subprocess.Popen[str]"],
        mount_point: str,
        parent: Optional[QObject] = None,
        creds: Optional[RCCredentials] = None,
        paused_creds: Optional[RCCredentials] = None,
        was_paused: bool = False,
    ) -> None:
        super().__init__(parent)
        self._process = process
        self._mount_point = mount_point
        self._creds = creds or paused_creds
        self._was_paused = was_paused
        self.unmounted = False

    def run(self) -> None:
        try:
            self.unmounted = _teardown_mount(
                self._process, self._mount_point, self._creds, was_paused=self._was_paused
            )
        except Exception as exc:
            logger.error("Unexpected error while tearing down mount: %s", exc)
            self.unmounted = False


class RcloneDaemon(QObject):
    """
    Manages the lifecycle of the `rclone mount` process, including
    secure in-memory RC credentials, VFS cache settings, and safe shutdown.
    """

    state_changed = Signal(str)  # 'stopped', 'starting', 'mounted', 'unmounting', 'error'
    mount_error = Signal(str)

    def __init__(
        self,
        mount_point: str = DEFAULT_MOUNT_POINT,
        rc_host: str = DEFAULT_RC_HOST,
        rc_port: int = DEFAULT_RC_PORT,
        parent: Optional[Any] = None,
        remote_name: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self.current_remote: Optional[str] = remote_name
        clean_name = remote_name.rstrip(":") if remote_name else ""
        self._configured_remote: Optional[str] = clean_name or None
        self._explicit_mount_point: bool = mount_point != DEFAULT_MOUNT_POINT
        if not self._explicit_mount_point and clean_name:
            rc_cfg = get_remote_config(clean_name)
            custom_mp = rc_cfg.get("custom_mount_point") or rc_cfg.get("mount_path")
            if custom_mp:
                self.mount_point = os.path.abspath(os.path.expanduser(custom_mp))
            else:
                self.mount_point = os.path.abspath(os.path.expanduser(f"~/CloudDrives/{clean_name}"))
        else:
            self.mount_point = os.path.abspath(os.path.expanduser(mount_point))
        self.rc_host = rc_host
        if rc_port == DEFAULT_RC_PORT:
            self.rc_port = allocate_rc_port(self.rc_host, DEFAULT_RC_PORT)
        else:
            self.rc_port = rc_port
            _allocated_ports.add(self.rc_port)
        allocated_port = self.rc_port
        self.destroyed.connect(lambda _obj=None, p=allocated_port: release_rc_port(p))
        self.rc_credentials: Optional[RCCredentials] = None
        self.process: Optional[subprocess.Popen[str]] = None
        self.current_read_only: bool = False
        self.current_extra_args: Optional[List[str]] = None
        self.state = "stopped"
        self.is_user_paused = False
        self._startup_timer: Optional[QTimer] = None
        self._retry_timer: Optional[QTimer] = None
        self._retry_pending = False
        self._startup_start_time = 0.0
        self._log_file: Optional[Any] = None
        self._integration_runner: Optional[Any] = None
        self._user_stopped: bool = False
        self._crash_reconnect_attempts: int = 0
        self._max_crash_reconnect_attempts: int = 5
        self._last_mount_params: Optional[tuple[str, Optional[List[str]], bool]] = None

        # Asynchronous shutdown bookkeeping (see stop_async / stop)
        self._stop_worker: Optional[_TeardownWorker] = None
        self._stop_callbacks: List[Callable[[], None]] = []
        self._last_stop_result = True
        self._pending_start: Optional[tuple[str, Optional[List[str]], bool, float, int]] = None
        self._pre_unmount_attempted = False

        # Active health monitoring timer for background FUSE process
        self.health_timer = QTimer(self)
        self.health_timer.setInterval(2000)
        self.health_timer.timeout.connect(self._check_process_health)
        self.health_timer.start()

        # Use Qt lifecycle signal aboutToQuit instead of atexit to avoid deleted C++ object errors
        app = QCoreApplication.instance()
        if app:
            app.aboutToQuit.connect(self.stop)

    def _set_state(self, new_state: str) -> None:
        self.state = new_state
        self.state_changed.emit(new_state)

    def _cancel_retry_timer(self) -> None:
        """Stops and disposes of any pending startup retry timer."""
        self._retry_pending = False
        if self._retry_timer is not None:
            self._retry_timer.stop()
            self._retry_timer.deleteLater()
            self._retry_timer = None

    def _schedule_retry(self, delay_ms: int, callback: Callable[[], None]) -> None:
        """Schedules a cancellable single-shot retry timer."""
        self._cancel_retry_timer()
        timer = QTimer(self)
        timer.setSingleShot(True)
        self._retry_timer = timer

        def _fire() -> None:
            self._retry_timer = None
            timer.deleteLater()
            callback()

        timer.timeout.connect(_fire)
        timer.start(delay_ms)

    def _check_process_health(self) -> None:
        """Actively monitors if the rclone mount process died unexpectedly in background."""
        if self.state == "mounted" and self.process is not None:
            if self.process.poll() is not None:
                if self.process.returncode == 0 and not is_path_mounted(self.mount_point):
                    logger.info("Mount point unmounted externally (clean exit). Updating state to stopped.")
                    self.stop_async()
                    return
                logger.error("Rclone mount process died unexpectedly in background!")
                from ducksdrive.core.rclone_settings import load_config

                auto_reconnect = bool(load_config().get("auto_reconnect", True))
                if (
                    auto_reconnect
                    and not self._user_stopped
                    and self.current_remote
                    and self._crash_reconnect_attempts < self._max_crash_reconnect_attempts
                ):
                    self._crash_reconnect_attempts += 1
                    delay_ms = compute_reconnect_backoff_ms(self._crash_reconnect_attempts)
                    failed_remote = self.current_remote
                    failed_ro = self.current_read_only
                    failed_args = list(self.current_extra_args) if self.current_extra_args else None
                    logger.warning(
                        "Auto-reconnecting dropped mount '%s' in %.1fs (attempt %d/%d)...",
                        failed_remote,
                        delay_ms / 1000.0,
                        self._crash_reconnect_attempts,
                        self._max_crash_reconnect_attempts,
                    )

                    def _retry_crash() -> None:
                        self.start(
                            failed_remote,
                            extra_args=failed_args,
                            read_only=failed_ro,
                            startup_timeout=30.0,
                            retry_on_timeout=3,
                        )

                    def _on_stopped_crash() -> None:
                        if self._retry_pending:
                            self._schedule_retry(delay_ms, _retry_crash)

                    self.stop_async(on_done=_on_stopped_crash, user_initiated=False)
                    if self.state != "stopped":
                        self._retry_pending = True
                    else:
                        self._schedule_retry(delay_ms, _retry_crash)
                    return

                # stop_async() flips the state to 'unmounting' right away, so this check cannot re-trigger
                # while the (background) teardown runs. The error state is applied once it finishes.
                self._stop_then_fail(tr("Rclone mount process died unexpectedly."))

    def _stop_then_fail(self, message: str) -> None:
        """Stops the mount in the background, then reports `message` as an error keeping the failed remote name."""
        failed_remote = self.current_remote
        failed_ro = self.current_read_only
        failed_args = self.current_extra_args

        def _report() -> None:
            self.current_remote = failed_remote
            self.current_read_only = failed_ro
            self.current_extra_args = failed_args
            self._set_state("error")
            self.mount_error.emit(message)

        self.stop_async(on_done=_report, user_initiated=False)

    def start(
        self,
        remote_name: str,
        extra_args: Optional[List[str]] = None,
        read_only: bool = False,
        startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
        retry_on_timeout: int = 0,
    ) -> bool:
        """
        Starts the `rclone mount` process for the specified remote.

        Args:
            remote_name: Name of the remote (e.g., 'gdrive' or 'gdrive:').
            extra_args: Optional additional CLI flags for rclone.
            read_only: If True, mounts the remote in read-only mode.
            startup_timeout: Maximum seconds to wait for FUSE mount to become active.
            retry_on_timeout: Number of automatic retries if mount times out (e.g. during system boot).
        Returns:
            bool: True if the mount was started (or queued behind a running shutdown), False otherwise.
        """
        self._cancel_retry_timer()
        self._user_stopped = False

        if self.state in ("mounted", "starting", "unmounting") or self.is_running():
            # Never block the GUI waiting for the old mount to go away: shut it down in the
            # background and start the requested remote as soon as that finishes.
            logger.info("Another mount is active. Stopping current mount before starting '%s'", remote_name)
            self._pending_start = (remote_name, extra_args, read_only, startup_timeout, retry_on_timeout)
            self.stop_async(on_done=self._run_pending_start, user_initiated=False)
            return True

        if hasattr(self, "_startup_timer") and self._startup_timer:
            self._startup_timer.stop()
            self._startup_timer.deleteLater()
            self._startup_timer = None

        if self._log_file:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

        try:
            rclone_bin = get_rclone_path()
        except FileNotFoundError:
            err = tr("Rclone executable not found in PATH.")
            logger.error(err)
            self.mount_error.emit(err)
            self._set_state("error")
            return False

        # Set dynamic mount point based on remote: custom mount point or ~/CloudDrives/{clean_remote_name}
        clean_remote_name = remote_name.rstrip(":")
        from ducksdrive.core.rclone_settings import get_remote_config, load_config
        remote_cfg = get_remote_config(clean_remote_name)
        custom_mp = str(remote_cfg.get("custom_mount_point") or remote_cfg.get("mount_path") or "").strip()
        if custom_mp:
            self.mount_point = os.path.abspath(os.path.expanduser(custom_mp))
        elif not self._explicit_mount_point:
            self.mount_point = os.path.abspath(os.path.expanduser(f"~/CloudDrives/{clean_remote_name}"))

        if remote_cfg.get("read_only"):
            read_only = True

        # Ensure directory is unmounted before mounting (off the GUI thread via _TeardownWorker)
        if is_path_mounted(self.mount_point):
            if not self._pre_unmount_attempted:
                logger.info("Mount point is currently busy, attempting async pre-mount unmount...")
                self._pre_unmount_attempted = True
                self._pending_start = (remote_name, extra_args, read_only, startup_timeout, retry_on_timeout)
                if self._run_pending_start not in self._stop_callbacks:
                    self._stop_callbacks.append(self._run_pending_start)
                _, mp, paused_creds = self._begin_stop()
                worker = _TeardownWorker(None, mp, self, paused_creds, was_paused=False)
                self._stop_worker = worker
                worker.finished.connect(self._on_stop_worker_finished)
                worker.start()
                return True
            self._pre_unmount_attempted = False
            err = tr("O ponto de montagem '%s' ainda está ocupado e não pôde ser desmontado.") % self.mount_point
            logger.error(err)
            self.mount_error.emit(err)
            self._set_state("error")
            return False
        self._pre_unmount_attempted = False

        # Prepare target mount folder
        try:
            os.makedirs(self.mount_point, exist_ok=True)
        except OSError as exc:
            err = tr("Falha ao criar o diretório de montagem '%s': %s") % (self.mount_point, exc)
            logger.error(err)
            self.mount_error.emit(err)
            self._set_state("error")
            return False

        # Load dynamic configuration preferences (with per-remote overrides)
        cfg = load_config()
        use_unix_socket = bool(cfg.get("rc_use_unix_socket", True))

        # Generate fresh in-memory RC credentials (dedicated Unix socket or localhost port)
        if not use_unix_socket and self.rc_port not in _allocated_ports:
            self.rc_port = allocate_rc_port(self.rc_host, self.rc_port)
        self.rc_credentials = generate_rc_credentials(
            self.rc_host,
            self.rc_port,
            remote_name=remote_name,
            use_unix_socket=use_unix_socket,
        )
        if self.rc_credentials.socket_path and os.path.exists(self.rc_credentials.socket_path):
            try:
                os.unlink(self.rc_credentials.socket_path)
            except OSError:
                pass

        self._configured_remote = clean_remote_name
        self.current_remote = remote_name
        self.current_read_only = read_only
        self.current_extra_args = list(extra_args) if extra_args else None
        self.is_user_paused = False

        remote_subpath = str(remote_cfg.get("remote_path") or "").strip().strip("/")
        base_remote = remote_name if remote_name.endswith(":") else f"{remote_name}:"
        formatted_remote = f"{base_remote}{remote_subpath}" if remote_subpath else base_remote
        bwlimit = str(remote_cfg.get("bwlimit") or cfg.get("bwlimit", "off"))
        cache_size = str(remote_cfg.get("vfs_cache_max_size") or cfg.get("vfs_cache_max_size", "2G"))
        cache_max_age = str(cfg.get("vfs_cache_max_age") or "24h")
        profile = str(remote_cfg.get("performance_profile") or cfg.get("performance_profile") or "balanced").lower()
        try:
            transfers_int = max(1, int(cfg.get("transfers", 4)))
        except (ValueError, TypeError):
            transfers_int = 4

        if profile == "streaming":
            buffer_size = "32M"
            read_chunk_size = "16M"
            read_chunk_limit = "512M"
            read_ahead = "64M"
            default_streams = 4
        elif profile == "safe_upload":
            buffer_size = "16M"
            read_chunk_size = "8M"
            read_chunk_limit = "256M"
            read_ahead = "16M"
            default_streams = 2
            transfers_int = min(transfers_int, 4)
            if bwlimit.lower() == "off":
                bwlimit = "4M:off"
        else:
            buffer_size = "16M"
            read_chunk_size = "8M"
            read_chunk_limit = "256M"
            read_ahead = "16M"
            default_streams = 4

        try:
            cfg_streams = int(cfg.get("vfs_read_chunk_streams", default_streams))
        except (ValueError, TypeError):
            cfg_streams = default_streams
        chunk_streams = min(cfg_streams, 2) if profile == "safe_upload" else max(0, cfg_streams)

        transfers = str(transfers_int)
        checkers = str(max(8, transfers_int * 2))
        vfs_cache_mode = str(cfg.get("vfs_cache_mode", "full")).lower()

        remote_type = get_remote_type_fast(clean_remote_name)
        polling_backends = {"drive", "onedrive", "dropbox", "box", "pcloud"}
        dir_cache_time = "24h" if remote_type in polling_backends else "15m"

        # Build rclone mount arguments tuned for snappy file-manager (Dolphin/Nautilus) browsing
        # and parallel multi-stream chunk downloads for large files.
        cmd = [
            rclone_bin,
            "mount",
            formatted_remote,
            self.mount_point,
            "--vfs-cache-mode",
            vfs_cache_mode,
            "--buffer-size",
            buffer_size,
            "--vfs-read-chunk-size",
            read_chunk_size,
            "--vfs-read-chunk-size-limit",
            read_chunk_limit,
            "--dir-cache-time",
            dir_cache_time,
            "--attr-timeout",
            "10s",
            "--checkers",
            checkers,
        ]
        if remote_type in polling_backends:
            cmd.extend(["--poll-interval", "15s"])
        if chunk_streams > 0 and supports_vfs_read_chunk_streams(rclone_bin):
            cmd.extend(["--vfs-read-chunk-streams", str(chunk_streams)])
        if vfs_cache_mode != "off":
            cmd.extend([
                "--vfs-cache-max-size",
                cache_size,
                "--vfs-cache-max-age",
                cache_max_age,
                "--vfs-write-back",
                "5s",
                "--vfs-fast-fingerprint",
            ])
        if vfs_cache_mode in ("full", "writes"):
            cmd.extend([
                "--vfs-cache-min-free-space",
                "1G",
                "--write-back-cache",
            ])
        if vfs_cache_mode == "full":
            cmd.extend(["--vfs-read-ahead", read_ahead])

        cmd.extend(build_backend_tuning_flags(clean_remote_name, remote_type=remote_type, transfers=transfers_int))
        try:
            if os.path.isdir(self.mount_point) and os.listdir(self.mount_point):
                logger.warning("Mount directory '%s' is not empty; passing --allow-non-empty.", self.mount_point)
                cmd.append("--allow-non-empty")
        except OSError:
            pass
        if bwlimit.lower() != "off":
            cmd.extend(["--bwlimit", bwlimit])
        rc_addr_val = (
            f"unix://{self.rc_credentials.socket_path}"
            if self.rc_credentials.socket_path
            else f"{self.rc_credentials.host}:{self.rc_credentials.port}"
        )
        cmd.extend([
            "--transfers",
            transfers,
            "--rc",
            "--rc-addr",
            rc_addr_val,
        ])

        if read_only:
            cmd.append("--read-only")

        # Add per-remote custom flags (e.g. --drive-shared-with-me), rejecting flags that override RC auth/addr
        raw_flags = str(remote_cfg.get("custom_flags") or "").strip()
        if raw_flags:
            import shlex
            forbidden_flags = {"--rc", "--rc-addr", "--rc-no-auth", "--rc-user", "--rc-pass"}
            try:
                per_remote_flags = shlex.split(raw_flags)
                i = 0
                while i < len(per_remote_flags):
                    tok = per_remote_flags[i]
                    flag_name = tok.split("=", 1)[0]
                    if flag_name in forbidden_flags:
                        logger.warning("Ignoring reserved custom flag '%s' for remote '%s'.", tok, clean_remote_name)
                        if "=" not in tok and flag_name != "--rc" and flag_name != "--rc-no-auth" and i + 1 < len(per_remote_flags):
                            i += 1
                    else:
                        cmd.append(tok)
                    i += 1
            except Exception as e:
                logger.warning("Failed to parse custom flags '%s': %s", raw_flags, e)

        if extra_args:
            cmd.extend(extra_args)

        self._set_state("starting")
        logger.info("Starting rclone mount: %s", mask_command(cmd))

        # Open dedicated log file to prevent stdout/stderr pipe deadlock
        os.makedirs(LOG_DIR, exist_ok=True)
        prune_old_logs(keep=5)
        log_path = os.path.join(LOG_DIR, f"rclone-{clean_remote_name}-{int(time.time())}-{os.getpid()}.log")
        try:
            self._log_file = open(log_path, "w", encoding="utf-8")  # noqa: SIM115
        except Exception as exc:
            err = tr("Falha ao abrir o arquivo de log do Rclone '%s': %s") % (log_path, exc)
            logger.error(err)
            self.rc_credentials = None
            release_rc_port(self.rc_port)
            self.mount_error.emit(err)
            self._set_state("error")
            return False

        try:
            clean_env = get_clean_env()
            clean_env["RCLONE_RC_USER"] = self.rc_credentials.user
            clean_env["RCLONE_RC_PASS"] = self.rc_credentials.password
            self.process = subprocess.Popen(
                cmd,
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                text=True,
                env=clean_env,
            )
        except Exception as exc:
            err = tr("Falha ao iniciar o processo de montagem do Rclone: %s") % exc
            logger.error(err)
            if self._log_file:
                self._log_file.close()
                self._log_file = None
            self.rc_credentials = None
            release_rc_port(self.rc_port)
            self.mount_error.emit(err)
            self._set_state("error")
            return False

        # Asynchronous non-blocking startup check using QTimer with adaptive backoff (avoids hammering /proc/mounts)
        self._startup_start_time = time.time()
        startup_timer = QTimer(self)
        self._startup_timer = startup_timer
        startup_timer.setInterval(150)

        def _dispose_startup_timer() -> None:
            startup_timer.stop()
            startup_timer.deleteLater()
            if self._startup_timer is startup_timer:
                self._startup_timer = None

        def check_startup() -> None:
            if not self.process or self.state != "starting":
                _dispose_startup_timer()
                return

            elapsed = time.time() - self._startup_start_time
            if elapsed > 3.0 and startup_timer.interval() < 400:
                startup_timer.setInterval(400)
            elif elapsed > 1.0 and startup_timer.interval() < 250:
                startup_timer.setInterval(250)

            if self.process.poll() is not None:
                _dispose_startup_timer()
                log_content = ""
                if self._log_file:
                    try:
                        self._log_file.flush()
                        with open(log_path, "rb") as lf:
                            lf.seek(0, os.SEEK_END)
                            fsize = lf.tell()
                            lf.seek(max(0, fsize - 256 * 1024), os.SEEK_SET)
                            log_content = lf.read().decode("utf-8", errors="replace")
                    except Exception:
                        pass

                # Check if process exited due to temporary network/DNS/keyring unreadiness at boot
                lower_log = log_content.lower()
                is_net_err = any(kw in lower_log for kw in (
                    "no such host",
                    "network is unreachable",
                    "network is down",
                    "no route to host",
                    "connection refused",
                    "dial tcp",
                    "temporary failure in name resolution",
                    "context deadline exceeded",
                    "i/o timeout",
                    "tls handshake timeout",
                    "server misbehaving",
                    "lookup ",
                    "couldn't fetch token",
                    "oauth2: cannot fetch token",
                    "failed to get password",
                    "secret-tool",
                ))
                if retry_on_timeout > 0 and is_net_err:
                    retry_delay_ms = min(12000, 4000 + max(0, (5 - retry_on_timeout)) * 2000)
                    logger.warning(
                        "Rclone mount exited due to boot/network unreadiness. Retrying in %.0fs (%d retries left)...",
                        retry_delay_ms / 1000.0,
                        retry_on_timeout,
                    )

                    def _retry_on_net() -> None:
                        self.start(
                            remote_name,
                            extra_args=extra_args,
                            read_only=read_only,
                            startup_timeout=startup_timeout,
                            retry_on_timeout=retry_on_timeout - 1,
                        )

                    def _on_stopped_net() -> None:
                        if self._retry_pending:
                            self._schedule_retry(retry_delay_ms, _retry_on_net)

                    self.stop_async(on_done=_on_stopped_net, user_initiated=False)
                    if self.state != "stopped":
                        self._retry_pending = True
                    else:
                        self._schedule_retry(retry_delay_ms, _retry_on_net)
                    return

                err = tr("A montagem do Rclone encerrou durante a inicialização:\n%s") % log_content.strip()
                logger.error(err)
                self._stop_then_fail(err)
                return

            if is_path_mounted(self.mount_point):
                _dispose_startup_timer()
                self._crash_reconnect_attempts = 0
                self._last_mount_params = (
                    remote_name,
                    list(extra_args) if extra_args else None,
                    read_only,
                )
                self._set_state("mounted")
                self._warm_mount_cache()
                return

            if time.time() - self._startup_start_time > startup_timeout:
                _dispose_startup_timer()
                if retry_on_timeout > 0:
                    retry_delay_ms = min(10000, 3000 + max(0, (5 - retry_on_timeout)) * 1500)
                    logger.warning(
                        "Rclone mount timed out after %.0fs for path '%s'. Network might be slow/connecting; retrying in %.0fs (%d retries left)...",
                        startup_timeout,
                        self.mount_point,
                        retry_delay_ms / 1000.0,
                        retry_on_timeout,
                    )

                    def _retry_start() -> None:
                        self.start(
                            remote_name,
                            extra_args=extra_args,
                            read_only=read_only,
                            startup_timeout=startup_timeout,
                            retry_on_timeout=retry_on_timeout - 1,
                        )

                    def _on_stopped_timeout() -> None:
                        if self._retry_pending:
                            self._schedule_retry(retry_delay_ms, _retry_start)

                    self.stop_async(on_done=_on_stopped_timeout, user_initiated=False)
                    if self.state != "stopped":
                        self._retry_pending = True
                    else:
                        self._schedule_retry(retry_delay_ms, _retry_start)
                    return

                err = tr("A montagem do Rclone excedeu o tempo limite de %ds para o caminho '%s'.") % (
                    int(startup_timeout),
                    self.mount_point,
                )
                logger.error(err)
                self._stop_then_fail(err)
                return

        startup_timer.timeout.connect(check_startup)
        startup_timer.start()
        return True

    def _warm_mount_cache(self) -> None:
        """
        Pre-warms the root directory VFS listing and statvfs (free space) cache in a detached
        daemon thread right after mounting so Dolphin / file managers open instantaneously.
        """
        creds = self.rc_credentials
        mount_point = self.mount_point
        if not creds or not mount_point:
            return

        def _warmup() -> None:
            try:
                from ducksdrive.core.rclone_stats import rc_vfs_refresh
                rc_vfs_refresh(creds, timeout=5.0, recursive=False, async_mode=True)
            except Exception as exc:
                logger.debug("Mount VFS warmup skipped: %s", exc)
            try:
                if is_path_mounted(mount_point):
                    os.statvfs(mount_point)
            except Exception as exc:
                logger.debug("Mount statvfs warmup skipped: %s", exc)

        threading.Thread(target=_warmup, name="ducksdrive-mount-warmup", daemon=True).start()

    def _run_pending_start(self) -> None:
        """Starts the remote queued by start() once the previous mount has been torn down."""
        pending, self._pending_start = self._pending_start, None
        if pending is not None:
            remote_name, extra_args, read_only, startup_timeout, retry_on_timeout = pending
            self.start(remote_name, extra_args, read_only, startup_timeout, retry_on_timeout)

    def _begin_stop(self) -> tuple[Optional["subprocess.Popen[str]"], str, Optional[RCCredentials]]:
        """GUI-thread half of stopping: flips the state and halts the startup timer."""
        self._cancel_retry_timer()
        self._set_state("unmounting")
        logger.info("Stopping rclone mount on %s", self.mount_point)

        if hasattr(self, "_startup_timer") and self._startup_timer:
            self._startup_timer.stop()
            self._startup_timer.deleteLater()
            self._startup_timer = None

        creds = self.rc_credentials
        return self.process, self.mount_point, creds

    def _finish_stop(self, unmounted: bool) -> bool:
        """GUI-thread half of stopping: releases resources, publishes 'stopped' and runs waiting callbacks."""
        # Close dedicated log file
        if self._log_file:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

        if self.rc_credentials and self.rc_credentials.socket_path:
            if os.path.exists(self.rc_credentials.socket_path):
                try:
                    os.unlink(self.rc_credentials.socket_path)
                except OSError:
                    pass

        self.process = None
        self.rc_credentials = None
        self.current_remote = self._configured_remote
        self.current_read_only = False
        self.current_extra_args = None
        self.is_user_paused = False
        release_rc_port(self.rc_port)
        if self._pending_start is None:
            self._pre_unmount_attempted = False
        self._last_stop_result = unmounted
        self._set_state("stopped")

        callbacks, self._stop_callbacks = self._stop_callbacks, []
        for callback in callbacks:
            try:
                callback()
            except Exception:
                logger.exception("Error in stop callback")
        return unmounted

    @Slot()
    def _on_stop_worker_finished(self) -> None:
        worker = self._stop_worker
        if worker is None:
            return  # already finalized by a blocking stop()
        self._stop_worker = None
        unmounted = worker.unmounted
        worker.deleteLater()
        self._finish_stop(unmounted)

    def stop_async(self, on_done: Optional[Callable[[], None]] = None, user_initiated: bool = True) -> None:
        """
        Stops the mount without blocking the GUI thread.

        The unmount / rclone termination (up to ~20s) runs in a worker thread; the state
        goes 'unmounting' immediately and 'stopped' when it finishes. `on_done` (if given)
        is called on the GUI thread right after the 'stopped' state is published, so several
        callers can safely wait on the same shutdown.
        """
        if user_initiated:
            self._user_stopped = True
            self._crash_reconnect_attempts = 0
            self._last_mount_params = None
        self._cancel_retry_timer()
        if on_done is not self._run_pending_start:
            self._pending_start = None
            self._stop_callbacks = [cb for cb in self._stop_callbacks if cb != self._run_pending_start]

        if self.state == "stopped":
            if on_done is not None:
                on_done()
            return

        if on_done is not None:
            if on_done is not self._run_pending_start or self._run_pending_start not in self._stop_callbacks:
                self._stop_callbacks.append(on_done)

        if self.state == "unmounting":
            return  # a shutdown is already running; on_done fires when it ends

        was_paused = self.is_user_paused
        process, mount_point, paused_creds = self._begin_stop()
        worker = _TeardownWorker(process, mount_point, self, paused_creds, was_paused=was_paused)
        self._stop_worker = worker
        worker.finished.connect(self._on_stop_worker_finished)
        worker.start()

    def stop(self) -> bool:
        """
        Safely stops the rclone mount process and unmounts the FUSE filesystem, BLOCKING until done.

        Only use it where blocking is intended (application shutdown, uninstall).
        Everywhere else prefer `stop_async()`.

        Returns:
            bool: True if stopped and unmounted cleanly.
        """
        self._user_stopped = True
        self._crash_reconnect_attempts = 0
        self._last_mount_params = None
        self._cancel_retry_timer()
        self._pending_start = None
        self._stop_callbacks = [cb for cb in self._stop_callbacks if cb != self._run_pending_start]

        if self.state == "stopped":
            return True

        if self.state == "unmounting":
            # An async shutdown is in flight: wait for it instead of starting another one.
            worker = self._stop_worker
            if worker is not None:
                worker.wait()
                self._on_stop_worker_finished()
            return self._last_stop_result

        was_paused = self.is_user_paused
        process, mount_point, paused_creds = self._begin_stop()
        unmounted = _teardown_mount(process, mount_point, paused_creds, was_paused=was_paused)
        return self._finish_stop(unmounted)

    def is_process_alive(self) -> bool:
        """Checks if the underlying rclone subprocess is currently running (including starting/unmounting)."""
        return self.process is not None and self.process.poll() is None

    def is_running(self) -> bool:
        """Checks if the mount process is actively running and ready (excludes starting/unmounting transitions)."""
        return (
            self.state not in ("starting", "unmounting")
            and self.process is not None
            and self.process.poll() is None
        )

    def refresh_vfs(self, timeout: float = 15.0, recursive: bool = False, async_mode: bool = False) -> bool:
        """Sends POST /vfs/refresh to active daemon via RC API. Blocking call unless async_mode=True."""
        if not self.is_running() or not self.rc_credentials:
            return False
        from ducksdrive.core.rclone_stats import rc_vfs_refresh
        return rc_vfs_refresh(self.rc_credentials, timeout=timeout, recursive=recursive, async_mode=async_mode)
