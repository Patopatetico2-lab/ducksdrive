"""
tests/test_system.py - Updater, notifications, file manager integration, inhibitor, keyring, and i18n tests.
"""

import json
import os
import tempfile
import time
from unittest.mock import MagicMock, patch


# ============================================================================
# 1. Updater Tests
# ============================================================================
class TestUpdater:
    def test_parse_version_standard(self):
        from ducksdrive.system.updater import parse_version

        assert parse_version("1.0.8") == (1, 0, 8)
        assert parse_version("v1.0.9") == (1, 0, 9)
        assert parse_version("v2.15.30") == (2, 15, 30)

    def test_parse_version_pre_release(self):
        from ducksdrive.system.updater import parse_version

        assert parse_version("v1.0.9-beta.1") == (1, 0, 9)
        assert parse_version("1.10.0-rc2") == (1, 10, 0)

    def test_parse_version_invalid(self):
        from ducksdrive.system.updater import parse_version

        assert parse_version("invalid") == (0, 0, 0)
        assert parse_version("") == (0, 0, 0)

    def test_version_comparisons(self):
        from ducksdrive.system.updater import parse_version

        assert parse_version("1.0.9") > parse_version("1.0.8")
        assert parse_version("1.0.10") > parse_version("1.0.9")
        assert parse_version("2.0.0") > parse_version("1.99.99")
        assert parse_version("1.0.9") == parse_version("v1.0.9")

    def test_update_cache_persistence(self, monkeypatch):
        from ducksdrive.system import updater

        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_file = os.path.join(tmp_dir, "update_cache.json")
            monkeypatch.setattr(updater, "_get_cache_file", lambda: cache_file)

            # Initially empty
            assert updater._read_cache() is None

            # Write and verify load
            updater._write_cache("1.0.9", "https://example.com/v1.0.9", "Release notes")
            loaded = updater._read_cache()
            assert loaded is not None
            assert loaded["latest_version"] == "1.0.9"

            # Cache expiration test
            expired_cache = {
                "timestamp": time.time() - 90000,  # > 24 hours ago
                "latest_version": "1.0.9",
                "release_url": "https://example.com",
                "release_notes": "expired",
            }
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(expired_cache, f)

            # verify check_for_updates respects expiration when not force
            # When expired, check_for_updates attempts network request (which fails in test without network)
            with patch("urllib.request.urlopen", side_effect=Exception("Network off")):
                avail, ver, _, _ = updater.check_for_updates(force=False)
                assert avail is False

    def test_update_worker_signals(self, qapp):
        from ducksdrive.system.updater import UpdateCheckWorker

        worker = UpdateCheckWorker(force=True)
        signals_received = []
        worker.update_available.connect(lambda ver, url: signals_received.append((ver, url)))

        with patch(
            "ducksdrive.system.updater.check_for_updates",
            return_value=(True, "1.1.0", "https://example.com/rel", "notes"),
        ):
            worker.run()

        assert len(signals_received) == 1
        assert signals_received[0] == ("1.1.0", "https://example.com/rel")

    def test_updater_force_check_emits_failed_when_offline(self, qapp):
        from ducksdrive.system.updater import UpdateCheckWorker

        worker = UpdateCheckWorker(force=True)
        failed_msgs = []
        finished_calls = []
        worker.check_failed.connect(lambda msg: failed_msgs.append(msg))
        worker.check_finished.connect(lambda *args: finished_calls.append(args))

        with patch("urllib.request.urlopen", side_effect=OSError("Network unreachable")):
            worker.run()

        assert len(failed_msgs) == 1
        assert len(finished_calls) == 0

    def test_updater_falls_back_to_web_redirect_on_github_api_403(self, tmp_path, monkeypatch):
        import urllib.error
        from ducksdrive.system import updater

        cache_file = tmp_path / "update_cache.json"
        monkeypatch.setattr(updater, "_get_cache_file", lambda: str(cache_file))

        atom_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<feed xmlns="http://www.w3.org/2005/Atom">'
            b'<entry>'
            b'<id>tag:github.com,2008:Repository/1/v9.9.9</id>'
            b'<link rel="alternate" type="text/html" href="https://github.com/Patopatetico2-lab/ducksdrive/releases/tag/v9.9.9"/>'
            b'<title>v9.9.9</title>'
            b'<content type="html">&lt;h2&gt;Novidades&lt;/h2&gt;</content>'
            b'</entry>'
            b'</feed>'
        )

        redirect_resp = MagicMock()
        redirect_resp.__enter__.return_value = redirect_resp
        redirect_resp.geturl.return_value = "https://github.com/Patopatetico2-lab/ducksdrive/releases/tag/v9.9.9"

        atom_resp = MagicMock()
        atom_resp.__enter__.return_value = atom_resp
        atom_resp.read.return_value = atom_xml

        def _fake_urlopen(req, timeout=6.0):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "api.github.com" in url:
                raise urllib.error.HTTPError(url, 403, "rate limit exceeded", hdrs=None, fp=None)  # type: ignore[arg-type]
            if url.endswith("/releases/latest"):
                return redirect_resp
            if url.endswith("/releases.atom"):
                return atom_resp
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            res = updater.check_for_updates(force=True, raise_on_error=True)

        assert res == (
            True,
            "v9.9.9",
            "https://github.com/Patopatetico2-lab/ducksdrive/releases/tag/v9.9.9",
            "<h2>Novidades</h2>",
        )

    def test_self_update_user_local_replaces_package_and_preserves_configs(self, tmp_path, monkeypatch):
        import io
        import tarfile
        from ducksdrive.system import updater

        xdg_data = tmp_path / "share"
        xdg_bin = tmp_path / "bin"
        install_dir = xdg_data / "ducksdrive"
        old_pkg = install_dir / "ducksdrive"
        old_pkg.mkdir(parents=True)
        (old_pkg / "__init__.py").write_text('__version__ = "1.1.4"\n', encoding="utf-8")
        (old_pkg / "old_marker.py").write_text("# obsolete\n", encoding="utf-8")
        (install_dir / "ducksdrive.log").write_text("keep log\n", encoding="utf-8")

        rclone_conf = tmp_path / "config" / "rclone" / "rclone.conf"
        rclone_conf.parent.mkdir(parents=True)
        rclone_conf.write_text("[gdrive]\ntype = drive\n", encoding="utf-8")
        app_cfg = tmp_path / "config" / "ducksdrive" / "config.json"
        app_cfg.parent.mkdir(parents=True)
        app_cfg.write_text('{"language": "en_US"}\n', encoding="utf-8")

        monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
        monkeypatch.setenv("XDG_BIN_HOME", str(xdg_bin))

        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
            for arc_name, data in (
                ("ducksdrive-1.1.5/ducksdrive/__init__.py", b'__version__ = "1.1.5"\n'),
                ("ducksdrive-1.1.5/ducksdrive/main.py", b"def main(): pass\n"),
                ("ducksdrive-1.1.5/pad.bin", os.urandom(12000)),
            ):
                info = tarfile.TarInfo(name=arc_name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        tar_bytes = tar_buf.getvalue()
        assert len(tar_bytes) >= 10_000

        def _fake_download(_url, dest_path, progress_cb=None, label="", timeout=60.0):
            with open(dest_path, "wb") as f:
                f.write(tar_bytes)

        with patch("ducksdrive.system.updater._download_file", side_effect=_fake_download):
            ok, err, relaunch = updater.perform_self_update("v1.1.5", mode="user_local")

        assert ok is True, err
        assert relaunch == [str(xdg_bin / "ducksdrive")]
        assert not (old_pkg / "old_marker.py").exists()
        assert '1.1.5' in (old_pkg / "__init__.py").read_text(encoding="utf-8")
        assert (install_dir / "ducksdrive.log").read_text(encoding="utf-8") == "keep log\n"
        assert rclone_conf.read_text(encoding="utf-8") == "[gdrive]\ntype = drive\n"
        assert app_cfg.read_text(encoding="utf-8") == '{"language": "en_US"}\n'

    def test_self_update_appimage_atomic_replace_and_invalid_version_guard(self, tmp_path, monkeypatch):
        import stat
        from ducksdrive.system import updater

        ok_bad, _err_bad, _ = updater.perform_self_update("../../etc/passwd", mode="appimage")
        assert ok_bad is False

        appimage_file = tmp_path / "DucksDrive-x86_64.AppImage"
        appimage_file.write_bytes(b"OLD_APPIMAGE")
        monkeypatch.setenv("APPIMAGE", str(appimage_file))

        new_payload = b"\x7fELF" + b"\x00" * (5 * 1024 * 1024 + 1024)

        def _fake_download(_url, dest_path, progress_cb=None, label="", timeout=60.0):
            with open(dest_path, "wb") as f:
                f.write(new_payload)

        with patch("ducksdrive.system.updater._download_file", side_effect=_fake_download):
            ok, err, relaunch = updater.perform_self_update("v1.1.5", mode="appimage")

        assert ok is True, err
        assert relaunch == [str(appimage_file)]
        assert appimage_file.read_bytes().startswith(b"\x7fELF")
        assert appimage_file.stat().st_size == len(new_payload)
        assert bool(appimage_file.stat().st_mode & stat.S_IXUSR)


# ============================================================================
# 2. Notifications Tests
# ============================================================================
class TestNotifications:
    def test_find_notification_icon(self):
        from ducksdrive.system.notifications import _find_notification_icon

        icon = _find_notification_icon()
        assert isinstance(icon, str)
        assert len(icon) > 0

    def test_send_desktop_notification_fallback_tray(self):
        from ducksdrive.system.notifications import send_desktop_notification

        mock_tray = MagicMock()
        mock_tray.tray_available = True

        # When D-Bus and notify-send are mocked to fail, fallback to tray.showMessage
        with patch("shutil.which", return_value=None):
            with patch("PySide6.QtDBus.QDBusConnection.sessionBus") as mock_bus:
                mock_bus.return_value.isConnected.return_value = False
                res = send_desktop_notification(
                    "Test Title",
                    "Test Body",
                    fallback_tray=mock_tray,
                )
                assert res is True
                mock_tray.showMessage.assert_called_once()

    def test_notify_helpers(self):
        from ducksdrive.system import notifications

        with patch("ducksdrive.system.notifications.send_desktop_notification", return_value=True) as mock_send:
            assert notifications.notify_sync_complete("gdrive", file_count=5) is True
            assert notifications.notify_connection_lost("onedrive") is True
            assert notifications.notify_mount_success("nextcloud", "/home/test/CloudDrives/nextcloud") is True
            assert mock_send.call_count == 3


# ============================================================================
# 3. File Manager Integration Tests (XBEL & GTK Bookmarks)
# ============================================================================
class TestFileManagerIntegration:
    def test_gtk_bookmarks_add_and_remove(self, tmp_path, monkeypatch):
        from ducksdrive.system.filemanager_integration import add_gtk_bookmark, remove_gtk_bookmark

        bookmarks_file = tmp_path / "gtk-3.0" / "bookmarks"
        bookmarks_file.parent.mkdir(parents=True)
        initial_content = "file:///home/user/Documents Docs\nfile:///home/user/Music\n"
        bookmarks_file.write_text(initial_content, encoding="utf-8")

        monkeypatch.setattr(
            "ducksdrive.system.filemanager_integration._get_gtk_bookmarks_path",
            lambda: str(bookmarks_file),
        )

        mount_path = "/home/user/CloudDrives/gdrive"
        # 1. Add bookmark
        assert add_gtk_bookmark(mount_path, "DucksDrive - gdrive") is True

        content_after_add = bookmarks_file.read_text(encoding="utf-8")
        assert "file:///home/user/Documents Docs" in content_after_add
        assert "file:///home/user/Music" in content_after_add
        assert f"file://{mount_path} DucksDrive - gdrive" in content_after_add

        # 2. Add duplicate - should not duplicate entry
        assert add_gtk_bookmark(mount_path, "DucksDrive - gdrive") is True
        lines = [line for line in bookmarks_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len([line for line in lines if "DucksDrive - gdrive" in line]) == 1

        # 3. Remove bookmark
        assert remove_gtk_bookmark(mount_path) is True
        content_after_remove = bookmarks_file.read_text(encoding="utf-8")
        assert f"file://{mount_path}" not in content_after_remove
        assert "file:///home/user/Documents Docs" in content_after_remove
        assert "file:///home/user/Music" in content_after_remove

    def test_kde_places_add_and_remove(self, tmp_path, monkeypatch):
        import xml.etree.ElementTree as ET
        from ducksdrive.system.filemanager_integration import add_kde_place, remove_kde_place

        places_file = tmp_path / "user-places.xbel"
        initial_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<xbel xmlns:bookmark="http://www.freedesktop.org/standards/desktop-bookmarks"'
            ' xmlns:kdepriv="http://www.kde.org/kdepriv">\n'
            ' <bookmark href="file:///home/user">\n'
            "  <title>Home</title>\n"
            " </bookmark>\n"
            "</xbel>\n"
        )
        places_file.write_text(initial_xml, encoding="utf-8")

        monkeypatch.setattr(
            "ducksdrive.system.filemanager_integration._get_kde_places_path",
            lambda: str(places_file),
        )

        mount_path = "/home/user/CloudDrives/onedrive"
        # 1. Add KDE place
        assert add_kde_place(mount_path, "DucksDrive - onedrive") is True

        # Check backup file exists
        bak_file = tmp_path / "user-places.xbel.bak"
        assert bak_file.exists()
        assert "Home" in bak_file.read_text(encoding="utf-8")

        # Parse modified XML and check integrity
        tree = ET.parse(str(places_file))
        root = tree.getroot()
        bookmarks = root.findall("bookmark")
        assert len(bookmarks) == 2
        titles = [b.findtext("title") for b in bookmarks]
        assert "Home" in titles
        assert "DucksDrive - onedrive" in titles

        # 2. Remove KDE place
        assert remove_kde_place(mount_path) is True
        tree_after = ET.parse(str(places_file))
        root_after = tree_after.getroot()
        bookmarks_after = root_after.findall("bookmark")
        assert len(bookmarks_after) == 1
        assert bookmarks_after[0].findtext("title") == "Home"

    def test_kde_places_preserves_doctype_and_custom_namespaces(self, tmp_path, monkeypatch):
        from ducksdrive.system.filemanager_integration import add_kde_place, remove_kde_place

        places_file = tmp_path / "user-places.xbel"
        initial_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE xbel>\n'
            '<xbel xmlns:bookmark="http://www.freedesktop.org/standards/desktop-bookmarks"'
            ' xmlns:kdepriv="http://www.kde.org/kdepriv"'
            ' xmlns:custom="http://example.org/custom">\n'
            ' <bookmark href="file:///home/user">\n'
            '  <title>Home</title>\n'
            '  <info><metadata owner="http://example.org"><custom:flag>1</custom:flag></metadata></info>\n'
            ' </bookmark>\n'
            '</xbel>\n'
        )
        places_file.write_text(initial_xml, encoding="utf-8")
        monkeypatch.setattr(
            "ducksdrive.system.filemanager_integration._get_kde_places_path",
            lambda: str(places_file),
        )

        assert add_kde_place("/home/user/CloudDrives/gdrive", "DucksDrive - gdrive") is True
        content = places_file.read_text(encoding="utf-8")
        assert "<!DOCTYPE xbel>" in content
        assert "ns0:" not in content
        assert "custom:flag" in content

        assert remove_kde_place("/home/user/CloudDrives/gdrive") is True
        content_after = places_file.read_text(encoding="utf-8")
        assert "<!DOCTYPE xbel>" in content_after
        assert "DucksDrive - gdrive" not in content_after


