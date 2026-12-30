"""
ducksdrive/system/filemanager_integration.py - Desktop integration for file manager sidebars in DucksDrive.

Part of DucksDrive: Modern Rclone GUI & Cloud Drive Client for Linux.
Official Website: https://patopatetico2-lab.github.io/ducksdrive/
Source Repository: https://github.com/Patopatetico2-lab/ducksdrive

Provides functions to inject and remove the virtual drive path from:
1. KDE (Dolphin) sidebars via `~/.config/user-places.xbel` (XML) with a one-time .bak backup.
2. GTK (GNOME/XFCE/Nautilus/Thunar) sidebars via `~/.config/gtk-3.0/bookmarks`.

All writes are atomic (temporary file + os.replace).
"""

import hashlib
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Optional

logger = logging.getLogger(__name__)

# KDE's user-places.xbel has NO default namespace: <xbel>, <bookmark>, <title>, <info> and <metadata>
# are plain tags. Only prefixed tags use namespaces. The prefixes below MUST be registered, otherwise
# ElementTree rewrites existing entries (Home, Trash, ...) as ns0:/ns1: and Dolphin stops reading them.
NS_KDEPRIV = "http://www.kde.org/kdepriv"
NS_BOOKMARK = "http://www.freedesktop.org/standards/desktop-bookmarks"
NS_MIME = "http://www.freedesktop.org/standards/shared-mime-info"

ET.register_namespace("kdepriv", NS_KDEPRIV)
ET.register_namespace("bookmark", NS_BOOKMARK)
ET.register_namespace("mime", NS_MIME)

APP_NAME = "DucksDrive"


def _get_gtk_bookmarks_path() -> str:
    xdg_config = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return os.path.join(xdg_config, "gtk-3.0", "bookmarks")


GTK_BOOKMARKS_PATH = _get_gtk_bookmarks_path()


def _get_kde_places_path() -> str:
    xdg_data = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
    primary = os.path.join(xdg_data, "user-places.xbel")
    fallback = os.path.expanduser("~/.config/user-places.xbel")
    if os.path.exists(primary) or not os.path.exists(fallback):
        return primary
    return fallback


KDE_PLACES_PATH = _get_kde_places_path()


def _backup_once(path: str) -> None:
    """Creates `<path>.bak` only if it does not exist yet, so the pristine original is never overwritten."""
    bak = f"{path}.bak"
    if os.path.exists(path) and not os.path.exists(bak):
        try:
            shutil.copy2(path, bak)
        except Exception as e:
            logger.warning("Failed to create backup of %s: %s", path, e)


def _replace_atomically(tmp_path: str, target: str) -> None:
    """Moves tmp_path over target, keeping the original permissions."""
    if os.path.exists(target):
        try:
            shutil.copymode(target, tmp_path)
        except OSError:
            pass
    os.replace(tmp_path, target)


def _register_existing_namespaces(path: str) -> Optional[str]:
    """
    Registers every `xmlns:prefix="uri"` declared in `path` so ElementTree never rewrites
    KDE/Dolphin prefixes into `ns0:`, and returns any `<!DOCTYPE ...>` declaration to preserve.
    """
    doctype: Optional[str] = None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            head = f.read(8192)
        m_doc = re.search(r"<!DOCTYPE\s+[^>]+>", head)
        if m_doc:
            doctype = m_doc.group(0)
        for prefix, uri in re.findall(r'xmlns:([A-Za-z0-9_.-]+)\s*=\s*"([^"]+)"', head):
            ET.register_namespace(prefix, uri)
    except OSError:
        pass
    return doctype


