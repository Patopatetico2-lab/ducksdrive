"""
ducksdrive/system/updater.py - Update checker and version manager for DucksDrive.

Part of DucksDrive: Modern Rclone GUI & Cloud Drive Client for Linux.
Official Website: https://patopatetico2-lab.github.io/ducksdrive/
Source Repository: https://github.com/Patopatetico2-lab/ducksdrive
"""

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Callable, Optional, Tuple

from PySide6.QtCore import QObject, QThread, Signal

from ducksdrive import __version__ as APP_VERSION
from ducksdrive.i18n import tr
from ducksdrive.resources import get_install_root

logger = logging.getLogger(__name__)
GITHUB_REPO = "Patopatetico2-lab/ducksdrive"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_WEB_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
RELEASES_ATOM_URL = f"https://github.com/{GITHUB_REPO}/releases.atom"

CACHE_TTL_SECONDS = 86400  # 24 hours between automatic checks to respect GitHub API rate limits


def parse_version(version_str: str) -> Tuple[int, ...]:
    """
    Parses a version string (e.g. 'v1.0.8', '1.0.9', 'v1.0.10-beta') into a comparable tuple of integers.
    """
    clean = version_str.lstrip("vV").strip()
    match = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?", clean)
    if match:
        return tuple(int(x or 0) for x in match.groups())
    nums = re.findall(r"\d+", clean)
    return tuple(int(x) for x in nums) if nums else (0, 0, 0)


def _get_cache_file() -> str:
    xdg_config = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return os.path.join(xdg_config, "ducksdrive", "update_cache.json")


def _read_cache() -> Optional[dict]:
    cache_path = _get_cache_file()
    if not os.path.exists(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception as e:
        logger.debug("Failed to read update cache: %s", e)
    return None


def _write_cache(latest_version: str, release_url: str, release_notes: str) -> None:
    cache_path = _get_cache_file()
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "timestamp": time.time(),
                    "latest_version": latest_version,
                    "release_url": release_url,
                    "release_notes": release_notes[:8000] if release_notes else "",
                },
                f,
                indent=2,
            )
    except Exception as e:
        logger.debug("Failed to write update cache: %s", e)


def _check_via_web_fallback(timeout: float = 6.0) -> Optional[Tuple[str, str, str]]:
    """
    Zero-quota fallback using GitHub's /releases/latest redirect and /releases.atom feed
    when api.github.com returns HTTP 403/429 (unauthenticated rate limit) or 5xx.
    """
    ua = f"DucksDrive/{APP_VERSION} (Linux; +https://github.com/{GITHUB_REPO})"
    req_web = urllib.request.Request(RELEASES_WEB_URL, headers={"User-Agent": ua})
    with urllib.request.urlopen(req_web, timeout=timeout) as resp:
        final_url = str(resp.geturl() or "")
    m = re.search(r"/releases/tag/([^/?#]+)", final_url)
    if not m:
        return None
    raw_tag = m.group(1)
    tag_name = urllib.parse.unquote(raw_tag).strip()
    if not tag_name:
        return None

    notes = ""
    try:
        req_atom = urllib.request.Request(RELEASES_ATOM_URL, headers={"User-Agent": ua})
        with urllib.request.urlopen(req_atom, timeout=timeout) as resp_atom:
            xml_bytes = resp_atom.read()
        root = ET.fromstring(xml_bytes)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        expected_suffix = f"/releases/tag/{raw_tag}"
        for entry in root.findall("a:entry", ns):
            link_el = entry.find("a:link", ns)
            href = link_el.get("href", "") if link_el is not None else ""
            title = (entry.findtext("a:title", "", ns) or "").strip()
            entry_id = (entry.findtext("a:id", "", ns) or "").strip()
            if href.endswith(expected_suffix) or title == tag_name or entry_id.endswith(f"/{tag_name}"):
                notes = (entry.findtext("a:content", "", ns) or "").strip()
                break
    except Exception as atom_exc:
        logger.debug("Atom release notes fallback failed: %s", atom_exc)

    return tag_name, final_url, notes