# ============================================================================
# 4. VFS Inhibitor Tests (Shutdown / Sleep Delay Protection)
# ============================================================================
class TestVFSInhibitor:
    def test_inhibitor_acquire_and_release(self, monkeypatch):
        from ducksdrive.system.vfs_inhibitor import VFSInhibitorManager

        inhibitor = VFSInhibitorManager()
        # Mock systemd-inhibit binary
        monkeypatch.setattr(inhibitor, "_inhibitor_bin", None)

        signal_records = []
        inhibitor.lock_state_changed.connect(lambda locked, count: signal_records.append((locked, count)))

        # 1. Acquire lock on pending queue
        assert inhibitor.acquire_lock(pending_count=4) is True
        assert inhibitor.is_locked is True
        assert inhibitor.pending_count == 4
        assert (True, 4) in signal_records

        # 2. Update queue status while active
        inhibitor.update_queue_status(total_pending=2)
        assert inhibitor.is_locked is True
        assert inhibitor.pending_count == 2

        # 3. Release lock when queue drops to 0
        with patch("ducksdrive.system.vfs_inhibitor.notify_info") as mock_notify:
            inhibitor.update_queue_status(total_pending=0)
            assert inhibitor.is_locked is False
            assert inhibitor.pending_count == 0
            assert (False, 0) in signal_records
            mock_notify.assert_called_once()

        # 4. Clean shutdown
        inhibitor.shutdown()
        assert inhibitor.is_locked is False

    def test_inhibitor_does_not_spam_when_binary_fails(self, monkeypatch):
        from ducksdrive.system.vfs_inhibitor import VFSInhibitorManager

        inhibitor = VFSInhibitorManager()
        monkeypatch.setattr(inhibitor, "_inhibitor_bin", "/usr/bin/systemd-inhibit")

        fake_proc = MagicMock()
        fake_proc.pid = 99999
        fake_proc.poll.return_value = 1
        fake_proc.returncode = 1

        with patch("ducksdrive.system.vfs_inhibitor.subprocess.Popen", return_value=fake_proc) as mock_popen:
            with patch("ducksdrive.system.vfs_inhibitor.notify_warning") as mock_warn:
                assert inhibitor.acquire_lock(pending_count=2) is True
                # Next poll sees process exited with rc=1 -> disables retries instead of respawning
                assert inhibitor.acquire_lock(pending_count=2) is False
                assert mock_popen.call_count == 1
                assert mock_warn.call_count == 1


