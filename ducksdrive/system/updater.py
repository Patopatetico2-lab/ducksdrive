"""
ducksdrive/system/updater.py - Update checker and version manager for DucksDrive.

Part of DucksDrive: Modern Rclone GUI & Cloud Drive Client for Linux.
Official Website: https://patopatetico2-lab.github.io/ducksdrive/
Source Repository: https://github.com/Patopatetico2-lab/ducksdrive
"""

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Optional, Tuple

from PySide6.QtCore import QObject, QThread, Signal

from ducksdrive import __version__ as APP_VERSION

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
