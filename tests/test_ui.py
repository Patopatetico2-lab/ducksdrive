"""
tests/test_ui.py - Tray, StatusPopup, LogViewer, SettingsDialog, and GNOME fallback UI tests.
"""

import os
import tempfile
from unittest.mock import MagicMock, patch

from ducksdrive.i18n import tr


# ============================================================================
# 1. Diagnostic Log Viewer Tests
# ============================================================================
class TestLogViewer:
    def test_log_viewer_level_filter(self, qapp):
        from ducksdrive.ui.log_viewer import LogViewerDialog

        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            f.write("2026/11/08 12:00:00 INFO  : Normal information line\n")
            f.write("2026/11/08 12:00:01 NOTICE: Notice warning message\n")
            f.write("2026/11/08 12:00:02 ERROR : Fatal failure occurred in transfer\n")
            tmp_log = f.name

        try:
            viewer = LogViewerDialog(initial_file=tmp_log)
            # Check lines were read
            raw_text = viewer.text_edit.toPlainText()
            assert "Normal information line" in raw_text
            assert "Fatal failure occurred" in raw_text

            # Test ERROR filter
            viewer.level_combo.setCurrentIndex(2)
            filtered_text = viewer.text_edit.toPlainText()
            assert "Fatal failure occurred" in filtered_text
            assert "Normal information line" not in filtered_text

            # Test WARN + ERR filter
            viewer.level_combo.setCurrentIndex(1)
            warn_text = viewer.text_edit.toPlainText()
            assert "Fatal failure occurred" in warn_text
            assert "Notice warning message" in warn_text
            assert "Normal information line" not in warn_text

            # Test search filter
            viewer.level_combo.setCurrentIndex(0)
            viewer.search_edit.setText("information")
            search_text = viewer.text_edit.toPlainText()
            assert "Normal information line" in search_text
            assert "Fatal failure occurred" not in search_text

            viewer.close()
        finally:
            if os.path.exists(tmp_log):
                os.remove(tmp_log)

    def test_log_viewer_notice_filter_and_tail_read(self, qapp):
        from ducksdrive.ui.log_viewer import LogViewerDialog

        with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
            f.write("2026/11/19 10:00:00 INFO  : Everything ok\n")
            f.write("2026/11/19 10:00:01 NOTICE: Rate limit hit, slowing down\n")
            tmp_log = f.name

        try:
            viewer = LogViewerDialog(initial_file=tmp_log)
            viewer.level_combo.setCurrentIndex(1)  # warn_err
            txt = viewer.text_edit.toPlainText()
            assert "Rate limit hit" in txt
            assert "Everything ok" not in txt
            viewer.close()
        finally:
            if os.path.exists(tmp_log):
                os.remove(tmp_log)