# ============================================================================
# 5. Keyring Integration Tests (Secret Service API / secret-tool)
# ============================================================================
class TestKeyringIntegration:
    def test_password_command_string(self):
        from ducksdrive.system.keyring_manager import get_password_command

        cmd = get_password_command(service="ducksdrive", user="rclone")
        assert cmd == "secret-tool lookup service ducksdrive user rclone"

    def test_mask_command_protects_password_command(self):
        from ducksdrive.core.rclone_config import mask_command

        cmd = ["rclone", "mount", "gdrive:", "/home/user/CloudDrives/gdrive", "--password-command", "secret-tool lookup service ducksdrive user rclone"]
        masked = mask_command(cmd)
        assert "secret-tool" not in masked
        assert "--password-command ******" in masked

    def test_keyring_store_lookup_clear_mocked(self, monkeypatch):
        from ducksdrive.system import keyring_manager

        monkeypatch.setattr(keyring_manager, "is_keyring_available", lambda: True)
        monkeypatch.setattr(keyring_manager.shutil, "which", lambda cmd: "/usr/bin/secret-tool")

        with patch("subprocess.run") as mock_run:
            mock_proc = MagicMock()
            mock_proc.returncode = 0
            mock_proc.stdout = "my_master_password\n"
            mock_run.return_value = mock_proc

            # Store
            assert keyring_manager.store_rclone_password("my_master_password") is True
            # Lookup
            assert keyring_manager.get_rclone_password() == "my_master_password"
            # Clear
            assert keyring_manager.clear_rclone_password() is True