def check_for_updates(
    force: bool = False,
    timeout: float = 6.0,
    raise_on_error: bool = False,
) -> Tuple[bool, str, str, str]:
    """
    Checks GitHub Releases for a newer version of DucksDrive.

    Args:
        force: If True, bypasses the 24-hour cache and queries GitHub API directly.
        timeout: Network timeout in seconds.
        raise_on_error: If True, re-raises network/HTTP errors instead of returning False.

    Returns:
        Tuple[bool, str, str, str]: (is_update_available, latest_version, release_url, release_notes)
    """
    if not force:
        cached = _read_cache()
        if cached:
            ts = cached.get("timestamp", 0)
            if time.time() - ts < CACHE_TTL_SECONDS:
                latest_ver = str(cached.get("latest_version") or APP_VERSION)
                url = str(cached.get("release_url") or RELEASES_WEB_URL)
                notes = str(cached.get("release_notes") or "")
                is_newer = parse_version(latest_ver) > parse_version(APP_VERSION)
                return is_newer, latest_ver, url, notes

    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "User-Agent": f"DucksDrive/{APP_VERSION} (Linux; +https://github.com/{GITHUB_REPO})",
            "Accept": "application/vnd.github.v3+json",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8"))
                tag_name = str(payload.get("tag_name") or "").strip()
                html_url = str(payload.get("html_url") or RELEASES_WEB_URL)
                notes = str(payload.get("body") or "")

                if tag_name:
                    _write_cache(tag_name, html_url, notes)
                    is_newer = parse_version(tag_name) > parse_version(APP_VERSION)
                    return is_newer, tag_name, html_url, notes
    except urllib.error.HTTPError as http_err:
        logger.debug("HTTP error checking for updates: %s", http_err)
        if http_err.code in (403, 429, 500, 502, 503, 504):
            try:
                fb = _check_via_web_fallback(timeout=timeout)
            except Exception as fb_exc:
                logger.debug("Web/Atom update fallback failed: %s", fb_exc)
                fb = None
            if fb is not None:
                tag_name, html_url, notes = fb
                _write_cache(tag_name, html_url, notes)
                is_newer = parse_version(tag_name) > parse_version(APP_VERSION)
                return is_newer, tag_name, html_url, notes
        if raise_on_error:
            raise
    except urllib.error.URLError as url_err:
        logger.debug("Network error checking for updates: %s", url_err)
        if raise_on_error:
            raise
    except Exception as exc:
        logger.debug("Unexpected error checking for updates: %s", exc)
        if raise_on_error:
            raise

    return False, APP_VERSION, RELEASES_WEB_URL, ""