def _atomic_write_text(path: str, content: str) -> None:
    target = os.path.realpath(path)  # follow symlinks (e.g. dotfile managers)
    parent_dir = os.path.dirname(target) or "."
    os.makedirs(parent_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".ducksdrive-", suffix=".tmp", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        _replace_atomically(tmp_path, target)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _atomic_write_tree(tree: "ET.ElementTree[Any]", path: str, doctype: Optional[str] = None) -> None:
    target = os.path.realpath(path)
    parent_dir = os.path.dirname(target) or "."
    os.makedirs(parent_dir, exist_ok=True)
    if hasattr(ET, "indent"):
        ET.indent(tree, space=" ")  # keep the file human-readable like KDE writes it
    root = tree.getroot()
    if root is None:
        return
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    xml_text = xml_bytes.decode("utf-8")
    if doctype and "<!DOCTYPE" not in xml_text:
        lines = xml_text.splitlines(keepends=True)
        if lines and lines[0].startswith("<?xml"):
            lines.insert(1, doctype + "\n")
            xml_text = "".join(lines)
        else:
            xml_text = doctype + "\n" + xml_text
    if not xml_text.endswith("\n"):
        xml_text += "\n"
    _atomic_write_text(target, xml_text)


def add_gtk_bookmark(path: str, label: str = APP_NAME) -> bool:
    """
    Adds a URI entry to GTK 3.0 bookmarks file.
    Format: file:///home/user/Path Label
    """
    bookmarks_path = _get_gtk_bookmarks_path()
    path = os.path.abspath(os.path.expanduser(path))
    uri = f"file://{urllib.parse.quote(path)}"
    entry = f"{uri} {label}"

    os.makedirs(os.path.dirname(bookmarks_path), exist_ok=True)

    lines = []
    if os.path.exists(bookmarks_path):
        with open(bookmarks_path, "r", encoding="utf-8") as f:
            lines = [line.strip() for line in f.readlines() if line.strip()]

    if any(line == uri or line.startswith(uri + " ") for line in lines):
        logger.info("GTK bookmark for %s already exists.", path)
        return True

    lines.append(entry)
    try:
        _atomic_write_text(bookmarks_path, "\n".join(lines) + "\n")
        logger.info("Added GTK bookmark: %s", entry)
        return True
    except Exception as e:
        logger.error("Failed to write GTK bookmarks: %s", e)
        return False


def remove_gtk_bookmark(path: str) -> bool:
    """Removes the exact URI entry (with or without label) from GTK bookmarks."""
    bookmarks_path = _get_gtk_bookmarks_path()
    if not os.path.exists(bookmarks_path):
        return True

    path = os.path.abspath(os.path.expanduser(path))
    uri = f"file://{urllib.parse.quote(path)}"

    try:
        with open(bookmarks_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        new_lines = [line for line in lines if not (line.strip() == uri or line.strip().startswith(uri + " "))]

        if len(lines) == len(new_lines):
            return True

        _atomic_write_text(bookmarks_path, "".join(new_lines))
        logger.info("Removed GTK bookmark for %s", path)
        return True
    except Exception as e:
        logger.error("Failed to remove GTK bookmark: %s", e)
        return False


def add_kde_place(path: str, label: str = APP_NAME) -> bool:
    """
    Adds an entry to KDE's user-places.xbel (one-time .bak backup, atomic write).
    The structure mirrors the entries Dolphin itself writes:
      <bookmark href><title/><info>
        <metadata owner="http://freedesktop.org"><bookmark:icon name=.../></metadata>
        <metadata owner="http://www.kde.org"><ID/><isSystemItem/></metadata>
      </info></bookmark>
    """
    kde_places_path = _get_kde_places_path()
    if not os.path.exists(kde_places_path):
        logger.debug("KDE places file not found at %s", kde_places_path)
        return False

    path = os.path.abspath(os.path.expanduser(path))
    uri = f"file://{urllib.parse.quote(path)}"

    try:
        doctype = _register_existing_namespaces(kde_places_path)
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        tree = ET.parse(kde_places_path, parser=parser)
        root = tree.getroot()

        for bookmark in root.findall("bookmark"):
            if bookmark.get("href") == uri:
                logger.info("KDE place for %s already exists.", path)
                return True

        _backup_once(kde_places_path)

        new_bookmark = ET.SubElement(root, "bookmark", {"href": uri})
        title = ET.SubElement(new_bookmark, "title")
        title.text = label

        info = ET.SubElement(new_bookmark, "info")

        meta_fd = ET.SubElement(info, "metadata", {"owner": "http://freedesktop.org"})
        ET.SubElement(meta_fd, f"{{{NS_BOOKMARK}}}icon", {"name": "folder-remote"})

        meta_kde = ET.SubElement(info, "metadata", {"owner": "http://www.kde.org"})
        ET.SubElement(meta_kde, "ID").text = hashlib.sha1(path.encode("utf-8")).hexdigest()
        ET.SubElement(meta_kde, "isSystemItem").text = "false"

        _atomic_write_tree(tree, kde_places_path, doctype=doctype)
        logger.info("Added KDE place: %s", label)
        return True
    except Exception as e:
        logger.error("Failed to update KDE places: %s", e)
        return False


def remove_kde_place(path: str) -> bool:
    """Removes the bookmark entry for the given path from user-places.xbel."""
    kde_places_path = _get_kde_places_path()
    if not os.path.exists(kde_places_path):
        return True

    path = os.path.abspath(os.path.expanduser(path))
    uri = f"file://{urllib.parse.quote(path)}"

    try:
        doctype = _register_existing_namespaces(kde_places_path)
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        tree = ET.parse(kde_places_path, parser=parser)
        root = tree.getroot()

        to_remove = [b for b in root.findall("bookmark") if b.get("href") == uri]
        if not to_remove:
            return True

        _backup_once(kde_places_path)

        for bookmark in to_remove:
            root.remove(bookmark)

        _atomic_write_tree(tree, kde_places_path, doctype=doctype)
        logger.info("Removed KDE place for %s", path)
        return True
    except Exception as e:
        logger.error("Failed to remove KDE place: %s", e)
        return False


def open_local_folder(path: str) -> bool:
    """
    Opens `path` in the system file manager (Dolphin, Nautilus, Thunar, etc.) without
    blocking the GUI thread on FUSE `stat()` and with a clean environment (safe in AppImage/venv).
    """
    from ducksdrive.core.rclone_config import get_clean_env

    is_flatpak = os.path.exists("/.flatpak-info") or bool(os.environ.get("FLATPAK_ID"))
    if not is_flatpak:
        opener = shutil.which("xdg-open")
        if opener:
            try:
                from PySide6.QtCore import QProcess, QProcessEnvironment

                clean_env = get_clean_env(include_keyring=False)
                qenv = QProcessEnvironment()
                for k, v in clean_env.items():
                    qenv.insert(k, v)
                proc = QProcess()
                proc.setProgram(opener)
                proc.setArguments([path])
                proc.setProcessEnvironment(qenv)
                started, _pid = proc.startDetached()
                if started:
                    return True
            except Exception as exc:
                logger.debug("QProcess.startDetached failed for %s: %s", opener, exc)

    try:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(path)))
    except Exception as exc:
        logger.error("Failed to open folder '%s': %s", path, exc)
        return False