# ============================================================================
# 6. Internationalization Tests
# ============================================================================
class TestI18n:
    def test_en_us_translations_complete(self):
        from ducksdrive.i18n import set_language, tr

        try:
            set_language("en_US")
            assert tr("Banda:") == "Bandwidth:"
            assert tr("Atualizar Pastas") == "Refresh Folders"
            assert tr("Testar Conexão") == "Test Connection"
            assert tr("Não mostrar esta mensagem novamente") == "Do not show this message again"
            assert tr("100 MB/s (Ultra Rápido)") == "100 MB/s (Ultra Fast)"
            assert tr("Fechar") == "Close"
            assert tr("Tamanho Máximo do Cache:") == "Max Cache Size:"
            assert tr("Geral") == "General"
            assert tr("Desempenho e Cache") == "Performance & Cache"
            assert tr("Salvar Configurações") == "Save Settings"
            assert tr("Configurações da Nuvem Atual...") == "Current Cloud Settings..."
            assert tr("Desconectar Nuvem Atual") == "Disconnect Current Cloud"
            assert tr("⚡ Transferência Turbo...") == "⚡ Turbo Transfer..."
            assert tr("Exportar Diagnóstico (.zip)") == "Export Diagnostics (.zip)"
            assert tr("Copiar Link Compartilhável...") == "Copy Shareable Link..."
            assert tr("Abrir na Web") == "Open on Web"
            assert tr("Cofre Criptografado (Rclone Crypt)") == "Encrypted Vault (Rclone Crypt)"
            assert tr("Montar automaticamente ao iniciar o DucksDrive") == "Mount automatically when DucksDrive starts"
        finally:
            set_language("pt_BR")


