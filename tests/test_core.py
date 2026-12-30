"""
tests/test_core.py - Core settings, daemon, config, telemetry, and resource tests for DucksDrive.
"""

import os
import shutil
import subprocess
import tempfile
from unittest.mock import MagicMock, patch

import pytest


# ============================================================================
# 1. Resources and Package Entrypoint Tests
# ============================================================================
class TestResourcesAndEntrypoint:
    def test_get_icon_path_finds_bundled_svg(self):
        from ducksdrive.resources import get_icon_path

        icon_path = get_icon_path()
        assert icon_path is not None
        assert os.path.isfile(icon_path)
        assert icon_path.replace("\\", "/").endswith("ducksdrive/assets/icon.svg")

    def test_autostart_source_checkout_fallback_points_to_package_entrypoint(self, monkeypatch):
        from ducksdrive.core import rclone_settings

        monkeypatch.delenv("FLATPAK_ID", raising=False)
        monkeypatch.delenv("APPIMAGE", raising=False)
        monkeypatch.setattr(rclone_settings, "_is_executable_file", lambda _p: False)
        monkeypatch.setattr(rclone_settings.shutil, "which", lambda _name: None)

        exec_cmd, _try_exec, icon_path = rclone_settings._resolve_autostart_command()
        assert "ducksdrive/__main__.py" in exec_cmd.replace("\\", "/")
        assert "--autostart" in exec_cmd
        assert icon_path.endswith("icon.svg")


# ============================================================================
# 2. Per-Remote and Global Settings Tests
# ============================================================================
class TestSettings:
    def test_default_config_structure(self):
        from ducksdrive.core.rclone_settings import DEFAULT_CONFIG

        assert "remotes_config" in DEFAULT_CONFIG
        assert isinstance(DEFAULT_CONFIG["remotes_config"], dict)
        assert "vfs_cache_mode" in DEFAULT_CONFIG
        assert "bwlimit" in DEFAULT_CONFIG

    def test_per_remote_config_persistence(self, monkeypatch):
        from ducksdrive.core import rclone_settings

        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg_path = os.path.join(tmp_dir, "config.json")
            monkeypatch.setattr(rclone_settings, "CONFIG_FILE", cfg_path)
            monkeypatch.setattr(rclone_settings, "CONFIG_DIR", tmp_dir)
            monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
            monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)

            # Unconfigured remote returns default
            default_cfg = rclone_settings.get_remote_config("gdrive")
            assert default_cfg["mount_path"] == ""
            assert default_cfg["read_only"] is False
            assert default_cfg["custom_flags"] == ""

            # Save custom settings
            custom = {
                "mount_path": "/mnt/custom_gdrive",
                "read_only": True,
                "custom_flags": "--drive-shared-with-me --vfs-read-chunk-size=32M",
                "bwlimit": "10M",
            }
            success = rclone_settings.save_remote_config("gdrive", custom)
            assert success is True

            # Reload and verify
            loaded = rclone_settings.get_remote_config("gdrive")
            assert loaded["mount_path"] == "/mnt/custom_gdrive"
            assert loaded["read_only"] is True
            assert "--drive-shared-with-me" in loaded["custom_flags"]

    def test_get_available_rc_port(self):
        from ducksdrive.core.rclone_settings import get_available_rc_port

        port1 = get_available_rc_port()
        assert isinstance(port1, int)
        assert 1024 < port1 < 65535

    def test_port_allocation_lifecycle(self):
        from ducksdrive.core.rclone_settings import _allocated_ports, allocate_rc_port, release_rc_port

        port = allocate_rc_port(preferred_port=5800)
        assert port in _allocated_ports
        release_rc_port(port)
        assert port not in _allocated_ports


# ============================================================================
# 3. Configuration Defaults and Migration Tests
# ============================================================================
class TestSettingsMigration:
    def test_config_defaults_merging(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_settings
        from ducksdrive.core.rclone_settings import DEFAULT_CONFIG, load_config, save_config

        cfg_file = tmp_path / "ducksdrive" / "config.json"
        monkeypatch.setattr(rclone_settings, "CONFIG_FILE", str(cfg_file))
        monkeypatch.setattr(rclone_settings, "CONFIG_DIR", str(cfg_file.parent))
        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)

        # 1. Non-existent file returns copy of default config
        loaded = load_config()
        for k, v in DEFAULT_CONFIG.items():
            assert loaded[k] == v

        # 2. Save custom setting; missing default keys are preserved upon reload
        partial_config = {"bwlimit": "15M", "custom_user_key": "duck_power"}
        assert save_config(partial_config) is True

        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)

        reloaded = load_config()
        assert reloaded["bwlimit"] == "15M"
        assert reloaded["custom_user_key"] == "duck_power"
        # Verify defaults were kept
        assert reloaded["vfs_cache_mode"] == DEFAULT_CONFIG["vfs_cache_mode"]
        assert reloaded["transfers"] == DEFAULT_CONFIG["transfers"]