def integrate_mount(path: str, label: str = APP_NAME) -> None:
    """Helper to apply integration for all supported environments."""
    add_gtk_bookmark(path, label)
    add_kde_place(path, label)


def clean_integration(path: str) -> None:
    """Helper to remove integration from all supported environments."""
    remove_gtk_bookmark(path)
    remove_kde_place(path)


def _get_host_xdg_data_dir() -> str:
    if os.path.exists("/.flatpak-info") or os.environ.get("FLATPAK_ID"):
        return os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))


def _get_kde_servicemenu_paths() -> list[str]:
    xdg_data = _get_host_xdg_data_dir()
    return [
        os.path.join(xdg_data, "kio", "servicemenus", "ducksdrive.desktop"),
        os.path.join(xdg_data, "kservices5", "ServiceMenus", "ducksdrive.desktop"),
    ]


def _get_nautilus_scripts_dir() -> str:
    xdg_data = _get_host_xdg_data_dir()
    return os.path.join(xdg_data, "nautilus", "scripts")


def _get_nemo_actions_dir() -> str:
    xdg_data = _get_host_xdg_data_dir()
    return os.path.join(xdg_data, "nemo", "actions")


def _strip_autostart_flag(exec_cmd: str) -> str:
    if exec_cmd.endswith(" --autostart"):
        return exec_cmd[: -len(" --autostart")]
    return exec_cmd


def _strip_autostart_flag_argv(exec_cmd: str) -> list[str]:
    """Splits a `.desktop` Exec line (without trailing `--autostart`) into argv tokens for POSIX shell quoting."""
    raw = _strip_autostart_flag(exec_cmd).strip()
    if not raw:
        return []
    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()
    return [t for t in tokens if t != "--autostart"]