# ============================================================================
# 7. Release Manifest Consistency Tests
# ============================================================================
class TestReleaseConsistency:
    def test_project_versions_consistent_across_all_manifests(self):
        import pathlib
        import re
        import xml.etree.ElementTree as ET
        from ducksdrive import __version__

        root = pathlib.Path(__file__).resolve().parent.parent

        pyproject_text = (root / "pyproject.toml").read_text(encoding="utf-8")
        m_py = re.search(r'^version\s*=\s*"([^"]+)"', pyproject_text, re.MULTILINE)
        assert m_py is not None and m_py.group(1) == __version__

        pkgbuild_text = (root / "PKGBUILD").read_text(encoding="utf-8")
        m_pkg = re.search(r"^pkgver=([^\s]+)", pkgbuild_text, re.MULTILINE)
        assert m_pkg is not None and m_pkg.group(1) == __version__

        srcinfo_text = (root / ".SRCINFO").read_text(encoding="utf-8")
        m_src = re.search(r"^\s*pkgver\s*=\s*([^\s]+)", srcinfo_text, re.MULTILINE)
        assert m_src is not None and m_src.group(1) == __version__

        deb_text = (root / "packaging" / "build_deb.sh").read_text(encoding="utf-8")
        m_deb = re.search(r'^PKG_VER="([^"]+)"', deb_text, re.MULTILINE)
        assert m_deb is not None and m_deb.group(1) == __version__

        meta_tree = ET.parse(root / "packaging" / "flatpak" / "io.github.patopatetico2_lab.ducksdrive.metainfo.xml")
        first_rel = meta_tree.getroot().find("./releases/release")
        assert first_rel is not None and first_rel.get("version") == __version__