# ============================================================================
# 4. Multi-Daemon Isolation Tests
# ============================================================================
class TestRcloneDaemonMultiMount:
    def test_daemon_distinct_ports_and_mounts(self):
        from ducksdrive.core.rclone_daemon import RcloneDaemon

        d1 = RcloneDaemon(remote_name="gdrive")
        d2 = RcloneDaemon(remote_name="onedrive")

        assert d1.current_remote == "gdrive"
        assert d2.current_remote == "onedrive"
        assert d1.mount_point != d2.mount_point
        assert "gdrive" in d1.mount_point
        assert "onedrive" in d2.mount_point

        # Separate ports
        assert d1.rc_port != d2.rc_port

        # Clean teardown
        d1._proc = None
        d2._proc = None

    def test_daemon_custom_mount_path_from_config(self, monkeypatch):
        from ducksdrive.core import rclone_daemon
        from ducksdrive.core.rclone_daemon import RcloneDaemon

        custom_path = "/tmp/test_custom_mount_ducksdrive"
        monkeypatch.setattr(
            rclone_daemon,
            "get_remote_config",
            lambda r: {"mount_path": custom_path, "read_only": False, "custom_flags": ""},
        )

        d = RcloneDaemon(remote_name="myremote")
        assert d.mount_point == custom_path

    def test_daemon_extra_flags_and_read_only(self, monkeypatch):
        from ducksdrive.core import rclone_daemon

        monkeypatch.setattr(
            rclone_daemon,
            "get_remote_config",
            lambda r: {
                "mount_path": "",
                "read_only": True,
                "custom_flags": "--drive-shared-with-me --fast-list",
                "bwlimit": "5M",
            },
        )

        cfg = rclone_daemon.get_remote_config("gdrive")
        assert cfg["read_only"] is True
        assert "--drive-shared-with-me" in cfg["custom_flags"]


# ============================================================================
# 5. Password and Secret Masking Tests
# ============================================================================
class TestPasswordMasking:
    def test_mask_command_sensitive_arguments(self):
        from ducksdrive.core.rclone_config import mask_command

        cmd1 = ["rclone", "config", "create", "drive", "drive", "client_secret", "MY_SUPER_SECRET_TOKEN_12345"]
        masked1 = mask_command(cmd1)
        assert "MY_SUPER_SECRET_TOKEN_12345" not in masked1
        assert "******" in masked1
        assert "rclone config create drive drive client_secret ******" == masked1

        cmd2 = ["rclone", "mount", "remote:", "/path", "--rc-pass", "secretpassword"]
        masked2 = mask_command(cmd2)
        assert "secretpassword" not in masked2
        assert "--rc-pass ******" in masked2

        cmd3 = ["rclone", "config", "create", "s3", "s3", "secret_access_key=MY_S3_KEY_ABCD"]
        masked3 = mask_command(cmd3)
        assert "MY_S3_KEY_ABCD" not in masked3
        assert "secret_access_key=******" in masked3

        cmd4 = ["rclone", "config", "create", "mega", "mega", "pass", "megapass123"]
        masked4 = mask_command(cmd4)
        assert "megapass123" not in masked4
        assert "pass ******" in masked4

    def test_mask_command_preserves_non_sensitive(self):
        from ducksdrive.core.rclone_config import mask_command

        cmd = ["rclone", "mount", "gdrive:", "/home/user/CloudDrives/gdrive", "--vfs-cache-mode", "full", "--transfers", "4"]
        masked = mask_command(cmd)
        assert masked == " ".join(cmd)


# ============================================================================
# 6. Rclone Stats Telemetry Parsing Tests
# ============================================================================
class TestRcloneStatsTelemetry:
    def test_format_bytes(self):
        from ducksdrive.core.rclone_stats import format_bytes

        assert format_bytes(-5) == "0 B"
        assert format_bytes(0) == "0 B"
        assert format_bytes(500) == "500 B"
        assert format_bytes(1024) == "1.00 KB"
        assert format_bytes(1024 * 1024) == "1.00 MB"
        assert format_bytes(15 * 1024 * 1024) == "15.00 MB"
        assert format_bytes(2 * 1024 * 1024 * 1024) == "2.00 GB"
        assert format_bytes(3 * 1024 * 1024 * 1024 * 1024) == "3.00 TB"

    def test_format_eta(self):
        from ducksdrive.core.rclone_stats import format_eta

        assert format_eta(None) == "--:--:--"
        assert format_eta(-10) == "--:--:--"
        assert format_eta(0) == "00:00:00"
        assert format_eta(45) == "00:00:45"
        assert format_eta(125) == "00:02:05"
        assert format_eta(3661) == "01:01:01"

    def test_stats_data_has_active_transfers_property(self):
        from ducksdrive.core.rclone_stats import StatsData

        # Online with active transfer
        s1 = StatsData(is_online=True, active_transfers=[{"name": "file.iso"}])
        assert s1.has_active_transfers is True

        # Online with pending VFS queue
        s2 = StatsData(is_online=True, active_transfers=[], vfs_queue_count=5)
        assert s2.has_active_transfers is True

        # Offline with queued items (should not report active transfers)
        s3 = StatsData(is_online=False, active_transfers=[{"name": "file.iso"}])
        assert s3.has_active_transfers is False

        # Online idle
        s4 = StatsData(is_online=True, active_transfers=[], vfs_queue_count=0)
        assert s4.has_active_transfers is False