def list_known_mount_points() -> list[tuple[str, str]]:
    """Returns deduplicated `(remote_name, abs_mount_point)` pairs for configured and default mounts."""
    from ducksdrive.core.rclone_settings import load_config

    candidates: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    cfg = load_config()
    remotes_cfg = cfg.get("remotes_config")
    custom_remotes: set[str] = set()
    if isinstance(remotes_cfg, dict):
        for rem, r_cfg in remotes_cfg.items():
            if not isinstance(r_cfg, dict):
                continue
            clean_rem = str(rem).rstrip(":")
            mp_raw = str(r_cfg.get("custom_mount_point") or r_cfg.get("mount_path") or "").strip()
            if clean_rem and mp_raw:
                custom_remotes.add(clean_rem)
                pair = (clean_rem, os.path.abspath(os.path.expanduser(mp_raw)))
                if pair not in seen:
                    seen.add(pair)
                    candidates.append(pair)

    cloud_base = os.path.abspath(os.path.expanduser("~/CloudDrives"))
    if os.path.isdir(cloud_base):
        try:
            with os.scandir(cloud_base) as it:
                for entry in it:
                    if entry.is_dir() and entry.name not in custom_remotes:
                        pair = (entry.name, os.path.abspath(entry.path))
                        if pair not in seen:
                            seen.add(pair)
                            candidates.append(pair)
        except OSError:
            pass
    return candidates


def resolve_mount_for_local_path(local_path: str) -> Optional[tuple[str, str, str]]:
    """
    Maps a local file or folder inside any configured DucksDrive mount point
    to `(remote_name, mount_point, relative_remote_path)`, or None if outside mounts.
    """
    target_abs = os.path.abspath(os.path.expanduser(local_path))
    candidates = list_known_mount_points()

    best_match: Optional[tuple[str, str, str]] = None
    best_len = -1
    for rem_name, mp in candidates:
        try:
            if os.path.commonpath([mp, target_abs]) == mp and len(mp) > best_len:
                rel = os.path.relpath(target_abs, mp)
                rel_posix = "" if rel == "." else rel.replace(os.sep, "/")
                best_match = (rem_name, mp, rel_posix)
                best_len = len(mp)
        except ValueError:
            continue
    return best_match


def copy_text_to_clipboard_cli(text: str) -> bool:
    """Copies text to the system clipboard using wl-copy, xclip, or xsel (with Flatpak host fallback)."""
    from ducksdrive.core.rclone_config import get_clean_env

    tools: list[list[str]] = []
    prefer_wayland = bool(os.environ.get("WAYLAND_DISPLAY") or not os.environ.get("DISPLAY"))
    wl = shutil.which("wl-copy")
    if wl and prefer_wayland:
        tools.append([wl])
    xclip = shutil.which("xclip")
    if xclip:
        tools.append([xclip, "-selection", "clipboard"])
    xsel = shutil.which("xsel")
    if xsel:
        tools.append([xsel, "--clipboard", "--input"])
    if wl and [wl] not in tools:
        tools.append([wl])

    if os.path.exists("/.flatpak-info") or os.environ.get("FLATPAK_ID"):
        fp_spawn = shutil.which("flatpak-spawn")
        if fp_spawn:
            host_wl = [fp_spawn, "--host", "wl-copy"]
            if prefer_wayland:
                tools.append(host_wl)
            tools.append([fp_spawn, "--host", "xclip", "-selection", "clipboard"])
            tools.append([fp_spawn, "--host", "xsel", "--clipboard", "--input"])
            if host_wl not in tools:
                tools.append(host_wl)

    env = get_clean_env(include_keyring=False)
    for cmd in tools:
        try:
            res = subprocess.run(cmd, input=text, text=True, capture_output=True, timeout=3, env=env)
            if res.returncode == 0:
                return True
        except Exception:
            continue
    return False