# ============================================================================
# 8. Sleep/Wake Power Monitor Tests
# ============================================================================
class TestPowerMonitor:
    def test_power_monitor_signals_and_controller_wake_reconnect(self, qapp, monkeypatch):
        from ducksdrive.main import RcloneAppController
        from ducksdrive.system.power_monitor import SystemPowerMonitor

        monitor = SystemPowerMonitor()
        events: list[str] = []
        monitor.system_sleeping.connect(lambda: events.append("sleep"))
        monitor.system_resumed.connect(lambda: events.append("resume"))

        monitor.on_prepare_for_sleep(True)
        monitor.on_prepare_for_sleep(False)
        assert events == ["sleep", "resume"]

        controller = RcloneAppController(qapp, tray_available=False)
        try:
            d = controller.get_or_create_daemon("gdrive")
            d.state = "mounted"
            d.is_running = lambda: True
            d._last_mount_params = ("gdrive", ["--fast-list"], True)
            d.current_read_only = True
            d.current_extra_args = ["--fast-list"]

            controller._on_system_sleeping()
            assert "gdrive" in controller._remotes_before_sleep

            # Simulate process dropped while asleep
            d.state = "error"
            d.is_running = lambda: False
            started_calls: list[tuple] = []
            monkeypatch.setattr("ducksdrive.main.is_path_mounted", lambda _p: False)
            monkeypatch.setattr(
                d,
                "start",
                lambda r, extra_args=None, read_only=False, startup_timeout=30.0, retry_on_timeout=0: started_calls.append(
                    (r, extra_args, read_only)
                ) or True,
            )

            controller._on_system_resumed()
            assert started_calls == [("gdrive", ["--fast-list"], True)]
        finally:
            controller.shutdown()