class UpdateCheckWorker(QThread):
    """Background worker to check for updates without freezing the GUI."""

    # Emits: (is_update_available: bool, latest_version: str, release_url: str, release_notes: str)
    check_finished = Signal(bool, str, str, str)
    check_failed = Signal(str)
    update_available = Signal(str, str)

    def __init__(self, force: bool = False, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.force = force

    def run(self) -> None:
        try:
            if self.force:
                has_update, latest_ver, url, notes = check_for_updates(force=True, raise_on_error=True)
            else:
                has_update, latest_ver, url, notes = check_for_updates(force=False)
            self.check_finished.emit(has_update, latest_ver, url, notes)
            if has_update:
                self.update_available.emit(latest_ver, url)
        except Exception as exc:
            self.check_failed.emit(str(exc))


_LEGACY_ROOT_PY_FILES = (
    "main.py",
    "gui_tray.py",
    "status_popup.py",
    "settings_dialog.py",
    "rclone_daemon.py",
    "rclone_stats.py",
    "rclone_config.py",
    "rclone_settings.py",
    "filemanager_integration.py",
    "i18n.py",
    "log_viewer.py",
    "remote_settings_dialog.py",
    "notifications.py",
    "updater.py",
    "vfs_inhibitor.py",
    "keyring_manager.py",
)


def detect_installation_mode() -> str:
    """Detects how DucksDrive is currently installed/executed."""
    if os.path.exists("/.flatpak-info") or os.environ.get("FLATPAK_ID"):
        return "flatpak"
    appimage_path = os.environ.get("APPIMAGE")
    if appimage_path and os.path.isfile(appimage_path):
        return "appimage"

    install_root = os.path.realpath(get_install_root())
    if install_root.startswith("/usr/"):
        if os.path.exists("/etc/arch-release") or shutil.which("pacman"):
            return "system_arch"
        if shutil.which("dpkg"):
            return "system_deb"
        return "system_other"

    xdg_data = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
    local_dir = os.path.realpath(os.path.join(xdg_data, "ducksdrive"))
    if install_root == local_dir:
        return "user_local"
    if os.path.isdir(os.path.join(install_root, ".git")):
        return "source_checkout"
    if os.path.isdir(os.path.join(xdg_data, "ducksdrive", "ducksdrive")):
        return "user_local"
    return "unknown"


def can_self_update(mode: Optional[str] = None) -> bool:
    """Returns True when automatic in-app update installation is supported for the active mode."""
    active_mode = mode or detect_installation_mode()
    return active_mode in ("user_local", "appimage", "flatpak", "system_arch", "system_deb")


def _download_file(
    url: str,
    dest_path: str,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    label: str = "",
    timeout: float = 60.0,
) -> None:
    """Streams a URL to dest_path in 64 KiB chunks while reporting progress (5..80%)."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"DucksDrive/{APP_VERSION} (Linux; +https://github.com/{GITHUB_REPO})"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total_hdr = resp.headers.get("Content-Length") if resp.headers is not None else None
        total = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
        downloaded = 0
        last_pct = -1
        with open(dest_path, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                if progress_cb is not None:
                    if total > 0:
                        pct = 5 + int((downloaded / total) * 75)
                        pct = min(80, max(5, pct))
                    else:
                        pct = min(75, 5 + downloaded // 65536)
                    if pct != last_pct:
                        last_pct = pct
                        progress_cb(pct, label)


def _safe_extract_tar(tar_path: str, extract_dir: str) -> None:
    """Extracts a tar archive while blocking symlinks, hardlinks, device files, and path traversal."""
    base_abs = os.path.abspath(extract_dir)
    with tarfile.open(tar_path, "r:*") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk() or member.isdev():
                raise ValueError(f"Unsafe archive entry rejected: {member.name}")
            target_abs = os.path.abspath(os.path.join(base_abs, member.name))
            if os.path.commonpath([base_abs, target_abs]) != base_abs:
                raise ValueError(f"Archive path traversal rejected: {member.name}")
        tf.extractall(path=base_abs)


def _strip_bytecode(root_dir: str) -> None:
    for cur_root, dirs, files in os.walk(root_dir):
        for d_name in list(dirs):
            if d_name == "__pycache__":
                shutil.rmtree(os.path.join(cur_root, d_name), ignore_errors=True)
                dirs.remove(d_name)
        for f_name in files:
            if f_name.endswith(".pyc"):
                try:
                    os.remove(os.path.join(cur_root, f_name))
                except OSError:
                    pass


def _write_user_launcher(install_dir: str, bin_file: str) -> None:
    os.makedirs(os.path.dirname(bin_file), exist_ok=True)
    launcher_body = (
        "#!/bin/bash\n"
        f'if [ -x "{install_dir}/venv/bin/python3" ] && "{install_dir}/venv/bin/python3" -c "import PySide6" >/dev/null 2>&1; then\n'
        f'    exec "{install_dir}/venv/bin/python3" -c "import sys; sys.path.insert(0, \'{install_dir}\'); from ducksdrive.main import main; main()" "$@"\n'
        "fi\n"
        f'exec /usr/bin/python3 -c "import sys; sys.path.insert(0, \'{install_dir}\'); from ducksdrive.main import main; main()" "$@"\n'
    )
    with open(bin_file, "w", encoding="utf-8") as f:
        f.write(launcher_body)
    os.chmod(bin_file, 0o755)


def _compute_sha256(file_path: str) -> str:
    """Computes the lowercase hex SHA-256 digest of a file using streaming 64 KiB reads."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_sha256sums(text: str) -> dict[str, str]:
    """Parses standard `sha256sum` output lines (`<hex>  <filename>`) into a filename->digest map."""
    sums: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, fname = parts[0].lower(), parts[1].lstrip("*").strip()
        if re.fullmatch(r"[0-9a-f]{64}", digest) and fname:
            sums[os.path.basename(fname)] = digest
    return sums


def _fetch_release_sha256sums(tag: str, timeout: float = 15.0) -> Optional[dict[str, str]]:
    """Downloads SHA256SUMS from the GitHub release for `tag`, or returns None if unavailable (404/network)."""
    url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/SHA256SUMS"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"DucksDrive/{APP_VERSION} (Linux; +https://github.com/{GITHUB_REPO})"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(256 * 1024).decode("utf-8", errors="replace")
        parsed = _parse_sha256sums(raw)
        return parsed or None
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            logger.warning("Release %s has no SHA256SUMS asset; skipping checksum verification.", tag)
        else:
            logger.warning("Failed to fetch SHA256SUMS for %s (HTTP %d).", tag, exc.code)
        return None
    except Exception as exc:
        logger.debug("Skipping SHA256SUMS fetch for %s: %s", tag, exc)
        return None


def _verify_file_checksum(tag: str, asset_name: str, file_path: str) -> Tuple[bool, str]:
    """Verifies `file_path` against the release SHA256SUMS manifest when published."""
    sums = _fetch_release_sha256sums(tag)
    if not sums:
        return True, ""
    expected = sums.get(asset_name)
    if not expected:
        return False, tr("Arquivo de atualização ausente no manifesto SHA256SUMS (%s).") % asset_name
    actual = _compute_sha256(file_path)
    if actual != expected:
        logger.error("SHA-256 mismatch for %s: expected %s, got %s", asset_name, expected, actual)
        return False, tr("Falha na verificação de integridade (SHA-256 inválido) para %s.") % asset_name
    logger.info("Verified SHA-256 checksum for %s.", asset_name)
    return True, ""


def _apply_user_local_update(
    tag: str,
    dl_label: str,
    install_label: str,
    progress_cb: Optional[Callable[[int, str], None]],
) -> Tuple[bool, str, list[str]]:
    xdg_data = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
    xdg_bin = os.environ.get("XDG_BIN_HOME", os.path.expanduser("~/.local/bin"))
    install_dir = os.path.join(xdg_data, "ducksdrive")
    bin_file = os.path.join(xdg_bin, "ducksdrive")
    os.makedirs(install_dir, exist_ok=True)

    tmp_dir = tempfile.mkdtemp(prefix="ducksdrive-upd-")
    try:
        asset_name = f"{tag}.tar.gz"
        tar_path = os.path.join(tmp_dir, asset_name)
        extract_dir = os.path.join(tmp_dir, "extract")
        os.makedirs(extract_dir, exist_ok=True)
        url = f"https://github.com/{GITHUB_REPO}/archive/refs/tags/{tag}.tar.gz"
        _download_file(url, tar_path, progress_cb=progress_cb, label=dl_label)

        if progress_cb is not None:
            progress_cb(85, install_label)
        if not os.path.isfile(tar_path) or os.path.getsize(tar_path) < 10_000:
            return False, tr("Arquivo baixado inválido ou corrompido."), []

        _safe_extract_tar(tar_path, extract_dir)
        new_pkg_dir: Optional[str] = None
        for entry in os.listdir(extract_dir):
            cand = os.path.join(extract_dir, entry, "ducksdrive")
            if (
                os.path.isdir(cand)
                and os.path.isfile(os.path.join(cand, "__init__.py"))
                and os.path.isfile(os.path.join(cand, "main.py"))
            ):
                new_pkg_dir = cand
                break
        if new_pkg_dir is None:
            return False, tr("Arquivo baixado inválido ou corrompido."), []

        stage_dir = os.path.join(install_dir, f".ducksdrive-new-{os.getpid()}")
        old_dir = os.path.join(install_dir, f".ducksdrive-old-{os.getpid()}")
        target_dir = os.path.join(install_dir, "ducksdrive")
        shutil.rmtree(stage_dir, ignore_errors=True)
        shutil.rmtree(old_dir, ignore_errors=True)
        shutil.copytree(new_pkg_dir, stage_dir)
        _strip_bytecode(stage_dir)

        moved_old = False
        try:
            if os.path.exists(target_dir):
                os.replace(target_dir, old_dir)
                moved_old = True
            os.replace(stage_dir, target_dir)
        except Exception:
            shutil.rmtree(stage_dir, ignore_errors=True)
            if moved_old and os.path.exists(old_dir) and not os.path.exists(target_dir):
                try:
                    os.replace(old_dir, target_dir)
                except OSError:
                    pass
            raise
        if moved_old and os.path.exists(old_dir):
            shutil.rmtree(old_dir, ignore_errors=True)

        new_icon = os.path.join(target_dir, "assets", "icon.svg")
        if os.path.isfile(new_icon):
            shutil.copy2(new_icon, os.path.join(install_dir, "icon.svg"))
        for legacy_name in _LEGACY_ROOT_PY_FILES:
            legacy_path = os.path.join(install_dir, legacy_name)
            if os.path.isfile(legacy_path):
                try:
                    os.remove(legacy_path)
                except OSError:
                    pass
        _write_user_launcher(install_dir, bin_file)
        if progress_cb is not None:
            progress_cb(100, tr("Atualização instalada com sucesso!"))
        return True, "", [bin_file]
    finally:
        if os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _apply_appimage_update(
    tag: str,
    dl_label: str,
    install_label: str,
    progress_cb: Optional[Callable[[int, str], None]],
) -> Tuple[bool, str, list[str]]:
    appimage_path = os.path.abspath(os.environ.get("APPIMAGE") or "")
    appimage_dir = os.path.dirname(appimage_path)
    if not appimage_path or not os.access(appimage_dir, os.W_OK):
        return False, tr("Sem permissão de escrita para atualizar o AppImage em:\n%s") % appimage_path, []

    tmp_appimage = f"{appimage_path}.new.{os.getpid()}"
    try:
        asset_name = "DucksDrive-x86_64.AppImage"
        url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/{asset_name}"
        _download_file(url, tmp_appimage, progress_cb=progress_cb, label=dl_label)

        if progress_cb is not None:
            progress_cb(85, install_label)
        if not os.path.isfile(tmp_appimage) or os.path.getsize(tmp_appimage) <= 5 * 1024 * 1024:
            return False, tr("Arquivo baixado inválido ou corrompido."), []
        with open(tmp_appimage, "rb") as f:
            if f.read(4) != b"\x7fELF":
                return False, tr("Arquivo baixado inválido ou corrompido."), []

        ok_sum, err_sum = _verify_file_checksum(tag, asset_name, tmp_appimage)
        if not ok_sum:
            return False, err_sum, []

        os.chmod(tmp_appimage, 0o755)
        os.replace(tmp_appimage, appimage_path)
        tmp_appimage = ""
        if progress_cb is not None:
            progress_cb(100, tr("Atualização instalada com sucesso!"))
        return True, "", [appimage_path]
    finally:
        if tmp_appimage and os.path.exists(tmp_appimage):
            try:
                os.remove(tmp_appimage)
            except OSError:
                pass


def _apply_flatpak_update(
    tag: str,
    dl_label: str,
    install_label: str,
    progress_cb: Optional[Callable[[int, str], None]],
) -> Tuple[bool, str, list[str]]:
    fp_spawn = shutil.which("flatpak-spawn")
    if not fp_spawn:
        return False, tr("Utilitário 'flatpak-spawn' não encontrado na sandbox Flatpak."), []
    flatpak_id = os.environ.get("FLATPAK_ID") or "io.github.patopatetico2_lab.ducksdrive"
    tmp_dir = os.path.join(os.path.expanduser("~"), ".cache", f"ducksdrive-upd-{os.getpid()}")
    os.makedirs(tmp_dir, exist_ok=True)
    try:
        asset_name = "ducksdrive.flatpak"
        bundle_path = os.path.join(tmp_dir, asset_name)
        url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/{asset_name}"
        _download_file(url, bundle_path, progress_cb=progress_cb, label=dl_label)

        if progress_cb is not None:
            progress_cb(85, install_label)
        if not os.path.isfile(bundle_path) or os.path.getsize(bundle_path) <= 100_000:
            return False, tr("Arquivo baixado inválido ou corrompido."), []

        ok_sum, err_sum = _verify_file_checksum(tag, asset_name, bundle_path)
        if not ok_sum:
            return False, err_sum, []

        probe = subprocess.run(
            [fp_spawn, "--host", "flatpak", "info", "--user", flatpak_id],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        scope_args = ["--user"] if probe.returncode == 0 else ["--system"]
        res = subprocess.run(
            [fp_spawn, "--host", "flatpak", "install", *scope_args, "-y", "--reinstall", bundle_path],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if res.returncode != 0:
            err_tail = (res.stderr or res.stdout or "").strip()[-400:]
            return False, tr("Falha ao instalar o pacote de atualização (código %d):\n%s") % (res.returncode, err_tail), []
        if progress_cb is not None:
            progress_cb(100, tr("Atualização instalada com sucesso!"))
        return True, "", [fp_spawn, "--host", "flatpak", "run", flatpak_id]
    finally:
        if os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _apply_system_pkg_update(
    active_mode: str,
    tag: str,
    clean_ver: str,
    dl_label: str,
    install_label: str,
    progress_cb: Optional[Callable[[int, str], None]],
) -> Tuple[bool, str, list[str]]:
    pkexec = shutil.which("pkexec")
    if not pkexec:
        return False, tr("Utilitário 'pkexec' não encontrado para atualizar o pacote do sistema."), []
    tmp_dir = tempfile.mkdtemp(prefix="ducksdrive-upd-")
    os.chmod(tmp_dir, 0o755)
    try:
        if active_mode == "system_arch":
            pkg_name = f"ducksdrive-{clean_ver}-1-any.pkg.tar.zst"
            pkg_path = os.path.join(tmp_dir, pkg_name)
            url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/{pkg_name}"
            install_cmd = [pkexec, "pacman", "-U", "--noconfirm", pkg_path]
        else:
            pkg_name = f"ducksdrive_{clean_ver}-1_all.deb"
            pkg_path = os.path.join(tmp_dir, pkg_name)
            url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/{pkg_name}"
            install_cmd = [pkexec, "apt-get", "install", "-y", "--reinstall", pkg_path]

        _download_file(url, pkg_path, progress_cb=progress_cb, label=dl_label)
        if progress_cb is not None:
            progress_cb(85, install_label)
        if not os.path.isfile(pkg_path) or os.path.getsize(pkg_path) <= 10_000:
            return False, tr("Arquivo baixado inválido ou corrompido."), []

        ok_sum, err_sum = _verify_file_checksum(tag, pkg_name, pkg_path)
        if not ok_sum:
            return False, err_sum, []

        os.chmod(pkg_path, 0o644)
        res = subprocess.run(install_cmd, capture_output=True, text=True, timeout=300)
        if res.returncode != 0 and active_mode == "system_deb":
            res = subprocess.run([pkexec, "dpkg", "-i", pkg_path], capture_output=True, text=True, timeout=300)
        if res.returncode != 0:
            err_tail = (res.stderr or res.stdout or "").strip()[-400:]
            return False, tr("Falha ao instalar o pacote de atualização (código %d):\n%s") % (res.returncode, err_tail), []
        if progress_cb is not None:
            progress_cb(100, tr("Atualização instalada com sucesso!"))
        return True, "", ["/usr/bin/ducksdrive"]
    finally:
        if os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


def perform_self_update(
    latest_ver: str,
    mode: Optional[str] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Tuple[bool, str, list[str]]:
    """
    Downloads and applies an update, replacing old app files while preserving rclone.conf,
    keyring entries, and ~/.config/ducksdrive/config.json.

    Returns:
        (success, error_message, relaunch_command_argv)
    """
    raw_ver = (latest_ver or "").strip()
    clean_ver = raw_ver.lstrip("vV")
    if not re.match(r"^\d+\.\d+\.\d+(?:-[A-Za-z0-9._-]+)?$", clean_ver):
        return False, tr("Versão de atualização inválida: %s") % raw_ver, []
    tag = f"v{clean_ver}"

    active_mode = mode or detect_installation_mode()
    if not can_self_update(active_mode):
        return False, tr("A instalação automática não está disponível para este modo de execução (%s).") % active_mode, []

    dl_label = tr("Baixando atualização %s...") % tag
    install_label = tr("Instalando nova versão e removendo arquivos antigos...")

    try:
        if active_mode == "user_local":
            return _apply_user_local_update(tag, dl_label, install_label, progress_cb)
        if active_mode == "appimage":
            return _apply_appimage_update(tag, dl_label, install_label, progress_cb)
        if active_mode == "flatpak":
            return _apply_flatpak_update(tag, dl_label, install_label, progress_cb)
        if active_mode in ("system_arch", "system_deb"):
            return _apply_system_pkg_update(active_mode, tag, clean_ver, dl_label, install_label, progress_cb)
        return False, tr("A instalação automática não está disponível para este modo de execução (%s).") % active_mode, []
    except Exception as exc:
        logger.warning("Self-update failed for %s (%s): %s", tag, active_mode, exc)
        return False, tr("Não foi possível baixar ou aplicar a atualização:\n%s") % str(exc), []


class SelfUpdateWorker(QThread):
    """Runs perform_self_update off the GUI thread and emits progress + completion."""

    progress_changed = Signal(int, str)
    update_finished = Signal(bool, str, object)

    def __init__(
        self,
        latest_ver: str,
        mode: Optional[str] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.latest_ver = latest_ver
        self.mode = mode

    def run(self) -> None:
        ok, err_msg, relaunch_cmd = perform_self_update(
            self.latest_ver,
            mode=self.mode,
            progress_cb=lambda pct, msg: self.progress_changed.emit(pct, msg),
        )
        self.update_finished.emit(ok, err_msg, relaunch_cmd)


def spawn_detached_relauncher(relaunch_cmd: list[str]) -> bool:
    """Spawns a detached shell that waits for the current PID to exit, then execs relaunch_cmd."""
    if not relaunch_cmd:
        return False
    from ducksdrive.core.rclone_config import get_clean_env

    env = get_clean_env(include_keyring=False)
    for var in ("_MEIPASS2", "APPDIR", "ARGV0", "OWD"):
        env.pop(var, None)
    script = (
        'old_pid="$1"; shift; i=0; '
        'while [ "$i" -lt 150 ] && kill -0 "$old_pid" 2>/dev/null; do sleep 0.2; i=$((i+1)); done; '
        'exec "$@"'
    )
    try:
        subprocess.Popen(
            ["/bin/sh", "-c", script, "ducksdrive-relauncher", str(os.getpid()), *relaunch_cmd],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return True
    except Exception as exc:
        logger.warning("Failed to spawn relauncher for %s: %s", relaunch_cmd, exc)
        return False