def collect_environment_diagnostics() -> tuple[list[tuple[str, bool, str]], str]:
    """
    Inspects system CLI dependencies and returns `(items, install_cmd)`.
    Each item is `(label, is_present, detail)`.
    """
    from ducksdrive.core.rclone_config import get_rclone_path
    from ducksdrive.i18n import tr

    missing_keys: list[str] = []
    items: list[tuple[str, bool, str]] = []

    try:
        rclone_bin = get_rclone_path()
    except FileNotFoundError:
        rclone_bin = ""
    has_rclone = bool(rclone_bin and (os.path.isfile(rclone_bin) or shutil.which(rclone_bin) is not None))
    items.append(("rclone", has_rclone, os.path.basename(rclone_bin) if has_rclone else "rclone"))
    if not has_rclone:
        missing_keys.append("rclone")

    fuse_bin = shutil.which("fusermount3") or shutil.which("fusermount")
    has_fuse = fuse_bin is not None
    items.append(("FUSE3 (fusermount3)", has_fuse, os.path.basename(fuse_bin) if fuse_bin else "fuse3"))
    if not has_fuse:
        missing_keys.append("fuse3")

    is_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    if is_wayland:
        clip_bin = shutil.which("wl-copy")
        has_clip = clip_bin is not None
        items.append((tr("Área de transferência"), has_clip, "wl-copy"))
        if not has_clip:
            missing_keys.append("wl-clipboard")
    else:
        clip_bin = shutil.which("xclip") or shutil.which("xsel") or shutil.which("wl-copy")
        has_clip = clip_bin is not None
        items.append((tr("Área de transferência"), has_clip, os.path.basename(clip_bin) if clip_bin else "xclip"))
        if not has_clip:
            missing_keys.append("xclip")

    secret_bin = shutil.which("secret-tool")
    has_secret = secret_bin is not None
    items.append((tr("Chaveiro (secret-tool)"), has_secret, "secret-tool"))
    if not has_secret:
        missing_keys.append("libsecret")

    notify_bin = shutil.which("notify-send") or shutil.which("gdbus")
    has_notify = notify_bin is not None
    items.append((tr("Notificações"), has_notify, os.path.basename(notify_bin) if notify_bin else "notify-send"))
    if not has_notify:
        missing_keys.append("libnotify")

    install_cmd = ""
    if missing_keys and not os.path.exists("/.flatpak-info"):
        if os.path.exists("/etc/arch-release") or shutil.which("pacman"):
            pkg_map = {"libsecret": "libsecret", "libnotify": "libnotify"}
            prefix = "sudo pacman -S"
        elif os.path.exists("/etc/fedora-release") or os.path.exists("/etc/redhat-release") or shutil.which("dnf"):
            pkg_map = {"libsecret": "libsecret", "libnotify": "libnotify"}
            prefix = "sudo dnf install"
        elif shutil.which("zypper"):
            pkg_map = {"libsecret": "libsecret-tools", "libnotify": "libnotify-tools"}
            prefix = "sudo zypper install"
        else:
            pkg_map = {"libsecret": "libsecret-tools", "libnotify": "libnotify-bin"}
            prefix = "sudo apt install"
        pkgs = [pkg_map.get(k, k) for k in missing_keys]
        install_cmd = f"{prefix} {' '.join(pkgs)}"

    return items, install_cmd