# ============================================================================
# 7. RC Unix Domain Socket and Session Auth Tests
# ============================================================================
class TestRCUnixSocketAndAuth:
    def test_rc_credentials_unix_socket_generation(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_daemon

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        creds = rclone_daemon.generate_rc_credentials(remote_name="gdrive:", use_unix_socket=True)
        assert creds.is_unix_socket is True
        assert creds.socket_path is not None
        assert creds.socket_path.endswith("rc-gdrive.sock")
        assert creds.user.startswith("rc_user_")
        assert len(creds.password) >= 20
        assert creds.url == "http://localhost"
        assert creds.auth_header.startswith("Basic ")

    def test_rc_credentials_tcp_fallback(self):
        from ducksdrive.core import rclone_daemon

        creds = rclone_daemon.generate_rc_credentials(host="127.0.0.1", port=5580, use_unix_socket=False)
        assert creds.is_unix_socket is False
        assert creds.socket_path is None
        assert creds.url == "http://127.0.0.1:5580"

    def test_rc_request_routing_mock(self):
        from ducksdrive.core.rclone_daemon import RCCredentials
        from ducksdrive.core.rclone_stats import rc_request

        tcp_creds = RCCredentials(user="user", password="pwd", host="127.0.0.1", port=5572)
        with patch("urllib.request.urlopen") as mock_url:
            mock_resp = MagicMock()
            mock_resp.status = 200
            mock_resp.read.return_value = b'{"result": "ok"}'
            mock_url.return_value.__enter__.return_value = mock_resp
            status, data = rc_request(tcp_creds, "/core/version")
            assert status == 200
            assert data == {"result": "ok"}

    def test_teardown_cleans_unix_socket(self, tmp_path):
        from ducksdrive.core.rclone_daemon import RCCredentials, _teardown_mount

        sock_file = tmp_path / "rc-test.sock"
        sock_file.touch()
        assert sock_file.exists()

        creds = RCCredentials(user="u", password="p", socket_path=str(sock_file))
        mock_proc = MagicMock()
        mock_proc.poll.return_value = 0
        mock_proc.wait.return_value = 0

        _teardown_mount(mock_proc, str(tmp_path / "mount"), creds=creds)
        assert not sock_file.exists()


# ============================================================================
# 8. Dynamic Bandwidth and VFS RC Controls Tests
# ============================================================================
class TestDynamicBandwidthAndVFSControls:
    def test_set_rc_bwlimit(self):
        from ducksdrive.core import rclone_stats
        from ducksdrive.core.rclone_daemon import RCCredentials

        creds = RCCredentials(user="u", password="p", host="127.0.0.1", port=5572)
        with patch.object(rclone_stats, "rc_request", return_value=(200, {})) as mock_rc:
            assert rclone_stats.set_rc_bwlimit(creds, "10M") is True
            mock_rc.assert_called_with(creds, "/core/bwlimit", {"rate": "10M"}, timeout=5.0)

    def test_rc_vfs_forget(self):
        from ducksdrive.core import rclone_stats
        from ducksdrive.core.rclone_daemon import RCCredentials

        creds = RCCredentials(user="u", password="p", host="127.0.0.1", port=5572)
        with patch.object(rclone_stats, "rc_request", return_value=(200, {})) as mock_rc:
            assert rclone_stats.rc_vfs_forget(creds) is True
            mock_rc.assert_called_with(creds, "/vfs/forget", timeout=5.0)


# ============================================================================
# 9. Core Regressions & Performance Tests
# ============================================================================
class TestCoreRegressions:
    def test_clean_env_injects_rclone_password_command(self, monkeypatch):
        from ducksdrive.core import rclone_config, rclone_settings
        from ducksdrive.system import keyring_manager

        monkeypatch.setattr(rclone_settings, "load_config", lambda: {"use_system_keyring": True})
        monkeypatch.setattr(keyring_manager, "is_keyring_available", lambda: True)
        monkeypatch.setattr(keyring_manager, "get_password_command", lambda: "secret-tool lookup service ducksdrive user rclone")

        env = rclone_config.get_clean_env()
        assert env.get("RCLONE_PASSWORD_COMMAND") == "secret-tool lookup service ducksdrive user rclone"

        monkeypatch.setattr(rclone_settings, "load_config", lambda: {"use_system_keyring": False})
        env_off = rclone_config.get_clean_env()
        assert "RCLONE_PASSWORD_COMMAND" not in env_off

    def test_fast_remote_names_from_conf_and_encrypted_fallback(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_config

        conf = tmp_path / "rclone.conf"
        conf.write_text("[onedrive]\ntype = onedrive\n\n[gdrive]\ntype = drive\n", encoding="utf-8")
        monkeypatch.setenv("RCLONE_CONFIG", str(conf))
        monkeypatch.setattr(rclone_config, "_REMOTE_NAMES_CACHE", None)

        with patch("ducksdrive.core.rclone_config.list_remotes") as mock_list:
            names = rclone_config.list_remote_names()
            assert names == ["gdrive", "onedrive"]
            mock_list.assert_not_called()

        # Encrypted rclone.conf must fall back to list_remotes()
        enc_conf = tmp_path / "rclone_enc.conf"
        enc_conf.write_text("# Encrypted rclone configuration File\nRCLONE_ENCRYPT_V0:\nabc123\n", encoding="utf-8")
        monkeypatch.setenv("RCLONE_CONFIG", str(enc_conf))
        monkeypatch.setattr(rclone_config, "_REMOTE_NAMES_CACHE", None)

        with patch("ducksdrive.core.rclone_config.list_remotes", return_value={"vault": {"type": "drive"}}) as mock_list:
            names = rclone_config.list_remote_names()
            assert names == ["vault"]
            mock_list.assert_called_once()

    def test_daemon_is_running_false_during_starting_and_unmounting(self, qapp):
        from ducksdrive.core.rclone_daemon import RcloneDaemon

        d = RcloneDaemon(remote_name="gdrive")
        d.process = MagicMock()
        d.process.poll.return_value = None

        d.state = "starting"
        assert d.is_running() is False
        assert d.is_process_alive() is True

        d.state = "mounted"
        assert d.is_running() is True

        d.state = "unmounting"
        assert d.is_running() is False
        assert d.is_process_alive() is True

    def test_autostart_desktop_entry_format_and_flags(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_settings

        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        monkeypatch.delenv("FLATPAK_ID", raising=False)
        monkeypatch.delenv("APPIMAGE", raising=False)
        fake_bin = tmp_path / "bin" / "ducksdrive"
        fake_bin.parent.mkdir(parents=True)
        fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        fake_bin.chmod(0o755)
        monkeypatch.setenv("XDG_BIN_HOME", str(fake_bin.parent))

        rclone_settings._sync_autostart(True)
        desktop = tmp_path / "cfg" / "autostart" / "ducksdrive.desktop"
        assert desktop.exists()
        text = desktop.read_text(encoding="utf-8")
        assert f"TryExec={fake_bin}" in text
        assert f"Exec={fake_bin} --autostart" in text
        assert 'Exec="' not in text
        assert "StartupNotify=false" in text
        assert "Hidden=false" in text
        assert "X-GNOME-Autostart-enabled=true" in text

        rclone_settings._sync_autostart(False)
        assert not desktop.exists()

    def test_load_config_returns_deep_copy_without_mutating_defaults(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_settings

        cfg_file = tmp_path / "config.json"
        monkeypatch.setattr(rclone_settings, "CONFIG_FILE", str(cfg_file))
        monkeypatch.setattr(rclone_settings, "CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)

        c1 = rclone_settings.load_config()
        c1["remotes_config"]["ghost"] = {"read_only": True}
        assert "ghost" not in rclone_settings.DEFAULT_CONFIG["remotes_config"]
        c2 = rclone_settings.load_config()
        assert "ghost" not in c2["remotes_config"]

    def test_supports_vfs_read_chunk_streams_version_detection(self, monkeypatch):
        from ducksdrive.core import rclone_config

        monkeypatch.setattr(rclone_config, "_VFS_CHUNK_STREAMS_SUPPORT_CACHE", None)
        monkeypatch.setattr(rclone_config, "_RCLONE_VERSION_CACHE", None)
        fake_res = MagicMock()
        fake_res.returncode = 0
        fake_res.stdout = "rclone v1.76.0\n- os/version: cachyos\n"
        with patch("ducksdrive.core.rclone_config.subprocess.run", return_value=fake_res):
            assert rclone_config.supports_vfs_read_chunk_streams("/usr/bin/rclone") is True

        monkeypatch.setattr(rclone_config, "_VFS_CHUNK_STREAMS_SUPPORT_CACHE", None)
        monkeypatch.setattr(rclone_config, "_RCLONE_VERSION_CACHE", None)
        fake_old = MagicMock()
        fake_old.returncode = 0
        fake_old.stdout = "rclone v1.62.2\n"
        with patch("ducksdrive.core.rclone_config.subprocess.run", return_value=fake_old):
            assert rclone_config.supports_vfs_read_chunk_streams("/usr/bin/rclone") is False

    def test_drive_client_credentials_read_and_update(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_config

        conf = tmp_path / "rclone.conf"
        conf.write_text(
            "[drive]\ntype = drive\nclient_id = my_id_123.apps.googleusercontent.com\nclient_secret = GOCSPX-secret999\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("RCLONE_CONFIG", str(conf))
        cid, csec = rclone_config.get_drive_client_credentials("drive:")
        assert cid == "my_id_123.apps.googleusercontent.com"
        assert csec == "GOCSPX-secret999"
        assert rclone_config.has_custom_drive_client_id("drive") is True

        fake_upd = MagicMock()
        fake_upd.returncode = 0
        fake_upd.stdout = ""
        fake_upd.stderr = ""
        with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_config.subprocess.run", return_value=fake_upd) as mock_run:
                ok, _ = rclone_config.update_drive_client_credentials("drive", "new_id", "new_secret")
                assert ok is True
                called_cmd = mock_run.call_args.args[0]
                assert "client_id" in called_cmd
                assert "new_id" in called_cmd


# ============================================================================
# 10. Multi-Mount Auto-Mount, Per-Remote Log Rotation, Crash Reconnect & Links
# ============================================================================
class TestReliabilityAndProviders:
    def test_per_remote_log_rotation_keeps_files_per_remote(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_daemon

        monkeypatch.setattr(rclone_daemon, "LOG_DIR", str(tmp_path))
        base_time = 1_700_000_000.0
        for idx in range(7):
            p1 = tmp_path / f"rclone-gdrive-{1000 + idx}.log"
            p1.write_text(f"gdrive {idx}\n", encoding="utf-8")
            os.utime(p1, (base_time + idx, base_time + idx))

            p2 = tmp_path / f"rclone-my-nas-work-{1000 + idx}.log"
            p2.write_text(f"nas {idx}\n", encoding="utf-8")
            os.utime(p2, (base_time + 100 + idx, base_time + 100 + idx))

        rclone_daemon.prune_old_logs(keep=5)
        remaining_gd = sorted(p.name for p in tmp_path.glob("rclone-gdrive-*.log"))
        remaining_nas = sorted(p.name for p in tmp_path.glob("rclone-my-nas-work-*.log"))
        assert len(remaining_gd) == 5
        assert len(remaining_nas) == 5
        assert "rclone-gdrive-1000.log" not in remaining_gd
        assert "rclone-gdrive-1006.log" in remaining_gd
        assert "rclone-my-nas-work-1000.log" not in remaining_nas
        assert "rclone-my-nas-work-1006.log" in remaining_nas

    def test_get_auto_mount_remotes_priority(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_settings

        cfg_file = tmp_path / "config.json"
        monkeypatch.setattr(rclone_settings, "CONFIG_FILE", str(cfg_file))
        monkeypatch.setattr(rclone_settings, "CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)

        # 1. Explicit auto_mount flags win
        rclone_settings.save_config({
            "last_remote": "onedrive",
            "last_active_remotes": ["onedrive"],
            "remotes_config": {
                "gdrive": {"auto_mount": True},
                "s3": {"auto_mount": True},
                "deleted_cloud": {"auto_mount": True},
            },
        })
        assert rclone_settings.get_auto_mount_remotes(["gdrive", "onedrive", "s3"]) == ["gdrive", "s3"]

        # 2. Without explicit flags, restores last_active_remotes
        rclone_settings.save_config({
            "last_remote": "s3",
            "last_active_remotes": ["onedrive", "s3", "missing"],
            "remotes_config": {},
        })
        assert rclone_settings.get_auto_mount_remotes(["gdrive", "onedrive", "s3"]) == ["onedrive", "s3"]

        # 3. Fallback to last_remote or first available
        rclone_settings.save_config({"last_remote": "s3", "last_active_remotes": [], "remotes_config": {}})
        assert rclone_settings.get_auto_mount_remotes(["gdrive", "s3"]) == ["s3"]
        assert rclone_settings.get_auto_mount_remotes(["gdrive", "onedrive"]) == ["gdrive"]

    def test_crash_auto_reconnect_backoff_and_user_stop_suppression(self, qapp, monkeypatch):
        from ducksdrive.core import rclone_daemon, rclone_settings

        assert [rclone_daemon.compute_reconnect_backoff_ms(i) for i in range(1, 7)] == [
            3000,
            6000,
            12000,
            24000,
            30000,
            30000,
        ]

        monkeypatch.setattr(rclone_settings, "load_config", lambda: {"auto_reconnect": True})
        d = rclone_daemon.RcloneDaemon(remote_name="gdrive")
        d.state = "mounted"
        d.current_remote = "gdrive"
        d.process = MagicMock()
        d.process.poll.return_value = 1
        d.process.returncode = 1

        scheduled: list[int] = []
        monkeypatch.setattr(d, "_schedule_retry", lambda ms, _cb: scheduled.append(ms))
        monkeypatch.setattr(d, "stop_async", lambda on_done=None, user_initiated=True: d._set_state("stopped"))

        d._check_process_health()
        assert d._crash_reconnect_attempts == 1
        assert scheduled == [3000]

        # Explicit user stop suppresses auto-reconnect and clears _last_mount_params
        d._last_mount_params = ("gdrive", None, False)
        d.stop()
        assert d._user_stopped is True
        assert d._crash_reconnect_attempts == 0
        assert d._last_mount_params is None

    def test_new_providers_masking_web_urls_and_public_link(self, monkeypatch):
        from ducksdrive.core import rclone_config

        types = {item["type"] for item in rclone_config.SUPPORTED_REMOTE_TYPES}
        assert {"crypt", "smb", "b2", "protondrive", "s3"}.issubset(types)

        masked = rclone_config.mask_command([
            "rclone",
            "config",
            "create",
            "--",
            "vault",
            "crypt",
            "password",
            "supersecret",
            "password2",
            "mysalt",
            "key",
            "b2key",
        ])
        assert "supersecret" not in masked
        assert "mysalt" not in masked
        assert "b2key" not in masked
        assert masked.count("******") == 3

        monkeypatch.setattr(
            rclone_config,
            "get_remote_type_fast",
            lambda r: {"gdrive": "drive", "proton": "protondrive", "vault": "crypt"}.get(r.rstrip(":")),
        )
        assert rclone_config.get_provider_web_url("gdrive") == "https://drive.google.com/"
        assert rclone_config.get_provider_web_url("proton") == "https://drive.proton.me/"
        assert rclone_config.get_provider_web_url("vault") is None

        fake_ok = MagicMock(returncode=0, stdout="https://drive.google.com/file/d/abc/view\n", stderr="")
        with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_config.subprocess.run", return_value=fake_ok) as mock_run:
                ok, url = rclone_config.create_public_link("gdrive:", "/Docs/file.pdf")
                assert ok is True
                assert url == "https://drive.google.com/file/d/abc/view"
                assert mock_run.call_args.args[0] == ["/usr/bin/rclone", "link", "gdrive:Docs/file.pdf"]

    def test_crypt_remote_creation_obscures_password_and_salt_via_stdin(self, qapp, monkeypatch):
        from ducksdrive.core.rclone_config import RemoteCreationThread

        thread = RemoteCreationThread(
            "meu_cofre",
            "crypt",
            extra_params={"remote": "gdrive:Cofre", "password": "pw1", "password2": "pw2"},
        )
        monkeypatch.setattr(thread, "_obscure_password_via_stdin", lambda _bin, val: f"obs_{val}")

        fake_proc = MagicMock()
        fake_proc.stdout = None
        fake_proc.poll.return_value = 0
        fake_proc.returncode = 0

        with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_config.subprocess.Popen", return_value=fake_proc) as mock_popen:
                thread.run()
                cmd = mock_popen.call_args.args[0]
                assert "--no-obscure" in cmd
                assert "obs_pw1" in cmd
                assert "obs_pw2" in cmd

    def test_remote_path_mounting_link_and_url_flag_masking(self, qapp, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_config, rclone_daemon, rclone_settings

        cfg_file = tmp_path / "config.json"
        monkeypatch.setattr(rclone_settings, "CONFIG_FILE", str(cfg_file))
        monkeypatch.setattr(rclone_settings, "CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)
        rclone_settings.save_remote_config("my_r2", {"remote_path": "/prod-bucket/"})

        fake_ok = MagicMock(returncode=0, stdout="https://example.com/share\n", stderr="")
        with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_config.subprocess.run", return_value=fake_ok) as mock_run:
                ok, url = rclone_config.create_public_link("my_r2", "docs/report.pdf")
                assert ok is True
                assert url == "https://example.com/share"
                assert mock_run.call_args.args[0] == [
                    "/usr/bin/rclone",
                    "link",
                    "my_r2:prod-bucket/docs/report.pdf",
                ]

        masked = rclone_config.mask_command([
            "rclone",
            "mount",
            "https://alice:hunter2@nextcloud.local/dav",
            "--s3-secret-access-key",
            "s3_top_secret",
            "--crypt-password=crypt_pw",
            "--vfs-cache-mode",
            "full",
        ])
        assert "hunter2" not in masked
        assert "s3_top_secret" not in masked
        assert "crypt_pw" not in masked
        assert "https://alice:******@nextcloud.local/dav" in masked
        assert "--s3-secret-access-key ******" in masked
        assert "--crypt-password=******" in masked
        assert "--vfs-cache-mode full" in masked

        # Verify daemon formatted_remote picks up remote_path
        d = rclone_daemon.RcloneDaemon(remote_name="my_r2")
        monkeypatch.setattr(rclone_daemon, "is_path_mounted", lambda _p: False)
        monkeypatch.setattr(rclone_daemon, "get_remote_type_fast", lambda _r: "s3")
        monkeypatch.setattr(rclone_daemon, "supports_vfs_read_chunk_streams", lambda _b: True)
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        monkeypatch.setattr(rclone_daemon, "LOG_DIR", str(tmp_path))
        with patch("ducksdrive.core.rclone_daemon.shutil.which", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_daemon.subprocess.Popen", return_value=fake_proc) as mock_popen:
                d.start("my_r2", startup_timeout=1.0)
                cmd = mock_popen.call_args.args[0]
                assert "my_r2:prod-bucket" in cmd
                if d._startup_timer is not None:
                    d._startup_timer.stop()
                d.process = None

    def test_throttled_detection_ignores_finalizing_at_99_percent(self, monkeypatch):
        from ducksdrive.core import rclone_stats

        poller = rclone_stats.RcloneStatsPoller(
            rclone_stats.RCCredentials(user="u", password="p"),
            poll_interval=0.05,
        )
        emitted: list[rclone_stats.StatsData] = []
        poller.stats_updated.connect(emitted.append)

        tick = {"n": 0}

        def fake_fetch(_creds, timeout=2.5):
            tick["n"] += 1
            if tick["n"] <= 3:
                return rclone_stats.StatsData(
                    is_online=True,
                    speed_bytes_per_sec=0.0,
                    active_transfers=[{"name": "big.iso", "percentage": 100}],
                )
            if tick["n"] <= 6:
                return rclone_stats.StatsData(
                    is_online=True,
                    speed_bytes_per_sec=0.0,
                    active_transfers=[{"name": "mid.iso", "percentage": 45}],
                )
            poller._running = False
            return rclone_stats.StatsData(is_online=True, speed_bytes_per_sec=0.0, active_transfers=[])

        monkeypatch.setattr(rclone_stats, "fetch_rclone_stats", fake_fetch)
        monkeypatch.setattr(rclone_stats, "fetch_vfs_stats", lambda _c, timeout=2.0: {})
        monkeypatch.setattr(rclone_stats, "rc_request", lambda _c, _ep, timeout=2.0: (200, {"queue": []}))
        monkeypatch.setattr(rclone_stats, "fetch_rclone_transferred", lambda _c, timeout=2.0: [])
        poller.run()

        # First 3 ticks (100% finalizing) must NOT mark is_throttled
        assert all(st.is_throttled is False for st in emitted[:3])
        # Tick 6 (3rd tick at 45% with 0 B/s) MUST mark is_throttled=True
        assert emitted[5].is_throttled is True


# ============================================================================
# 11. Google Drive OAuth Modes, Direct Auth, Rollback & Reconnect Tests
# ============================================================================
class TestDriveOAuthAndDirectAuth:
    def test_remote_creation_drive_oauth_and_direct_auth_modes(self, qapp, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_config

        conf = tmp_path / "rclone.conf"
        conf.write_text("", encoding="utf-8")
        monkeypatch.setenv("RCLONE_CONFIG", str(conf))
        monkeypatch.setattr(rclone_config, "_REMOTE_NAMES_CACHE", None)
        monkeypatch.setattr(rclone_config, "_REMOTE_TYPES_CACHE", {})

        # 1) OAuth mode with custom client_id + client_secret
        t_oauth = rclone_config.RemoteCreationThread(
            "gd_oauth",
            "drive",
            extra_params={"client_id": "cid.apps.googleusercontent.com", "client_secret": "GOCSPX-secret"},
        )
        fake_proc = MagicMock()
        fake_proc.stdout = None
        fake_proc.poll.return_value = 0
        fake_proc.returncode = 0
        with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_config.subprocess.Popen", return_value=fake_proc) as mock_popen:
                t_oauth.run()
                cmd = mock_popen.call_args.args[0]
                assert "--no-output" in cmd
                assert "config_is_local" in cmd
                assert "true" in cmd
                assert "scope" in cmd
                assert "drive" in cmd
                assert "client_id" in cmd
                assert "client_secret" in cmd
        assert (tmp_path / "rclone.conf.bak").exists()

        # 2) Direct token mode skips config_is_local and filters secret output lines
        tok_json = '{"access_token":"ya29.test","token_type":"Bearer","refresh_token":"1//test","expiry":"2030-01-01T00:00:00Z"}'
        t_tok = rclone_config.RemoteCreationThread(
            "gd_tok",
            "drive",
            extra_params={"client_id": "cid", "client_secret": "csec", "token": tok_json},
        )
        r_fd, w_fd = os.pipe()
        os.write(w_fd, b'token = {"access_token":"secret"}\nclient_secret = csec\nNOTICE: ok\n')
        os.close(w_fd)
        fake_proc2 = MagicMock()
        fake_proc2.stdout = os.fdopen(r_fd, "rb")
        fake_proc2.poll.return_value = 0
        fake_proc2.returncode = 0
        emitted_lines: list[str] = []
        t_tok.output_line.connect(emitted_lines.append)
        with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_config.subprocess.Popen", return_value=fake_proc2) as mock_popen2:
                t_tok.run()
                cmd2 = mock_popen2.call_args.args[0]
                assert "--no-output" in cmd2
                assert "config_is_local" not in cmd2
                assert "scope" in cmd2
                assert "token" in cmd2
        assert emitted_lines == ["NOTICE: ok"]

        # 3) Service account mode skips config_is_local and passes scope + service_account_file
        t_sa = rclone_config.RemoteCreationThread(
            "gd_sa",
            "drive",
            extra_params={"service_account_file": "/tmp/sa.json"},
        )
        fake_proc3 = MagicMock()
        fake_proc3.stdout = None
        fake_proc3.poll.return_value = 0
        fake_proc3.returncode = 0
        with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_config.subprocess.Popen", return_value=fake_proc3) as mock_popen3:
                t_sa.run()
                cmd3 = mock_popen3.call_args.args[0]
                assert "--no-output" in cmd3
                assert "config_is_local" not in cmd3
                assert "scope" in cmd3
                assert "service_account_file" in cmd3

    @pytest.mark.skipif(not shutil.which("rclone"), reason="rclone binary not installed")
    def test_real_rclone_drive_creation_parity_and_rollback(self, qapp, tmp_path, monkeypatch):
        import threading
        import urllib.error
        import urllib.request
        from ducksdrive.core import rclone_config, rclone_daemon, rclone_settings

        conf = tmp_path / "rclone.conf"
        monkeypatch.setenv("RCLONE_CONFIG", str(conf))
        monkeypatch.setattr(rclone_config, "_REMOTE_NAMES_CACHE", None)
        monkeypatch.setattr(rclone_config, "_REMOTE_TYPES_CACHE", {})

        cfg_file = tmp_path / "config.json"
        monkeypatch.setattr(rclone_settings, "CONFIG_FILE", str(cfg_file))
        monkeypatch.setattr(rclone_settings, "CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(rclone_settings, "_CONFIG_CACHE", None)
        monkeypatch.setattr(rclone_settings, "_CONFIG_MTIME", None)

        # 1) Create Drive with custom Client ID + Secret + Manual Token (no browser)
        tok_json = '{"access_token":"ya29.fake","token_type":"Bearer","refresh_token":"1//fake","expiry":"2030-01-01T00:00:00Z"}'
        t1 = rclone_config.RemoteCreationThread(
            "my_drive",
            "drive",
            extra_params={
                "client_id": "12345-fake.apps.googleusercontent.com",
                "client_secret": "GOCSPX-fake",
                "token": tok_json,
            },
            timeout=20,
        )
        results1: list[tuple[bool, str]] = []
        t1.finished_creation.connect(lambda ok, msg: results1.append((ok, msg)))
        t1.run()
        assert results1 and results1[0][0] is True

        conf_text = conf.read_text(encoding="utf-8")
        assert "[my_drive]" in conf_text
        assert "type = drive" in conf_text
        assert "scope = drive" in conf_text
        assert rclone_config.has_custom_drive_client_id("my_drive") is True
        assert rclone_config.get_drive_client_credentials("my_drive") == (
            "12345-fake.apps.googleusercontent.com",
            "GOCSPX-fake",
        )
        list_res = subprocess.run(
            ["rclone", "listremotes"],
            capture_output=True,
            text=True,
            env=rclone_config.get_clean_env(include_keyring=False),
            timeout=5,
        )
        assert "my_drive:" in list_res.stdout.splitlines()

        # Verify daemon mount command picks fast pacer for custom client_id
        d = rclone_daemon.RcloneDaemon(remote_name="my_drive")
        monkeypatch.setattr(rclone_daemon, "is_path_mounted", lambda _p: False)
        monkeypatch.setattr(rclone_daemon, "supports_vfs_read_chunk_streams", lambda _b: True)
        monkeypatch.setattr(rclone_daemon, "LOG_DIR", str(tmp_path))
        fake_mount = MagicMock()
        fake_mount.poll.return_value = None
        with patch("ducksdrive.core.rclone_daemon.subprocess.Popen", return_value=fake_mount) as mock_mount:
            d.start("my_drive", startup_timeout=1.0)
            mount_cmd = mock_mount.call_args.args[0]
            assert "--drive-pacer-min-sleep" in mount_cmd
            assert "10ms" in mount_cmd
            assert "200" in mount_cmd
            assert "64M" in mount_cmd
            if d._startup_timer is not None:
                d._startup_timer.stop()
            d.process = None

        # 2) Create Drive with Service Account JSON (no browser)
        sa_file = tmp_path / "sa.json"
        sa_file.write_text('{"type":"service_account","project_id":"demo"}', encoding="utf-8")
        t2 = rclone_config.RemoteCreationThread(
            "sa_drive",
            "drive",
            extra_params={"service_account_file": str(sa_file)},
            timeout=20,
        )
        results2: list[tuple[bool, str]] = []
        t2.finished_creation.connect(lambda ok, msg: results2.append((ok, msg)))
        t2.run()
        assert results2 and results2[0][0] is True
        assert "[sa_drive]" in conf.read_text(encoding="utf-8")
        assert rclone_config.get_remote_type_fast("sa_drive") == "drive"

        # 3) Simulate OAuth 403 access_denied callback -> partial remote rolled back + actionable hint
        monkeypatch.setenv("BROWSER", "/bin/true")
        t3 = rclone_config.RemoteCreationThread(
            "broken_drive",
            "drive",
            extra_params={
                "client_id": "12345-fake.apps.googleusercontent.com",
                "client_secret": "GOCSPX-fake",
            },
            timeout=15,
        )
        results3: list[tuple[bool, str]] = []
        t3.finished_creation.connect(lambda ok, msg: results3.append((ok, msg)))

        denied_threads: list[threading.Thread] = []

        def _hit_denied(url_to_hit: str) -> None:
            try:
                urllib.request.urlopen(url_to_hit, timeout=3).read()
            except urllib.error.HTTPError:
                pass

        def _send_denied(line: str) -> None:
            if "http://127.0.0.1:" in line and "state=" in line:
                url = line.split("http://", 1)[1].strip()
                base, query = ("http://" + url).split("/auth?", 1)
                denied_url = f"{base}/?error=access_denied&{query}"
                th = threading.Thread(target=_hit_denied, args=(denied_url,), daemon=True)
                denied_threads.append(th)
                th.start()

        t3.output_line.connect(_send_denied)
        t3.run()
        for th in denied_threads:
            th.join(timeout=2)
        assert results3 and results3[0][0] is False
        assert "403" in results3[0][1]
        assert "Usuários de teste" in results3[0][1]
        assert "[broken_drive]" not in conf.read_text(encoding="utf-8")

    def test_reconnect_remote_uses_auto_confirm_and_connection_oauth_detection(self):
        from ducksdrive.core import rclone_config

        fake_ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
            with patch("ducksdrive.core.rclone_config.subprocess.run", return_value=fake_ok) as mock_run:
                rc, _ = rclone_config.reconnect_remote("gdrive:")
                assert rc == 0
                assert mock_run.call_args.args[0] == [
                    "/usr/bin/rclone",
                    "config",
                    "reconnect",
                    "gdrive:",
                    "--auto-confirm",
                ]
                assert mock_run.call_args.kwargs["stdin"] is subprocess.DEVNULL

        for err_msg in ("empty token found", "oauth2: invalid_client"):
            fake_err = MagicMock(returncode=1, stdout="", stderr=err_msg)
            with patch("ducksdrive.core.rclone_config.get_rclone_path", return_value="/usr/bin/rclone"):
                with patch("ducksdrive.core.rclone_config.subprocess.run", return_value=fake_err):
                    healthy, _msg, is_oauth = rclone_config.check_remote_connection("gdrive")
                    assert healthy is False
                    assert is_oauth is True

    def test_mask_command_masks_service_account_credentials(self):
        from ducksdrive.core import rclone_config

        masked = rclone_config.mask_command([
            "rclone",
            "config",
            "create",
            "gd",
            "drive",
            "service_account_credentials",
            '{"private_key":"SECRET"}',
            "--drive-service-account-credentials={\"private_key\":\"SECRET\"}",
        ])
        assert "SECRET" not in masked
        assert "service_account_credentials ******" in masked
        assert "--drive-service-account-credentials=******" in masked


class TestV115Helpers:
    def test_detect_system_language_and_resolve_initial_language(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_settings
        from ducksdrive.i18n import detect_system_language

        assert detect_system_language({"LANG": "pt_BR.UTF-8"}) == "pt_BR"
        assert detect_system_language({"LC_ALL": "en_US.UTF-8", "LANG": "pt_BR.UTF-8"}) == "en_US"
        assert detect_system_language({"LANGUAGE": "fr:pt", "LANG": "pt_BR.UTF-8"}) == "en_US"
        assert detect_system_language({"LANG": "C.UTF-8"}) in ("pt_BR", "en_US")

        cfg_missing = tmp_path / "missing.json"
        monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
        assert rclone_settings.resolve_initial_language(str(cfg_missing)) == "en_US"

        cfg_saved = tmp_path / "saved.json"
        cfg_saved.write_text('{"language": "pt_BR"}', encoding="utf-8")
        assert rclone_settings.resolve_initial_language(str(cfg_saved)) == "pt_BR"

    def test_parse_size_to_bytes(self):
        from ducksdrive.core.rclone_settings import parse_size_to_bytes

        assert parse_size_to_bytes("2G") == 2 * 1024**3
        assert parse_size_to_bytes("500M") == 500 * 1024**2
        assert parse_size_to_bytes("1.5T") == int(round(1.5 * 1024**4))
        assert parse_size_to_bytes("512K") == 512 * 1024
        assert parse_size_to_bytes("1024") == 1024
        assert parse_size_to_bytes("off") == 0
        assert parse_size_to_bytes("") == 0
        assert parse_size_to_bytes("invalid") == 0

    def test_get_remote_oauth_health(self, tmp_path, monkeypatch):
        import json
        from datetime import datetime, timedelta, timezone
        from ducksdrive.core import rclone_config

        conf = tmp_path / "rclone.conf"
        monkeypatch.setattr(rclone_config, "_get_default_rclone_conf_path", lambda: str(conf))

        # Expiring Go nanosecond UTC 'Z' timestamp without refresh_token -> expiring_no_refresh
        soon = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        tok_soon = json.dumps({"access_token": "abc", "expiry": soon})
        tok_ok = json.dumps({"access_token": "abc", "refresh_token": "rt", "expiry": soon})
        conf.write_text(
            f"[gd_expiring]\ntype = drive\ntoken = {tok_soon}\n\n"
            f"[gd_healthy]\ntype = drive\ntoken = {tok_ok}\n\n"
            "[gd_bad]\ntype = drive\ntoken = {not-json\n",
            encoding="utf-8",
        )
        assert rclone_config.get_remote_oauth_health("gd_expiring") == "expiring_no_refresh"
        assert rclone_config.get_remote_oauth_health("gd_healthy") is None
        assert rclone_config.get_remote_oauth_health("gd_bad") == "invalid_token"
        assert rclone_config.get_remote_oauth_health("missing") is None

        conf.write_text("RCLONE_ENCRYPT_V0:\nabcdef\n", encoding="utf-8")
        assert rclone_config.get_remote_oauth_health("gd_expiring") is None