# ============================================================================
# 2. Multi-Mount UI and Controller Tests
# ============================================================================
class TestMultiMountUI:
    def test_tray_icon_daemons_collection(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.ui.gui_tray import RcloneTrayIcon

        d1 = RcloneDaemon(remote_name="cloud1")
        d2 = RcloneDaemon(remote_name="cloud2")

        tray = RcloneTrayIcon(daemon=d1, daemons={"cloud1": d1})
        assert "cloud1" in tray.daemons
        assert tray.daemon is d1

        tray.register_daemon("cloud2", d2)
        assert "cloud2" in tray.daemons
        assert tray.get_or_create_daemon("cloud2") is d2
        assert len(tray.daemons) == 2

    def test_status_popup_remote_selector(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.ui.status_popup import StatusPopup

        d1 = RcloneDaemon(remote_name="gdrive")
        d2 = RcloneDaemon(remote_name="onedrive")

        popup = StatusPopup(daemon=d1, daemons={"gdrive": d1, "onedrive": d2})
        assert popup.remote_combo is not None
        assert popup.remote_combo.count() == 2

        # Selecting onedrive updates active daemon
        idx = popup.remote_combo.findData("onedrive")
        assert idx >= 0
        popup.remote_combo.setCurrentIndex(idx)
        assert popup.active_remote == "onedrive"
        assert popup.get_active_daemon() is d2

    def test_controller_multi_mount_orchestration(self, qapp):
        from ducksdrive.main import RcloneAppController

        controller = RcloneAppController(qapp, tray_available=False)
        d_gdrive = controller.get_or_create_daemon("gdrive")
        d_onedrive = controller.get_or_create_daemon("onedrive")

        assert controller.daemons["gdrive"] is d_gdrive
        assert controller.daemons["onedrive"] is d_onedrive
        assert "gdrive" in controller.tray.daemons
        assert "onedrive" in controller.tray.daemons

        # Clean shutdown test
        controller.shutdown()
        assert controller._is_shutting_down is True

    def test_status_popup_multi_mount_speed_chart(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.core.rclone_stats import StatsData
        from ducksdrive.ui.status_popup import StatusPopup

        d1 = RcloneDaemon(remote_name="gdrive")
        d2 = RcloneDaemon(remote_name="onedrive")
        popup = StatusPopup(daemon=d1, daemons={"gdrive": d1, "onedrive": d2})

        # Telemetry for gdrive
        stats1 = StatsData(is_online=True, speed_mb_s=15.5, status_text="15.5 MB/s")
        popup.update_stats_for_remote("gdrive", stats1)
        assert popup.chart_widget.speed_history[-1] == 15.5
        assert popup._latest_stats is stats1

        # Switch to onedrive
        stats2 = StatsData(is_online=True, speed_mb_s=2.3, status_text="2.3 MB/s")
        popup.update_stats_for_remote("onedrive", stats2)
        idx = popup.remote_combo.findData("onedrive")
        popup.remote_combo.setCurrentIndex(idx)
        assert popup.current_remote_name == "onedrive"
        assert popup._latest_stats is stats2
        assert popup.chart_widget.speed_history[-1] == 2.3

    def test_tray_unmount_all_checks_all_daemons(self, qapp):
        from ducksdrive.core.rclone_daemon import RCCredentials, RcloneDaemon
        from ducksdrive.ui.gui_tray import RcloneTrayIcon

        d1 = RcloneDaemon(remote_name="d1")
        d2 = RcloneDaemon(remote_name="d2")
        d1.rc_credentials = RCCredentials(user="u1", password="p1", host="127.0.0.1", port=5572)
        d2.rc_credentials = RCCredentials(user="u2", password="p2", host="127.0.0.1", port=5573)
        d1.is_running = lambda: True
        d2.is_running = lambda: True

        tray = RcloneTrayIcon(daemon=d1, daemons={"d1": d1, "d2": d2})

        # Mock fetch_vfs_queue: d1 has 0 pending, d2 has 3 pending
        def mock_fetch(creds):
            return 3 if creds.port == 5573 else 0

        with patch("ducksdrive.ui.gui_tray.fetch_vfs_queue", side_effect=mock_fetch):
            with patch("ducksdrive.ui.gui_tray.QMessageBox.warning") as mock_box:
                mock_box.return_value = 0  # No
                tray._unmount_all()
                if tray.runner._current:
                    tray.runner._current.wait(1000)
                qapp.processEvents()
                # Ensure warning was triggered due to d2 pending transfers
                mock_box.assert_called_once()


# ============================================================================
# 3. GNOME Wayland / Fallback Window Mode Tests
# ============================================================================
class TestGnomeFallback:
    def test_window_mode_initialization(self, qapp):
        from ducksdrive.ui.status_popup import StatusPopup

        popup = StatusPopup(daemon=None, window_mode=True)
        assert popup._window_mode is True
        assert tr("Painel de Controle") in popup.windowTitle()

    def test_controller_tray_unavailable_mode(self, qapp):
        from ducksdrive.main import RcloneAppController

        controller = RcloneAppController(qapp, tray_available=False)
        assert controller.tray_available is False
        assert controller.tray.status_popup._window_mode is True
        controller.shutdown()


# ============================================================================
# 4. UI Regressions, Inhibitors, Bandwidth, and Transfer Improvements Tests
# ============================================================================
class TestUIRegressions:
    def test_inhibitor_popup_banner_integration(self, qapp):
        from ducksdrive.ui.status_popup import StatusPopup

        popup = StatusPopup(daemon=None, window_mode=True)
        assert popup.lbl_inhibitor_banner.isHidden()

        # Activate inhibitor
        popup.set_inhibitor_active(True, pending_count=5)
        assert not popup.lbl_inhibitor_banner.isHidden()
        assert "5" in popup.lbl_inhibitor_banner.text()

        # Release inhibitor
        popup.set_inhibitor_active(False, pending_count=0)
        assert popup.lbl_inhibitor_banner.isHidden()

    def test_status_popup_quick_bwlimit_ui(self, qapp):
        from ducksdrive.core.rclone_daemon import RCCredentials, RcloneDaemon
        from ducksdrive.ui.status_popup import StatusPopup

        daemon = RcloneDaemon()
        daemon.rc_credentials = RCCredentials(user="u", password="p", host="127.0.0.1", port=5572)
        daemon.process = MagicMock()
        daemon.process.poll.return_value = None  # running

        popup = StatusPopup(daemon=daemon, window_mode=True)
        idx_5m = popup.combo_bwlimit.findData("5M")
        assert idx_5m >= 0

        with patch("ducksdrive.ui.status_popup.set_rc_bwlimit") as mock_set:
            popup.combo_bwlimit.setCurrentIndex(idx_5m)
            popup._pause_runner.wait_all(2000)
            mock_set.assert_called_with(daemon.rc_credentials, "5M")

    def test_status_popup_clear_inactive_vfs_ui(self, qapp):
        from ducksdrive.core.rclone_daemon import RCCredentials, RcloneDaemon
        from ducksdrive.ui.status_popup import StatusPopup

        daemon = RcloneDaemon()
        daemon.rc_credentials = RCCredentials(user="u", password="p", host="127.0.0.1", port=5572)
        daemon.process = MagicMock()
        daemon.process.poll.return_value = None  # running

        popup = StatusPopup(daemon=daemon, window_mode=True)
        with patch("ducksdrive.ui.status_popup.rc_vfs_forget", return_value=True) as mock_forget:
            popup._on_clear_inactive_vfs()
            popup._pause_runner.wait_all(2000)
            mock_forget.assert_called_with(daemon.rc_credentials)

    def test_daemon_preserves_remote_after_stop_and_popup_preserves_pause(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.ui.status_popup import StatusPopup

        d1 = RcloneDaemon(remote_name="gdrive")
        d2 = RcloneDaemon(remote_name="onedrive")
        d1.state = "mounted"
        d2.state = "mounted"
        d1.is_running = lambda: True
        d2.is_running = lambda: True
        d1.is_user_paused = True
        d2.is_user_paused = False

        popup = StatusPopup(daemon=d1, daemons={"gdrive": d1, "onedrive": d2})
        popup._on_daemon_state_changed("mounted", "gdrive")
        assert popup.is_paused is True

        # Switch to onedrive -> not paused, and gdrive keeps is_user_paused=True
        idx_od = popup.remote_combo.findData("onedrive")
        popup.remote_combo.setCurrentIndex(idx_od)
        assert popup.is_paused is False
        assert d1.is_user_paused is True

        # Switch back to gdrive -> restored pause state
        idx_gd = popup.remote_combo.findData("gdrive")
        popup.remote_combo.setCurrentIndex(idx_gd)
        assert popup.is_paused is True

        # Stop gdrive daemon -> current_remote is preserved
        d1._finish_stop(True)
        assert d1.current_remote == "gdrive"
        assert d1.is_user_paused is False

    def test_no_duplicate_mount_notifications_and_no_tray_logs_action(self, qapp):
        from ducksdrive.main import RcloneAppController

        controller = RcloneAppController(qapp, tray_available=False)
        d = controller.get_or_create_daemon("gdrive")
        d.is_running = lambda: True

        # Tray menu should not have duplicate "Ver Logs" action
        menu_texts = [act.text() for act in controller.tray._menu.actions()]
        assert not any("Logs" in text for text in menu_texts)

        with patch("ducksdrive.ui.gui_tray.notify_mount_success") as mock_notify:
            with patch.object(controller.runner, "submit"):
                d._set_state("mounted")
                qapp.processEvents()
                # Exactly one mount notification across controller + tray
                mock_notify.assert_called_once()

        controller.shutdown()

    def test_sync_complete_notification_reports_file_count(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.core.rclone_stats import StatsData
        from ducksdrive.ui.gui_tray import RcloneTrayIcon

        d = RcloneDaemon(remote_name="gdrive")
        tray = RcloneTrayIcon(daemon=d, daemons={"gdrive": d})

        s_active = StatsData(
            is_online=True,
            transfers_count=0,
            active_transfers=[{"name": "a.txt", "percentage": 50}, {"name": "b.txt", "percentage": 20}],
        )
        tray.update_stats_for_remote("gdrive", s_active)

        s_done = StatsData(is_online=True, transfers_count=2, active_transfers=[])
        with patch("ducksdrive.ui.gui_tray.notify_sync_complete") as mock_sync_done:
            tray.update_stats_for_remote("gdrive", s_done)
            mock_sync_done.assert_called_once()
            assert mock_sync_done.call_args.kwargs.get("file_count") == 2

    def test_settings_dialog_clear_cache_handles_multiple_daemons(self, qapp, monkeypatch):
        from ducksdrive.core.rclone_daemon import RCCredentials, RcloneDaemon
        from ducksdrive.ui import settings_dialog
        from ducksdrive.ui.settings_dialog import SettingsDialog

        monkeypatch.setattr(settings_dialog, "load_config", lambda: {"theme": "auto", "language": "pt_BR"})
        monkeypatch.setattr(settings_dialog, "get_vfs_cache_usage_bytes", lambda: 1024 * 1024)

        d1 = MagicMock(spec=RcloneDaemon)
        d1.current_remote = "gdrive"
        d1.current_read_only = False
        d1.current_extra_args = None
        d1.rc_credentials = RCCredentials(user="u1", password="p1", port=5572)
        d1.is_running.return_value = True
        d1.stop_async.side_effect = lambda on_done=None: on_done() if on_done else None

        d2 = MagicMock(spec=RcloneDaemon)
        d2.current_remote = "onedrive"
        d2.current_read_only = True
        d2.current_extra_args = ["--fast-list"]
        d2.rc_credentials = RCCredentials(user="u2", password="p2", port=5573)
        d2.is_running.return_value = True
        d2.stop_async.side_effect = lambda on_done=None: on_done() if on_done else None

        dlg = SettingsDialog(daemon=d1, daemons={"gdrive": d1, "onedrive": d2})
        while dlg._cache_runner._current is not None:
            dlg._cache_runner._current.wait(1000)
            qapp.processEvents()

        with patch("ducksdrive.resources.get_install_root", return_value="/usr/share/ducksdrive"):
            with patch("ducksdrive.ui.settings_dialog.clear_vfs_cache_files", return_value=True) as mock_clear:
                with patch(
                    "ducksdrive.ui.settings_dialog.QMessageBox.question",
                    return_value=settings_dialog.QMessageBox.Yes,
                ):
                    with patch("ducksdrive.ui.settings_dialog.QMessageBox.information"):
                        dlg._on_pre_clear_checked((1024 * 1024, 0))
                        while dlg._cache_runner._current is not None or dlg._clearing_cache:
                            if dlg._cache_runner._current is not None:
                                dlg._cache_runner._current.wait(1000)
                            qapp.processEvents()
                        mock_clear.assert_called_once()
                        d1.stop_async.assert_called_once()
                        d2.stop_async.assert_called_once()
                        d1.start.assert_called_once_with("gdrive", extra_args=None, read_only=False)
                        d2.start.assert_called_once_with("onedrive", extra_args=["--fast-list"], read_only=True)

            with patch.object(settings_dialog.QMessageBox, "exec", return_value=0) as mock_exec:
                with patch.object(settings_dialog.QMessageBox, "clickedButton", return_value=None):
                    dlg._on_uninstall()
                    mock_exec.assert_called_once()

    def test_settings_dialog_decimal_cache_size_parsing(self, qapp, monkeypatch):
        from ducksdrive.ui import settings_dialog
        from ducksdrive.ui.settings_dialog import SettingsDialog

        monkeypatch.setattr(
            settings_dialog,
            "load_config",
            lambda: {"vfs_cache_max_size": "2.5G", "theme": "auto", "language": "pt_BR"},
        )
        monkeypatch.setattr(settings_dialog, "get_vfs_cache_usage_bytes", lambda: 0)

        dlg = SettingsDialog()
        dlg._cache_runner.wait_all(1000)
        assert dlg.cache_spin.value() in (2, 3)  # Must never parse "2.5G" as 25 GB
        dlg.close()

    def test_multi_mount_tray_header_resets_after_sync_and_no_duplicate_signals(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.core.rclone_stats import StatsData
        from ducksdrive.ui.gui_tray import RcloneTrayIcon

        d1 = RcloneDaemon(remote_name="gdrive")
        d2 = RcloneDaemon(remote_name="onedrive")
        d1.state = "mounted"
        d2.state = "mounted"
        d1.is_running = lambda: True
        d2.is_running = lambda: True

        tray = RcloneTrayIcon(daemon=d1, daemons={"gdrive": d1, "onedrive": d2})

        # Ensure state_changed is only connected once per daemon
        calls = []
        orig_handler = tray._on_state_changed

        def _spy(state, rem=None):
            calls.append((state, rem))
            return orig_handler(state, rem)

        tray._on_state_changed = _spy
        d1._set_state("mounted")
        qapp.processEvents()
        assert len(calls) == 1

        # Multi-mount syncing then idle restores "2 Nuvens Conectadas"
        tray.update_stats_for_remote(
            "gdrive",
            StatsData(is_online=True, transfers_count=5, active_transfers=[{"name": "a.bin", "percentage": 50}]),
        )
        assert "Sincronizando" in tray.action_status.text()

        with patch("ducksdrive.ui.gui_tray.notify_sync_complete") as mock_done:
            tray.update_stats_for_remote(
                "gdrive",
                StatsData(is_online=True, transfers_count=6, active_transfers=[]),
            )
            mock_done.assert_called_once()
            assert mock_done.call_args.kwargs.get("file_count") == 1
        assert "2" in tray.action_status.text()
        assert "Sincronizando" not in tray.action_status.text()

    def test_instant_transfer_speed_and_item_details_formatting(self, qapp):
        from ducksdrive.core import rclone_stats
        from ducksdrive.core.rclone_daemon import RCCredentials
        from ducksdrive.ui.status_popup import StatusPopup, _format_transfer_item_details

        creds = RCCredentials(user="u", password="p", host="127.0.0.1", port=5572)
        rc_payload = {
            "speed": 100000.0,  # stale historical session average
            "bytes": 524288000,
            "transfers": 3,
            "errors": 0,
            "eta": 90,
            "transferring": [
                {
                    "name": "video_4k.mp4",
                    "size": 1073741824,
                    "bytes": 536870912,
                    "percentage": 50,
                    "speed": 6291456.0,  # 6.00 MB/s instantaneous
                    "direction": "download",
                }
            ],
        }
        with patch.object(rclone_stats, "rc_request", return_value=(200, rc_payload)):
            st = rclone_stats.fetch_rclone_stats(creds)
            assert st.is_online is True
            assert round(st.speed_mb_s, 2) == 6.00

        disp_name, pct, detail = _format_transfer_item_details(rc_payload["transferring"][0], "Arquivo")
        assert disp_name.startswith("↓ ")
        assert pct == 50
        assert "512.00 MB / 1.00 GB" in detail
        assert "6.00 MB/s" in detail

        # Verify throttled state display in StatusPopup
        popup = StatusPopup(daemon=None, window_mode=True)
        st.is_throttled = True
        popup._render_stats(st)
        assert "API" in popup.speed_value.text()

    def test_asymmetric_bandwidth_and_turbo_transfer_endpoints(self, qapp, tmp_path):
        from ducksdrive.ui.status_popup import StatusPopup, TurboTransferDialog

        popup = StatusPopup(daemon=None, window_mode=True)
        assert popup.combo_bwlimit.findData("4M:off") >= 0

        mount_root = tmp_path / "CloudDrives" / "drive"
        sub = mount_root / "Projetos" / "2026"
        sub.mkdir(parents=True)
        local_dst = tmp_path / "Downloads" / "Backup"

        dlg = TurboTransferDialog(remote_name="drive", mount_point=str(mount_root))
        dlg.cloud_path_edit.setText(str(sub))
        dlg.local_path_edit.setText(str(local_dst))
        resolved = dlg._resolve_endpoints()
        assert resolved is not None
        src, dst, mode = resolved
        assert mode == "download"
        assert src == "drive:Projetos/2026"
        assert dst == str(local_dst)
        dlg.close()

    def test_popup_uses_dedicated_menu_without_redundant_actions(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.ui.gui_tray import RcloneTrayIcon

        d1 = RcloneDaemon(remote_name="gdrive")
        d1.state = "stopped"
        tray = RcloneTrayIcon(daemon=d1, daemons={"gdrive": d1})

        popup_menu = tray.status_popup.btn_menu.menu()
        assert popup_menu is tray._popup_menu
        assert popup_menu is not tray._menu

        popup_texts = [a.text() for a in popup_menu.actions() if not a.isSeparator()]
        assert "Abrir Painel de Transferências" not in popup_texts
        assert "Abrir Pasta Local" not in popup_texts
        assert "Atualizar Pastas" not in popup_texts
        assert "Configurações da Nuvem Atual..." in popup_texts
        assert "Gerenciar Nuvens" in popup_texts
        assert "Configurações..." in popup_texts
        assert "Sair" in popup_texts

        tray._sync_popup_menu_state()
        assert tray.popup_action_cloud_settings.isEnabled() is True
        assert tray.popup_action_disconnect_current.isVisible() is False

        d1.state = "mounted"
        d1.is_running = lambda: True
        tray._sync_popup_menu_state()
        assert tray.popup_action_disconnect_current.isVisible() is True
        assert tray.popup_action_disconnect_current.isEnabled() is True

    def test_popup_quick_remote_settings_button_state(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.ui.status_popup import StatusPopup

        popup = StatusPopup(daemon=None, window_mode=True)
        assert popup.btn_remote_settings.isEnabled() is False

        d1 = RcloneDaemon(remote_name="gdrive")
        popup.register_daemon("gdrive", d1)
        assert popup.btn_remote_settings.isEnabled() is True

        with patch("ducksdrive.ui.remote_settings_dialog.RemoteSettingsDialog") as mock_dlg:
            popup._open_current_remote_settings()
            mock_dlg.assert_called_once()
            mock_dlg.return_value.exec.assert_called_once()

    def test_settings_dialog_uses_three_tabs_and_shared_presets(self, qapp, monkeypatch):
        from ducksdrive.core.rclone_settings import BANDWIDTH_LIMIT_PRESETS, PERFORMANCE_PROFILE_PRESETS
        from ducksdrive.ui import settings_dialog
        from ducksdrive.ui.settings_dialog import SettingsDialog

        monkeypatch.setattr(settings_dialog, "load_config", lambda: {"theme": "auto", "language": "pt_BR"})
        monkeypatch.setattr(settings_dialog, "get_vfs_cache_usage_bytes", lambda: 0)

        dlg = SettingsDialog()
        dlg._cache_runner.wait_all(1000)
        assert dlg.tabs.count() == 3
        tab_titles = [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())]
        assert tab_titles == ["Geral", "Desempenho e Cache", "Segurança e Manutenção"]
        assert dlg.btn_save.text() == "Salvar Configurações"
        assert dlg.profile_combo.count() == len(PERFORMANCE_PROFILE_PRESETS)
        assert dlg.bwlimit_combo.count() == len(BANDWIDTH_LIMIT_PRESETS)
        dlg.close()

    def test_remote_settings_dialog_scrollable_and_shared_presets(self, qapp, monkeypatch):
        from PySide6.QtWidgets import QScrollArea
        from ducksdrive.core.rclone_settings import BANDWIDTH_LIMIT_PRESETS, PERFORMANCE_PROFILE_PRESETS
        from ducksdrive.ui import remote_settings_dialog
        from ducksdrive.ui.remote_settings_dialog import RemoteSettingsDialog

        monkeypatch.setattr(remote_settings_dialog, "get_remote_type_fast", lambda _r: "drive")
        monkeypatch.setattr(remote_settings_dialog, "get_drive_client_credentials", lambda _r: ("", ""))
        monkeypatch.setattr(remote_settings_dialog, "get_remote_config", lambda _r: {})
        monkeypatch.setattr(remote_settings_dialog, "load_config", lambda: {"theme": "auto"})

        dlg = RemoteSettingsDialog("gdrive")
        assert isinstance(dlg.scroll_area, QScrollArea)
        assert dlg.btn_save.text() == "Salvar"
        assert dlg.profile_combo.count() == 1 + len(PERFORMANCE_PROFILE_PRESETS)
        assert dlg.bwlimit_combo.count() == 1 + len(BANDWIDTH_LIMIT_PRESETS)
        dlg.close()

    def test_extracted_dialogs_importable_from_new_and_legacy_paths(self):
        from ducksdrive.ui.gui_tray import NewRemoteDialog as LegacyNewRemoteDialog
        from ducksdrive.ui.new_remote_dialog import NewRemoteDialog
        from ducksdrive.ui.popup_widgets import SpeedChartWidget
        from ducksdrive.ui.status_popup import SpeedChartWidget as LegacySpeedChartWidget
        from ducksdrive.ui.status_popup import TurboTransferDialog as LegacyTurboDialog
        from ducksdrive.ui.turbo_transfer_dialog import TurboTransferDialog

        assert NewRemoteDialog is LegacyNewRemoteDialog
        assert TurboTransferDialog is LegacyTurboDialog
        assert SpeedChartWidget is LegacySpeedChartWidget

    def test_turbo_transfer_stats_parsing_bwlimit_drag_drop_and_lifecycle(self, qapp, tmp_path, monkeypatch):
        from ducksdrive.ui import turbo_transfer_dialog
        from ducksdrive.ui.turbo_transfer_dialog import TurboTransferDialog, parse_rclone_stats_line

        parsed = parse_rclone_stats_line("2026/11/21 12:00:00 INFO  :   120.5 MiB / 500 MiB, 24%, 15.2 MiB/s, ETA 25s")
        assert parsed is not None
        assert parsed[0] == 24
        assert "120.5 MiB / 500 MiB" in parsed[1]
        assert "ETA 25s" in parsed[1]
        assert parse_rclone_stats_line("2026/11/21 12:00:00 DEBUG : Checking directory") is None

        mount_root = tmp_path / "CloudDrives" / "gdrive"
        cloud_sub = mount_root / "Projetos"
        cloud_sub.mkdir(parents=True)
        local_dir = tmp_path / "Downloads"
        local_dir.mkdir(parents=True)

        monkeypatch.setattr(turbo_transfer_dialog, "load_config", lambda: {"bwlimit": "10M", "theme": "auto"})
        monkeypatch.setattr(turbo_transfer_dialog, "get_remote_config", lambda _r: {"bwlimit": "4M:off"})

        dlg = TurboTransferDialog(remote_name="gdrive", mount_point=str(mount_root))
        assert dlg.handle_dropped_path(str(cloud_sub)) == "cloud"
        assert dlg.cloud_path_edit.text() == "Projetos"
        assert dlg.handle_dropped_path(str(local_dir)) == "local"
        assert dlg.local_path_edit.text() == str(local_dir)

        assert dlg._effective_bwlimit() == ""
        dlg.bwlimit_checkbox.setChecked(True)
        assert dlg._effective_bwlimit() == "4M:off"

        dlg._on_progress_updated(24, parsed[1])
        assert dlg.progress_bar.maximum() == 100
        assert dlg.progress_bar.value() == 24
        dlg._on_finished(True, "Concluído", "download")
        assert dlg.progress_bar.value() == 100
        dlg.close()

    def test_new_remote_dialog_crypt_s3_presets_b2_and_smb(self, qapp):
        from ducksdrive.ui.new_remote_dialog import NewRemoteDialog

        dlg = NewRemoteDialog(existing_names=["gdrive", "onedrive"])

        # Crypt wizard
        crypt_idx = dlg.type_combo.findData("crypt")
        assert crypt_idx >= 0
        dlg.type_combo.setCurrentIndex(crypt_idx)
        dlg.name_input.setText("meu_cofre")
        dlg.crypt_folder_input.setText("Secretos")
        dlg.crypt_pass_input.setText("senha-forte")
        dlg.crypt_salt_input.setText("salt-extra")
        name, rtype, params = dlg.get_data()
        assert (name, rtype) == ("meu_cofre", "crypt")
        assert params["remote"] == "gdrive:Secretos"
        assert params["password"] == "senha-forte"
        assert params["password2"] == "salt-extra"
        assert params["filename_encryption"] == "standard"

        # S3 preset (Cloudflare R2)
        s3_idx = dlg.type_combo.findData("s3")
        dlg.type_combo.setCurrentIndex(s3_idx)
        r2_idx = dlg.s3_preset_combo.findData("Cloudflare")
        assert r2_idx >= 0
        dlg.s3_preset_combo.setCurrentIndex(r2_idx)
        dlg.s3_key_input.setText("ak")
        dlg.s3_secret_input.setText("sk")
        dlg.s3_endpoint_input.setText("https://acct.r2.cloudflarestorage.com")
        _, _, s3_params = dlg.get_data()
        assert s3_params["provider"] == "Cloudflare"
        assert s3_params["endpoint"] == "https://acct.r2.cloudflarestorage.com"

        # SMB
        smb_idx = dlg.type_combo.findData("smb")
        dlg.type_combo.setCurrentIndex(smb_idx)
        dlg.ftp_host_input.setText("192.168.1.50")
        dlg.ftp_user_input.setText("nasuser")
        dlg.ftp_pass_input.setText("naspass")
        dlg.smb_domain_input.setText("HOME")
        _, _, smb_params = dlg.get_data()
        assert smb_params == {"host": "192.168.1.50", "user": "nasuser", "pass": "naspass", "domain": "HOME"}
        dlg.close()

    def test_remote_settings_dialog_auto_mount_checkbox(self, qapp, monkeypatch):
        from ducksdrive.ui import remote_settings_dialog
        from ducksdrive.ui.remote_settings_dialog import RemoteSettingsDialog

        monkeypatch.setattr(remote_settings_dialog, "get_remote_type_fast", lambda _r: "drive")
        monkeypatch.setattr(remote_settings_dialog, "get_drive_client_credentials", lambda _r: ("", ""))
        monkeypatch.setattr(remote_settings_dialog, "get_remote_config", lambda _r: {"auto_mount": True})
        monkeypatch.setattr(remote_settings_dialog, "load_config", lambda: {"theme": "auto"})
        saved_calls: list[tuple] = []
        monkeypatch.setattr(
            remote_settings_dialog,
            "save_remote_config",
            lambda r, cfg: saved_calls.append((r, cfg)) or True,
        )

        dlg = RemoteSettingsDialog("gdrive")
        assert dlg.auto_mount_checkbox.isChecked() is True
        dlg.auto_mount_checkbox.setChecked(False)
        dlg._on_save()
        assert len(saved_calls) == 1
        assert saved_calls[0][1]["auto_mount"] is False

    def test_status_popup_pin_auto_close_error_banner_and_recent_click(self, qapp, tmp_path):
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.core.rclone_stats import StatsData
        from ducksdrive.ui.status_popup import StatusPopup

        mount_dir = tmp_path / "CloudDrives" / "gdrive"
        mount_dir.mkdir(parents=True)
        recent_file = mount_dir / "relatorio.pdf"
        recent_file.write_text("ok", encoding="utf-8")

        daemon = RcloneDaemon(mount_point=str(mount_dir), remote_name="gdrive")
        popup = StatusPopup(daemon=daemon, window_mode=False)
        popup.show()
        qapp.processEvents()

        # Pin prevents auto-close on deactivate
        popup.btn_pin.setChecked(True)
        assert popup.is_pinned is True
        assert popup._should_auto_close_on_deactivate() is False
        QApplication.sendEvent(popup, QEvent(QEvent.Type.WindowDeactivate))
        assert popup.isVisible() is True

        # Unpinned floating popup closes when deactivated
        popup.btn_pin.setChecked(False)
        assert popup.is_pinned is False
        assert popup._should_auto_close_on_deactivate() is True
        QApplication.sendEvent(popup, QEvent(QEvent.Type.WindowDeactivate))
        assert popup.isVisible() is False

        # Error banner visibility & recent file click
        popup._render_stats(
            StatsData(
                is_online=True,
                errors_count=3,
                recent_transfers=[{"name": "relatorio.pdf", "size": 2048}],
            )
        )
        assert not popup.btn_error_banner.isHidden()
        assert "3" in popup.btn_error_banner.text()

        with patch("ducksdrive.ui.status_popup.open_local_folder") as mock_open:
            popup._on_recent_item_clicked("relatorio.pdf")
            mock_open.assert_called_once_with(str(recent_file))

        # Error banner click opens LogViewerDialog pre-filtered to ERROR
        popup._open_error_logs()
        assert popup._log_viewer_dialog is not None
        assert popup._log_viewer_dialog.level_combo.currentData() == "error_only"
        popup._log_viewer_dialog.close()

        popup._render_stats(StatsData(is_online=True, errors_count=0))
        assert popup.btn_error_banner.isHidden()

    def test_tray_popup_menu_quick_cloud_actions(self, qapp, monkeypatch):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.ui import gui_tray
        from ducksdrive.ui.gui_tray import RcloneTrayIcon

        monkeypatch.setattr(gui_tray, "get_provider_web_url", lambda r: "https://drive.google.com/" if r.rstrip(":") == "gdrive" else None)
        d1 = RcloneDaemon(remote_name="gdrive")
        d1.state = "mounted"
        d1.is_running = lambda: True

        tray = RcloneTrayIcon(daemon=d1, daemons={"gdrive": d1})
        tray._sync_popup_menu_state()
        assert tray.popup_action_copy_link.isVisible() is True
        assert tray.popup_action_copy_link.isEnabled() is True
        assert tray.popup_action_open_web.isVisible() is True

        d1.is_running = lambda: False
        tray._sync_popup_menu_state()
        assert tray.popup_action_copy_link.isVisible() is False
        assert tray.popup_action_open_web.isVisible() is True

    def test_log_viewer_initial_level_and_export_diagnostic_zip(self, qapp, tmp_path, monkeypatch):
        import zipfile
        from ducksdrive.ui import log_viewer
        from ducksdrive.ui.log_viewer import LogViewerDialog, export_diagnostic_bundle

        log_dir = tmp_path / "logs"
        log_dir.mkdir(parents=True)
        app_log = log_dir / "ducksdrive.log"
        app_log.write_text(
            "2026-11-21 INFO Starting token=TOPSECRET_TOKEN_123 path=/home/secretuser/CloudDrives/gdrive\n"
            "2026-11-21 INFO Payload {\\\"access_token\\\":\\\"OAUTH_SECRET_XYZ\\\"}\n"
            "2026-11-21 ERROR Failed Authorization: Basic dXNlcjpzZWNyZXQ=\n",
            encoding="utf-8",
        )
        rclone_log = log_dir / "rclone-gdrive-1234.log"
        rclone_log.write_text("2026/11/21 ERROR : rclone failure password=my_pw\n", encoding="utf-8")
        # Add 4 newer logs for a noisy second remote and assert gdrive log is still preserved
        for i in range(4):
            other = log_dir / f"rclone-onedrive-{2000 + i}.log"
            other.write_text(f"2026/11/21 INFO : onedrive {i}\n", encoding="utf-8")
            os.utime(other, (2_000_000_000 + i, 2_000_000_000 + i))

        viewer = LogViewerDialog(initial_file=str(app_log), initial_level="error_only")
        assert viewer.level_combo.currentData() == "error_only"
        assert "Failed Authorization" in viewer.text_edit.toPlainText()
        assert "Starting token" not in viewer.text_edit.toPlainText()
        viewer.close()

        monkeypatch.setattr(log_viewer, "load_config", lambda: {"bwlimit": "off", "client_secret": "GOCSPX-abc"})
        zip_out = tmp_path / "diag.zip"
        export_diagnostic_bundle(str(zip_out), log_dir=str(log_dir), app_log_file=str(app_log))
        assert zip_out.is_file()

        with zipfile.ZipFile(zip_out, "r") as zf:
            names = set(zf.namelist())
            assert {"system_info.txt", "config_sanitized.json", "logs/ducksdrive.log", "logs/rclone-gdrive-1234.log"}.issubset(names)
            log_txt = zf.read("logs/ducksdrive.log").decode("utf-8")
            rc_txt = zf.read("logs/rclone-gdrive-1234.log").decode("utf-8")
            cfg_txt = zf.read("config_sanitized.json").decode("utf-8")
            assert "TOPSECRET_TOKEN_123" not in log_txt
            assert "OAUTH_SECRET_XYZ" not in log_txt
            assert "secretuser" not in log_txt
            assert "/home/<USER>/CloudDrives/gdrive" in log_txt
            assert "dXNlcjpzZWNyZXQ=" not in log_txt
            assert "my_pw" not in rc_txt
            assert "GOCSPX-abc" not in cfg_txt

    def test_new_remote_dialog_remote_path_and_drive_oauth(self, qapp):
        from ducksdrive.ui.new_remote_dialog import NewRemoteDialog

        dlg = NewRemoteDialog(existing_names=["existing"])
        # Google Drive optional OAuth credentials
        drive_idx = dlg.type_combo.findData("drive")
        dlg.type_combo.setCurrentIndex(drive_idx)
        dlg.name_input.setText("meu_drive")
        assert dlg.get_remote_path() == ""
        _, _, base_params = dlg.get_data()
        assert base_params == {}

        dlg.drive_client_id_input.setText("123.apps.googleusercontent.com")
        dlg.drive_client_secret_input.setText("GOCSPX-xyz")
        _, _, oauth_params = dlg.get_data()
        assert oauth_params == {"client_id": "123.apps.googleusercontent.com", "client_secret": "GOCSPX-xyz"}

        # S3 bucket path is exposed via get_remote_path without altering get_data()
        s3_idx = dlg.type_combo.findData("s3")
        dlg.type_combo.setCurrentIndex(s3_idx)
        dlg.s3_key_input.setText("ak")
        dlg.s3_secret_input.setText("sk")
        dlg.remote_path_input.setText("/prod-bucket/")
        assert dlg.get_remote_path() == "prod-bucket"
        _, _, s3_params = dlg.get_data()
        assert "remote_path" not in s3_params
        dlg.close()

    def test_remote_settings_dialog_remote_path(self, qapp, monkeypatch):
        from ducksdrive.ui import remote_settings_dialog
        from ducksdrive.ui.remote_settings_dialog import RemoteSettingsDialog

        monkeypatch.setattr(remote_settings_dialog, "get_remote_type_fast", lambda _r: "s3")
        monkeypatch.setattr(remote_settings_dialog, "get_remote_config", lambda _r: {"remote_path": "initial-bucket"})
        monkeypatch.setattr(remote_settings_dialog, "load_config", lambda: {"theme": "auto"})
        saved_calls: list[tuple] = []
        monkeypatch.setattr(
            remote_settings_dialog,
            "save_remote_config",
            lambda r, cfg: saved_calls.append((r, cfg)) or True,
        )

        dlg = RemoteSettingsDialog("my_r2")
        assert dlg.remote_path_edit.text() == "initial-bucket"
        dlg.remote_path_edit.setText("/novo-bucket/sub")
        dlg._on_save()
        assert len(saved_calls) == 1
        assert saved_calls[0][1]["remote_path"] == "novo-bucket/sub"

    def test_status_popup_quota_remote_colon_normalization(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.ui.status_popup import StatusPopup

        d = RcloneDaemon(remote_name="gdrive")
        d.is_running = lambda: True
        d.current_remote = "gdrive:"

        popup = StatusPopup(daemon=d)
        popup._quota_remote = "gdrive"
        popup._on_quota_success(1000, 250)
        assert popup._last_quota_values == (1000, 250)
        popup.close()

    def test_tray_multi_mount_sync_status_aggregation_no_flicker(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon
        from ducksdrive.core.rclone_stats import StatsData
        from ducksdrive.ui.gui_tray import RcloneTrayIcon

        d1 = RcloneDaemon(remote_name="gdrive")
        d2 = RcloneDaemon(remote_name="onedrive")
        d1.is_running = lambda: True
        d2.is_running = lambda: True

        tray = RcloneTrayIcon(daemon=d1, daemons={"gdrive": d1, "onedrive": d2})
        tray.update_stats_for_remote(
            "gdrive",
            StatsData(is_online=True, speed_mb_s=4.5, active_transfers=[{"name": "a.zip", "percentage": 50}]),
        )
        # Second remote idle poll must keep syncing header instead of resetting to connected
        tray.update_stats_for_remote("onedrive", StatsData(is_online=True))
        assert "gdrive" in tray.action_status.text()

        # Both actively transferring -> aggregated multi-cloud status without flickering single remote
        tray.update_stats_for_remote(
            "onedrive",
            StatsData(is_online=True, speed_mb_s=3.5, active_transfers=[{"name": "b.zip", "percentage": 20}]),
        )
        assert "gdrive" in tray.action_status.text()
        assert "onedrive" in tray.action_status.text()
        assert "8.00 MB/s" in tray.toolTip()

    def test_new_remote_dialog_drive_auth_modes_and_validation(self, qapp, tmp_path):
        from PySide6.QtWidgets import QMessageBox
        from ducksdrive.ui.new_remote_dialog import NewRemoteDialog, parse_oauth_token_json

        # Token parser handles plain JSON, token= prefix, and rclone authorize wrapper
        tok_plain = '{"access_token":"ya29.x","token_type":"Bearer","refresh_token":"1//y"}'
        assert parse_oauth_token_json(tok_plain) is not None
        assert parse_oauth_token_json(f"token = {tok_plain}") is not None
        wrapped = f"Paste the following into your remote machine --->\n{tok_plain}\n<---End paste"
        assert parse_oauth_token_json(wrapped) is not None
        assert parse_oauth_token_json('{"not_a_token": true}') is None

        dlg = NewRemoteDialog(existing_names=["existing"])
        drive_idx = dlg.type_combo.findData("drive")
        dlg.type_combo.setCurrentIndex(drive_idx)
        dlg.name_input.setText("meu_drive")

        # Initial Google Drive view keeps advanced options collapsed for end users
        assert dlg.btn_drive_advanced.isChecked() is False
        assert dlg.drive_advanced_panel.isVisibleTo(dlg) is False
        assert dlg.drive_client_id_input.isVisibleTo(dlg) is False
        assert dlg.btn_create.text() == tr("Conectar pelo Navegador")

        # Expanding advanced options reveals Drive auth fields
        dlg.btn_drive_advanced.setChecked(True)
        assert dlg.drive_advanced_panel.isVisibleTo(dlg) is True
        assert dlg.drive_client_id_input.isVisibleTo(dlg) is True

        # Mode 0: OAuth with custom client_id + secret updates action button live
        dlg.drive_client_id_input.setText("123.apps.googleusercontent.com")
        dlg.drive_client_secret_input.setText("GOCSPX-xyz")
        assert dlg.btn_create.text() == tr("Autorizar com meu Client ID")

        # Mode 1: Manual OAuth Token rejects invalid JSON and accepts valid wrapped JSON
        tok_idx = dlg.drive_auth_mode_combo.findData("token")
        dlg.drive_auth_mode_combo.setCurrentIndex(tok_idx)
        dlg.drive_token_input.setText("invalid-json")
        with patch.object(QMessageBox, "warning") as mock_warn:
            dlg.accept()
            assert mock_warn.called
        dlg.drive_token_input.setText(wrapped)
        _, _, tok_params = dlg.get_data()
        assert tok_params["client_id"] == "123.apps.googleusercontent.com"
        assert tok_params["client_secret"] == "GOCSPX-xyz"
        assert '"refresh_token":"1//y"' in tok_params["token"]

        # Mode 2: Service Account rejects OAuth client_secret_*.json and accepts SA JSON
        sa_idx = dlg.drive_auth_mode_combo.findData("service_account")
        dlg.drive_auth_mode_combo.setCurrentIndex(sa_idx)
        oauth_json = tmp_path / "client_secret.json"
        oauth_json.write_text('{"installed":{"client_id":"123"}}', encoding="utf-8")
        dlg.drive_sa_file_input.setText(str(oauth_json))
        with patch.object(QMessageBox, "warning") as mock_warn:
            dlg.accept()
            assert mock_warn.called
            assert "OAuth" in mock_warn.call_args.args[2]

        sa_json = tmp_path / "sa.json"
        sa_json.write_text('{"type":"service_account","project_id":"p"}', encoding="utf-8")
        dlg.drive_sa_file_input.setText(str(sa_json))
        _, _, sa_params = dlg.get_data()
        assert sa_params == {"service_account_file": str(sa_json)}

        # Switching to non-Drive provider hides all Drive auth widgets and resets button text
        onedrive_idx = dlg.type_combo.findData("onedrive")
        dlg.type_combo.setCurrentIndex(onedrive_idx)
        assert dlg.btn_create.text() == tr("Conectar pelo Navegador")
        assert dlg.btn_drive_advanced.isVisibleTo(dlg) is False
        assert dlg.drive_advanced_panel.isVisibleTo(dlg) is False
        assert dlg.drive_auth_mode_combo.isVisibleTo(dlg) is False
        assert dlg.drive_token_input.isVisibleTo(dlg) is False
        assert dlg.drive_sa_container.isVisibleTo(dlg) is False
        assert dlg.drive_auth_hint_widget.isVisibleTo(dlg) is False
        dlg.close()

    def test_new_remote_dialog_auto_suggest_and_name_normalization(self, qapp):
        from ducksdrive.ui.new_remote_dialog import NewRemoteDialog, sanitize_remote_name

        assert sanitize_remote_name("Meu Drive São Paulo:") == "Meu_Drive_Sao_Paulo"

        dlg = NewRemoteDialog(existing_names=["GoogleDrive", "OneDrive"])
        # Default provider is Drive -> unique suggested name skips existing "GoogleDrive"
        assert dlg.name_input.text() == "GoogleDrive_2"
        # Switching to OneDrive updates suggested name if user didn't customize it
        dlg.type_combo.setCurrentIndex(dlg.type_combo.findData("onedrive"))
        assert dlg.name_input.text() == "OneDrive_2"

        # Typing a friendly name with spaces & accents normalizes on get_data()
        dlg.name_input.setText("Trabalho João")
        name, rtype, _ = dlg.get_data()
        assert name == "Trabalho_Joao"
        assert rtype == "onedrive"

        # Visual separator exists without breaking findData lookup
        assert any(dlg.type_combo.itemData(i) is None for i in range(dlg.type_combo.count()))
        assert dlg.type_combo.findData("s3") >= 0

        # prefill expands advanced Drive panel cleanly
        dlg.prefill(name="MeuDrive", rtype="drive", expand_drive_advanced=True)
        assert dlg.name_input.text() == "MeuDrive"
        assert dlg.type_combo.currentData() == "drive"
        assert dlg.btn_drive_advanced.isChecked() is True
        assert dlg.drive_advanced_panel.isVisibleTo(dlg) is True
        dlg.close()

    def test_status_popup_empty_state_details_toggle_and_configured_remotes(self, qapp):
        from ducksdrive.core.rclone_stats import StatsData
        from ducksdrive.ui.status_popup import StatusPopup

        popup = StatusPopup(daemon=None, window_mode=True)
        assert popup.btn_pause.text() == tr("+ Adicionar Nuvem")
        assert popup.btn_toggle_details.isChecked() is False
        assert popup.controls_card.isVisibleTo(popup) is False
        assert popup.chart_widget.isVisibleTo(popup) is False

        # Clicking "+ Adicionar Nuvem" invokes tray's _show_new_remote_dialog
        fake_tray = MagicMock()
        popup._tray = fake_tray
        with patch("ducksdrive.core.rclone_config.list_remote_names", return_value=[]):
            popup._reconnect_from_popup()
            for _ in range(100):
                qapp.processEvents()
                if fake_tray._show_new_remote_dialog.called:
                    break
                import time
                time.sleep(0.01)
        fake_tray._show_new_remote_dialog.assert_called_once()

        # Expanding details reveals bandwidth/cache card & idle chart
        popup.btn_toggle_details.setChecked(True)
        assert popup.controls_card.isVisibleTo(popup) is True
        assert popup.chart_widget.isVisibleTo(popup) is True

        # Active transfers reveal chart automatically even when details collapsed
        popup.btn_toggle_details.setChecked(False)
        popup._render_stats(
            StatsData(is_online=True, speed_mb_s=4.0, active_transfers=[{"name": "foto.jpg", "percentage": 50}])
        )
        assert popup.chart_widget.isVisibleTo(popup) is True
        assert popup.controls_card.isVisibleTo(popup) is False

        # Configured unmounted remotes show up in remote_combo
        popup.set_configured_remotes(["gdrive", "onedrive"])
        items = [popup.remote_combo.itemData(i) for i in range(popup.remote_combo.count())]
        assert "gdrive" in items and "onedrive" in items
        assert popup.btn_pause.text() == tr("Conectar / Reconectar")
        popup.close()

    def test_tray_humanize_mount_error_and_single_instance_ipc(self, qapp, tmp_path, monkeypatch):
        from ducksdrive import main as app_main
        from ducksdrive.ui.gui_tray import RcloneTrayIcon

        assert "FUSE3" in RcloneTrayIcon._humanize_mount_error("fusermount3: exec failed")
        assert "internet" in RcloneTrayIcon._humanize_mount_error("dial tcp: no such host").lower()
        assert "403" in RcloneTrayIcon._humanize_mount_error("googleapi: Error 403: userRateLimitExceeded")

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        controller = app_main.RcloneAppController(qapp, tray_available=False, enable_ipc=True)
        try:
            with patch.object(controller, "activate_primary_window") as mock_activate:
                assert app_main._notify_running_instance() is True
                for _ in range(20):
                    qapp.processEvents()
                    if mock_activate.called:
                        break
                mock_activate.assert_called_once()
        finally:
            controller.shutdown()

    def test_retranslate_dynamic_widgets_and_context_menu_setting(self, qapp, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_settings
        from ducksdrive.i18n import set_language
        from ducksdrive.ui.gui_tray import RcloneTrayIcon
        from ducksdrive.ui.settings_dialog import SettingsDialog

        monkeypatch.setattr(rclone_settings, "CONFIG_FILE", str(tmp_path / "config.json"))
        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)
        monkeypatch.setattr(rclone_settings, "_sync_autostart", lambda _enabled: None)
        set_language("pt_BR")

        daemon = MagicMock()
        daemon.current_remote = "gdrive"
        daemon.is_running.return_value = False
        daemon.state = "stopped"
        daemon.mount_point = str(tmp_path / "gdrive")
        daemon.rc_credentials = None

        tray = RcloneTrayIcon(daemon=daemon, tray_available=False)
        try:
            tray.notify_update_available("v1.1.5", "https://example.com/release")
            tray.status_popup.set_inhibitor_active(True, pending_count=2)

            set_language("en_US")
            tray.retranslate_ui()
            assert "New version v1.1.5 available" in tray.action_update.text()
            assert "New version v1.1.5 available" in tray.popup_action_update.text()
            assert tray.status_popup.lbl_vfs_info.text() == "Disconnected"
            assert "2 file(s) saving" in tray.status_popup.lbl_inhibitor_banner.text()

            dlg = SettingsDialog(daemon=daemon)
            try:
                assert dlg.context_menu_checkbox.isChecked() is True
                dlg.context_menu_checkbox.setChecked(False)
                with patch("ducksdrive.ui.settings_dialog.QMessageBox.information"):
                    dlg._save_and_accept()
                assert dlg.context_menu_changed is True
                assert rclone_settings.load_config()["context_menu_integration"] is False
            finally:
                dlg.close()
        finally:
            set_language("pt_BR")
            tray.status_popup.close()
            tray.deleteLater()

    def test_env_diagnostics_health_banners_and_release_notes_dialog(self, qapp, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_settings
        from ducksdrive.core.rclone_stats import StatsData
        from ducksdrive.i18n import set_language
        from ducksdrive.ui import popup_widgets
        from ducksdrive.ui.gui_tray import RcloneTrayIcon
        from ducksdrive.ui.settings_dialog import SettingsDialog

        monkeypatch.setattr(rclone_settings, "CONFIG_FILE", str(tmp_path / "config.json"))
        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)
        monkeypatch.setattr(rclone_settings, "_sync_autostart", lambda _enabled: None)
        set_language("pt_BR")

        daemon = MagicMock()
        daemon.current_remote = "gdrive"
        daemon.is_running.return_value = True
        daemon.state = "mounted"
        daemon.mount_point = str(tmp_path / "gdrive")
        daemon.rc_credentials = None

        tray = RcloneTrayIcon(daemon=daemon, tray_available=False)
        try:
            tray.notify_update_available("v1.1.6", "https://example.com/v116", "- Fix A\n- Feature B")
            assert tray._latest_release_notes == "- Fix A\n- Feature B"

            with patch("PySide6.QtWidgets.QDialog.exec", return_value=0):
                with patch("PySide6.QtGui.QDesktopServices.openUrl") as mock_open:
                    assert popup_widgets.show_release_notes_dialog(None, "v1.1.6", "https://example.com/v116", "- Notes") is False
                    mock_open.assert_not_called()

            # Near-limit VFS cache banner triggers request_open_settings
            tray.status_popup.show()
            stats = StatsData(is_online=True, vfs_disk_cache_bytes=int(1.9 * 1024**3), vfs_queue_count=0)
            with patch("ducksdrive.ui.status_popup.get_remote_oauth_health", return_value=None):
                tray.status_popup._oauth_health_cache.clear()
                tray.status_popup.update_stats(stats)
            assert not tray.status_popup.btn_health_banner.isHidden()
            assert tray.status_popup._health_banner_action == "cache"
            opened_settings: list[bool] = []
            tray.status_popup.request_open_settings.disconnect()
            tray.status_popup.request_open_settings.connect(lambda: opened_settings.append(True))
            tray.status_popup.btn_health_banner.click()
            assert opened_settings == [True]

            # OAuth issue takes precedence and opens remote settings
            with patch("ducksdrive.ui.status_popup.get_remote_oauth_health", return_value="expiring_no_refresh"):
                tray.status_popup._oauth_health_cache.clear()
                tray.status_popup.update_stats(stats)
            assert tray.status_popup._health_banner_action == "oauth"
            assert "OAuth" in tray.status_popup.btn_health_banner.text()

            # SettingsDialog keeps 3 tabs and renders Environment Diagnostics group
            with patch(
                "ducksdrive.system.filemanager_integration.collect_environment_diagnostics",
                return_value=([("rclone", True, "rclone"), ("Área de transferência", False, "wl-copy")], "sudo pacman -S wl-clipboard"),
            ):
                dlg = SettingsDialog(daemon=daemon)
                try:
                    assert dlg.tabs.count() == 3
                    assert "rclone" in dlg.env_items_label.text()
                    assert dlg.env_cmd_input.text() == "sudo pacman -S wl-clipboard"
                    assert not dlg.env_hint_row.isHidden()
                finally:
                    dlg.close()
        finally:
            tray.status_popup.close()
            tray.deleteLater()