def install_filemanager_context_menus() -> bool:
    """
    Installs native right-click context menu entries for KDE Dolphin (KIO service menu)
    and GNOME Nautilus scripts (Copy Shareable Link / Open on Web).
    """
    from ducksdrive.core.rclone_settings import _resolve_autostart_command
    from ducksdrive.i18n import tr

    exec_cmd, _try_exec, icon_path = _resolve_autostart_command()
    base_exec = _strip_autostart_flag(exec_cmd)
    ok = True

    kde_desktop_path = _get_kde_servicemenu_paths()[0]
    copy_label = tr("Copiar Link Compartilhável (DucksDrive)")
    path_label = tr("Copiar Caminho na Nuvem (DucksDrive)")
    web_label = tr("Abrir na Web (DucksDrive)")
    kde_content = (
        "[Desktop Entry]\n"
        "Type=Service\n"
        "MimeType=all/all;\n"
        "X-KDE-Protocols=file\n"
        "Actions=DucksDriveCopyLink;DucksDriveCopyPath;DucksDriveOpenWeb;\n"
        "X-KDE-Submenu=DucksDrive\n"
        "\n"
        "[Desktop Action DucksDriveCopyLink]\n"
        f"Name={copy_label}\n"
        f"Icon={icon_path}\n"
        f"Exec={base_exec} --action copy-link %f\n"
        "\n"
        "[Desktop Action DucksDriveCopyPath]\n"
        f"Name={path_label}\n"
        f"Icon={icon_path}\n"
        f"Exec={base_exec} --action copy-path %f\n"
        "\n"
        "[Desktop Action DucksDriveOpenWeb]\n"
        f"Name={web_label}\n"
        f"Icon={icon_path}\n"
        f"Exec={base_exec} --action open-web %f\n"
    )
    try:
        needs_write = True
        if os.path.exists(kde_desktop_path):
            try:
                with open(kde_desktop_path, "r", encoding="utf-8") as f:
                    needs_write = f.read() != kde_content
            except OSError:
                needs_write = True
        if needs_write:
            _atomic_write_text(kde_desktop_path, kde_content)
        os.chmod(kde_desktop_path, 0o755)
    except Exception as exc:
        logger.debug("Failed to install KDE Dolphin service menu: %s", exc)
        ok = False

    scripts_dir = _get_nautilus_scripts_dir()
    shell_exec = " ".join(shlex.quote(part) for part in _strip_autostart_flag_argv(exec_cmd))
    nautilus_base = os.path.dirname(scripts_dir)
    if os.path.isdir(nautilus_base) or shutil.which("nautilus") is not None:
        nautilus_copy_name = tr("DucksDrive - Copiar Link")
        nautilus_path_name = tr("DucksDrive - Copiar Caminho na Nuvem")
        nautilus_web_name = tr("DucksDrive - Abrir na Web")
        script_defs = [
            (
                os.path.join(scripts_dir, nautilus_copy_name),
                f"#!/bin/sh\nTARGET=$(printf '%s' \"${{NAUTILUS_SCRIPT_SELECTED_FILE_PATHS:-}}\" | head -n 1)\n"
                f"if [ -z \"$TARGET\" ]; then TARGET=\"$PWD\"; fi\n"
                f"exec {shell_exec} --action copy-link \"$TARGET\"\n",
            ),
            (
                os.path.join(scripts_dir, nautilus_path_name),
                f"#!/bin/sh\nTARGET=$(printf '%s' \"${{NAUTILUS_SCRIPT_SELECTED_FILE_PATHS:-}}\" | head -n 1)\n"
                f"if [ -z \"$TARGET\" ]; then TARGET=\"$PWD\"; fi\n"
                f"exec {shell_exec} --action copy-path \"$TARGET\"\n",
            ),
            (
                os.path.join(scripts_dir, nautilus_web_name),
                f"#!/bin/sh\nTARGET=$(printf '%s' \"${{NAUTILUS_SCRIPT_SELECTED_FILE_PATHS:-}}\" | head -n 1)\n"
                f"if [ -z \"$TARGET\" ]; then TARGET=\"$PWD\"; fi\n"
                f"exec {shell_exec} --action open-web \"$TARGET\"\n",
            ),
        ]
        keep_names = {nautilus_copy_name, nautilus_path_name, nautilus_web_name}
        if os.path.isdir(scripts_dir):
            try:
                for name in os.listdir(scripts_dir):
                    if name.startswith("DucksDrive - ") and name not in keep_names:
                        try:
                            os.remove(os.path.join(scripts_dir, name))
                        except OSError:
                            pass
            except OSError:
                pass
        for s_path, s_body in script_defs:
            try:
                needs_write = True
                if os.path.exists(s_path):
                    try:
                        with open(s_path, "r", encoding="utf-8") as f:
                            needs_write = f.read() != s_body
                    except OSError:
                        needs_write = True
                if needs_write:
                    _atomic_write_text(s_path, s_body)
                os.chmod(s_path, 0o755)
            except Exception as exc:
                logger.debug("Failed to install Nautilus script %s: %s", s_path, exc)
                ok = False

    nemo_dir = _get_nemo_actions_dir()
    nemo_base = os.path.dirname(nemo_dir)
    if os.path.isdir(nemo_base) or shutil.which("nemo") is not None:
        nemo_defs = [
            (
                os.path.join(nemo_dir, "ducksdrive-copy-link.nemo_action"),
                (
                    "[Nemo Action]\n"
                    "Active=true\n"
                    f"Name={copy_label}\n"
                    f"Exec={base_exec} --action copy-link \"%F\"\n"
                    f"Icon-Name={icon_path}\n"
                    "Selection=s\n"
                    "Extensions=any;\n"
                    "Quote=double\n"
                ),
            ),
            (
                os.path.join(nemo_dir, "ducksdrive-copy-path.nemo_action"),
                (
                    "[Nemo Action]\n"
                    "Active=true\n"
                    f"Name={path_label}\n"
                    f"Exec={base_exec} --action copy-path \"%F\"\n"
                    f"Icon-Name={icon_path}\n"
                    "Selection=s\n"
                    "Extensions=any;\n"
                    "Quote=double\n"
                ),
            ),
            (
                os.path.join(nemo_dir, "ducksdrive-open-web.nemo_action"),
                (
                    "[Nemo Action]\n"
                    "Active=true\n"
                    f"Name={web_label}\n"
                    f"Exec={base_exec} --action open-web \"%F\"\n"
                    f"Icon-Name={icon_path}\n"
                    "Selection=s\n"
                    "Extensions=any;\n"
                    "Quote=double\n"
                ),
            ),
        ]
        for a_path, a_body in nemo_defs:
            try:
                needs_write = True
                if os.path.exists(a_path):
                    try:
                        with open(a_path, "r", encoding="utf-8") as f:
                            needs_write = f.read() != a_body
                    except OSError:
                        needs_write = True
                if needs_write:
                    _atomic_write_text(a_path, a_body)
            except Exception as exc:
                logger.debug("Failed to install Nemo action %s: %s", a_path, exc)
                ok = False

    return ok