# ============================================================================
# 9. Context Menus & Full Keyring Encryption Flow Tests
# ============================================================================
class TestContextMenusAndKeyringEncryption:
    def test_keyring_verify_encrypt_decrypt_never_leaks_argv(self, tmp_path, monkeypatch):
        from ducksdrive.system import keyring_manager

        conf = tmp_path / "rclone.conf"
        conf.write_text("[gdrive]\ntype = drive\n", encoding="utf-8")
        monkeypatch.setenv("RCLONE_CONFIG", str(conf))
        monkeypatch.setattr(keyring_manager, "get_rclone_path", lambda: "/usr/bin/rclone")

        ok_proc = MagicMock(returncode=0, stdout="", stderr="")
        with patch("ducksdrive.system.keyring_manager.subprocess.run", return_value=ok_proc) as mock_run:
            ok_enc, _ = keyring_manager.encrypt_rclone_conf("super_secret_pw")
            assert ok_enc is True
            assert (tmp_path / "rclone.conf.bak").is_file()
            called_argv = mock_run.call_args.args[0]
            called_env = mock_run.call_args.kwargs["env"]
            assert called_argv == ["/usr/bin/rclone", "config", "encryption", "set"]
            assert "super_secret_pw" not in " ".join(called_argv)
            assert called_env["DUCKSDRIVE_RC_PASS"] == "super_secret_pw"
            assert "RCLONE_PASSWORD_COMMAND" in called_env

            ok_chk, _ = keyring_manager.verify_rclone_conf_password("super_secret_pw")
            assert ok_chk is True
            assert mock_run.call_args.args[0] == ["/usr/bin/rclone", "config", "encryption", "check"]

            ok_dec, _ = keyring_manager.decrypt_rclone_conf("super_secret_pw")
            assert ok_dec is True
            assert mock_run.call_args.args[0] == ["/usr/bin/rclone", "config", "encryption", "remove"]

    def test_filemanager_context_menus_and_path_resolution(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_settings
        from ducksdrive.system import filemanager_integration

        xdg_data = tmp_path / "share"
        nautilus_dir = xdg_data / "nautilus"
        nautilus_dir.mkdir(parents=True)
        nemo_dir = xdg_data / "nemo"
        nemo_dir.mkdir(parents=True)
        monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))

        cfg_file = tmp_path / "config.json"
        monkeypatch.setattr(rclone_settings, "CONFIG_FILE", str(cfg_file))
        monkeypatch.setattr(rclone_settings, "CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)

        mount_custom = tmp_path / "Mounts" / "WorkDrive"
        (mount_custom / "Docs").mkdir(parents=True)
        doc_file = mount_custom / "Docs" / "plan.pdf"
        doc_file.write_text("ok", encoding="utf-8")
        rclone_settings.save_remote_config("gdrive_work", {"custom_mount_point": str(mount_custom)})

        assert filemanager_integration.resolve_mount_for_local_path(str(doc_file)) == (
            "gdrive_work",
            str(mount_custom),
            "Docs/plan.pdf",
        )
        assert filemanager_integration.resolve_mount_for_local_path("/etc/hosts") is None

        monkeypatch.setattr(
            rclone_settings,
            "_resolve_autostart_command",
            lambda: ("/usr/bin/ducksdrive --autostart", "/usr/bin/ducksdrive", "ducksdrive"),
        )
        assert filemanager_integration.install_filemanager_context_menus() is True

        kde_menu = xdg_data / "kio" / "servicemenus" / "ducksdrive.desktop"
        assert kde_menu.is_file()
        kde_txt = kde_menu.read_text(encoding="utf-8")
        assert "/usr/bin/ducksdrive --action copy-link %f" in kde_txt
        assert "/usr/bin/ducksdrive --action open-web %f" in kde_txt
        assert "X-KDE-Protocols=file" in kde_txt

        nautilus_link = xdg_data / "nautilus" / "scripts" / "DucksDrive - Copiar Link"
        assert nautilus_link.is_file()
        assert "--action copy-link" in nautilus_link.read_text(encoding="utf-8")

        nemo_link = xdg_data / "nemo" / "actions" / "ducksdrive-copy-link.nemo_action"
        assert nemo_link.is_file()
        assert "--action copy-link" in nemo_link.read_text(encoding="utf-8")

        with patch("ducksdrive.core.rclone_config.create_public_link", return_value=(True, "https://drive.google.com/x")):
            with patch("ducksdrive.system.filemanager_integration.copy_text_to_clipboard_cli", return_value=True) as mock_clip:
                with patch("ducksdrive.system.notifications.notify_info"):
                    assert filemanager_integration.run_context_action("copy-link", str(doc_file)) == 0
                    mock_clip.assert_called_once_with("https://drive.google.com/x")

        # When no CLI clipboard tool succeeds, warn clearly with install hint + link
        with patch("ducksdrive.core.rclone_config.create_public_link", return_value=(True, "https://drive.google.com/x")):
            with patch("ducksdrive.system.filemanager_integration.copy_text_to_clipboard_cli", return_value=False):
                with patch("ducksdrive.system.notifications.notify_warning") as mock_warn:
                    assert filemanager_integration.run_context_action("copy-link", str(doc_file)) == 0
                    mock_warn.assert_called_once()
                    warn_msg = mock_warn.call_args.args[1]
                    assert "wl-clipboard" in warn_msg
                    assert "https://drive.google.com/x" in warn_msg

        # Inside Flatpak, host ~/.local/share must be used instead of sandboxed XDG_DATA_HOME
        fake_home = tmp_path / "flatpak_home"
        with monkeypatch.context() as mp:
            mp.setenv("FLATPAK_ID", "io.github.patopatetico2_lab.ducksdrive")
            mp.setattr(os.path, "expanduser", lambda p: str(fake_home) if p == "~" else os.path.normpath(p))
            assert filemanager_integration._get_host_xdg_data_dir() == str(fake_home / ".local" / "share")

        # copy-path action copies remote:relative/path
        with patch("ducksdrive.system.filemanager_integration.copy_text_to_clipboard_cli", return_value=True) as mock_clip:
            with patch("ducksdrive.system.notifications.notify_info") as mock_info:
                assert filemanager_integration.run_context_action("copy-path", str(doc_file)) == 0
                mock_clip.assert_called_once_with("gdrive_work:Docs/plan.pdf")
                mock_info.assert_called_once()

        # Outside mount warning lists available configured cloud folders
        with patch("ducksdrive.system.notifications.notify_warning") as mock_warn:
            assert filemanager_integration.run_context_action("copy-link", "/etc/hosts") == 1
            mock_warn.assert_called_once()
            assert "gdrive_work" in mock_warn.call_args.args[1]

        # Flatpak host clipboard fallback via flatpak-spawn --host
        with monkeypatch.context() as mp:
            mp.setenv("FLATPAK_ID", "io.github.patopatetico2_lab.ducksdrive")
            mp.setenv("WAYLAND_DISPLAY", "wayland-0")
            mp.setattr(
                filemanager_integration.shutil,
                "which",
                lambda name: "/usr/bin/flatpak-spawn" if name == "flatpak-spawn" else None,
            )
            ok_proc = MagicMock(returncode=0)
            with patch("ducksdrive.system.filemanager_integration.subprocess.run", return_value=ok_proc) as mock_run:
                assert filemanager_integration.copy_text_to_clipboard_cli("hello") is True
                assert mock_run.call_args.args[0] == ["/usr/bin/flatpak-spawn", "--host", "wl-copy"]

        # Environment diagnostics returns distro install command when optional tools are missing
        with monkeypatch.context() as mp:
            mp.setenv("WAYLAND_DISPLAY", "wayland-0")
            mp.setattr(filemanager_integration.os.path, "exists", lambda p: p == "/etc/arch-release")
            mp.setattr(
                filemanager_integration.shutil,
                "which",
                lambda name: "/usr/bin/fusermount3" if name == "fusermount3" else None,
            )
            with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
                items, cmd = filemanager_integration.collect_environment_diagnostics()
            assert len(items) == 5
            assert cmd.startswith("sudo pacman -S ")
            assert "wl-clipboard" in cmd
            assert "libsecret" in cmd

            with patch(
                "ducksdrive.core.rclone_config.get_rclone_path",
                side_effect=FileNotFoundError("no rclone"),
            ):
                items_missing, cmd_missing = filemanager_integration.collect_environment_diagnostics()
            assert items_missing[0][0] == "rclone"
            assert items_missing[0][1] is False
            assert "rclone" in cmd_missing

        # Switching app language to en_US must retranslate KDE, Nemo, and Nautilus entries (and clean old script names)
        from ducksdrive.i18n import set_language

        set_language("en_US")
        try:
            assert filemanager_integration.install_filemanager_context_menus() is True
            kde_en = kde_menu.read_text(encoding="utf-8")
            assert "Copy Shareable Link (DucksDrive)" in kde_en
            assert "Copy Cloud Path (DucksDrive)" in kde_en
            assert "Open on Web (DucksDrive)" in kde_en
            assert "Copy Shareable Link (DucksDrive)" in nemo_link.read_text(encoding="utf-8")
            assert (xdg_data / "nemo" / "actions" / "ducksdrive-copy-path.nemo_action").is_file()
            assert not nautilus_link.exists()
            assert (xdg_data / "nautilus" / "scripts" / "DucksDrive - Copy Link").is_file()
            assert (xdg_data / "nautilus" / "scripts" / "DucksDrive - Copy Cloud Path").is_file()
        finally:
            set_language("pt_BR")

        assert filemanager_integration.remove_filemanager_context_menus() is True
        assert not kde_menu.exists()
        assert not (xdg_data / "nautilus" / "scripts" / "DucksDrive - Copy Link").exists()
        assert not (xdg_data / "nautilus" / "scripts" / "DucksDrive - Copy Cloud Path").exists()
        assert not nemo_link.exists()
        assert not (xdg_data / "nemo" / "actions" / "ducksdrive-copy-path.nemo_action").exists()