def remove_filemanager_context_menus() -> bool:
    """Removes DucksDrive KDE Dolphin service menus, GNOME Nautilus scripts, and Cinnamon Nemo actions."""
    ok = True
    for p in _get_kde_servicemenu_paths():
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError as exc:
                logger.debug("Failed to remove %s: %s", p, exc)
                ok = False

    scripts_dir = _get_nautilus_scripts_dir()
    if os.path.isdir(scripts_dir):
        try:
            for name in os.listdir(scripts_dir):
                if name.startswith("DucksDrive - "):
                    try:
                        os.remove(os.path.join(scripts_dir, name))
                    except OSError:
                        ok = False
        except OSError:
            ok = False

    nemo_dir = _get_nemo_actions_dir()
    for fname in ("ducksdrive-copy-link.nemo_action", "ducksdrive-copy-path.nemo_action", "ducksdrive-open-web.nemo_action"):
        n_path = os.path.join(nemo_dir, fname)
        if os.path.exists(n_path):
            try:
                os.remove(n_path)
            except OSError:
                ok = False
    return ok


def run_context_action(action: str, target_path: str) -> int:
    """
    Handles `--action copy-link|copy-path|open-web <local_path>` invoked by Dolphin/Nautilus/Nemo context menus.
    """
    from ducksdrive.core.rclone_config import create_public_link, get_clean_env, get_provider_web_url
    from ducksdrive.i18n import tr
    from ducksdrive.system.notifications import notify_info, notify_warning

    resolved = resolve_mount_for_local_path(target_path)
    if resolved is None:
        known = list_known_mount_points()
        if known:
            mounts_txt = "\n".join(f"• {r}: {mp}" for r, mp in known[:4])
            notify_warning(
                "DucksDrive",
                tr("O item selecionado não está dentro de uma pasta montada pelo DucksDrive.\nPastas de nuvem disponíveis:\n%s")
                % mounts_txt,
            )
        else:
            notify_warning(
                "DucksDrive",
                tr("O item selecionado não está dentro de uma pasta montada pelo DucksDrive."),
            )
        return 1

    remote_name, _mp, rel_path = resolved
    if action == "copy-path":
        cloud_spec = f"{remote_name}:{rel_path}"
        if copy_text_to_clipboard_cli(cloud_spec):
            notify_info("DucksDrive", tr("Caminho na nuvem copiado: %s") % cloud_spec)
        else:
            notify_warning(
                "DucksDrive",
                tr(
                    "Link gerado, mas não foi possível copiar automaticamente. "
                    "Instale 'wl-clipboard' (Wayland) ou 'xclip' (X11):\n%s"
                )
                % cloud_spec,
            )
        return 0

    if action == "copy-link":
        ok, payload = create_public_link(remote_name, rel_path)
        if not ok:
            notify_warning(tr("Link Compartilhável"), str(payload))
            return 1
        copied = copy_text_to_clipboard_cli(payload)
        if copied:
            notify_info("DucksDrive", tr("Link de '%s' copiado para a área de transferência!") % (rel_path or remote_name))
        else:
            notify_warning(
                "DucksDrive",
                tr(
                    "Link gerado, mas não foi possível copiar automaticamente. "
                    "Instale 'wl-clipboard' (Wayland) ou 'xclip' (X11):\n%s"
                )
                % payload,
            )
        return 0

    if action == "open-web":
        web_url = get_provider_web_url(remote_name)
        if not web_url:
            notify_warning("DucksDrive", tr("Este provedor não possui painel web cadastrado."))
            return 1
        opener = shutil.which("xdg-open")
        if opener:
            try:
                subprocess.Popen(
                    [opener, web_url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env=get_clean_env(include_keyring=False),
                )
                return 0
            except Exception as exc:
                logger.debug("Failed to launch browser for %s: %s", web_url, exc)
        if open_local_folder(web_url):
            return 0
        return 1

    return 1
