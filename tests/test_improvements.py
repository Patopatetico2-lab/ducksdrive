"""Focused regression tests for security, performance, and reliability improvements."""

import hashlib
import os
import stat
from unittest.mock import patch


class TestUpdaterChecksums:
    def test_parse_sha256sums_valid_and_invalid(self):
        from ducksdrive.system import updater

        good_hash = "a" * 64
        text = (
            "# comment\n"
            f"{good_hash}  DucksDrive-x86_64.AppImage\n"
            f"{'b' * 64} *dist/ducksdrive.flatpak\n"
            "notahash  broken.deb\n"
        )
        parsed = updater._parse_sha256sums(text)
        assert parsed == {
            "DucksDrive-x86_64.AppImage": good_hash,
            "ducksdrive.flatpak": "b" * 64,
        }

    def test_verify_file_checksum_match_mismatch_missing_and_fallback(self, tmp_path):
        from ducksdrive.system import updater

        payload = b"hello ducksdrive release artifact"
        artifact = tmp_path / "ducksdrive.flatpak"
        artifact.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()

        with patch("ducksdrive.system.updater._fetch_release_sha256sums", return_value={"ducksdrive.flatpak": digest}):
            ok, err = updater._verify_file_checksum("v1.1.5", "ducksdrive.flatpak", str(artifact))
            assert ok is True and err == ""

        with patch("ducksdrive.system.updater._fetch_release_sha256sums", return_value={"ducksdrive.flatpak": "0" * 64}):
            ok, err = updater._verify_file_checksum("v1.1.5", "ducksdrive.flatpak", str(artifact))
            assert ok is False and "SHA-256" in err

        with patch("ducksdrive.system.updater._fetch_release_sha256sums", return_value={"other.deb": digest}):
            ok, err = updater._verify_file_checksum("v1.1.5", "ducksdrive.flatpak", str(artifact))
            assert ok is False and "SHA256SUMS" in err

        with patch("ducksdrive.system.updater._fetch_release_sha256sums", return_value=None):
            ok, err = updater._verify_file_checksum("v1.1.5", "ducksdrive.flatpak", str(artifact))
            assert ok is True and err == ""


class TestBackendTuningAndBackups:
    def test_build_backend_tuning_flags_per_provider(self):
        from ducksdrive.core import rclone_config

        with patch("ducksdrive.core.rclone_config.has_custom_drive_client_id", return_value=True):
            flags = rclone_config.build_backend_tuning_flags("gd:", remote_type="drive", transfers=8)
            assert "--drive-chunk-size" in flags and "64M" in flags

        with patch("ducksdrive.core.rclone_config.has_custom_drive_client_id", return_value=False):
            flags = rclone_config.build_backend_tuning_flags("gd:", remote_type="drive", transfers=8)
            assert "32M" in flags and "50ms" in flags

        s3_flags = rclone_config.build_backend_tuning_flags("my_s3", remote_type="s3", transfers=12)
        assert s3_flags == ["--s3-chunk-size", "16M", "--s3-upload-concurrency", "12"]
        assert rclone_config.build_backend_tuning_flags("od", remote_type="onedrive") == ["--onedrive-chunk-size", "60M"]
        assert rclone_config.build_backend_tuning_flags("db", remote_type="dropbox") == ["--dropbox-chunk-size", "48M"]
        assert "--b2-chunk-size" in rclone_config.build_backend_tuning_flags("b2", remote_type="b2")
        assert "--gcs-chunk-size" in rclone_config.build_backend_tuning_flags("gc", remote_type="gcs")

    def test_backup_rclone_conf_rotates_and_restricts_mode(self, tmp_path):
        from ducksdrive.core.rclone_config import backup_rclone_conf

        conf = tmp_path / "rclone.conf"
        conf.write_text("[gdrive]\ntype = drive\n", encoding="utf-8")

        for i in range(6):
            conf.write_text(f"[gdrive]\ntype = drive\n# v{i}\n", encoding="utf-8")
            created = backup_rclone_conf(conf_path=str(conf), keep=3)
            assert created is not None
            assert stat.S_IMODE(os.stat(created).st_mode) == 0o600

        base_bak = tmp_path / "rclone.conf.bak"
        assert base_bak.is_file()
        assert stat.S_IMODE(os.stat(base_bak).st_mode) == 0o600
        rotated = [p for p in tmp_path.glob("rclone.conf.*.bak") if p != base_bak]
        assert len(rotated) == 3


class TestSocketSecurityAndCap:
    def test_unix_socket_path_capped_under_sun_path_limit(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_daemon

        monkeypatch.setattr(rclone_daemon, "get_rc_socket_dir", lambda: str(tmp_path))
        long_remote = "very_long_remote_name_" * 8
        creds = rclone_daemon.generate_rc_credentials(remote_name=long_remote, use_unix_socket=True)
        assert creds.socket_path is not None
        assert len(creds.socket_path.encode("utf-8")) <= 103
        assert creds.socket_path.endswith(".sock")

    def test_get_rc_socket_dir_rejects_symlink(self, tmp_path, monkeypatch):
        from ducksdrive.core import rclone_daemon

        fake_runtime = tmp_path / "runtime"
        fake_runtime.mkdir()
        target = tmp_path / "evil_target"
        target.mkdir()
        (fake_runtime / "ducksdrive").symlink_to(target)

        monkeypatch.setenv("XDG_RUNTIME_DIR", str(fake_runtime))
        chosen = rclone_daemon.get_rc_socket_dir()
        assert os.path.realpath(chosen) != os.path.realpath(target)


class TestTurboTransferAndStats:
    def test_turbo_transfer_worker_adds_backend_flags_and_respects_fast_list(self, qapp):
        from ducksdrive.ui.turbo_transfer_dialog import TurboTransferWorker

        captured: list[list[str]] = []

        class _FakeProc:
            def __init__(self, cmd, **kwargs):
                captured.append(list(cmd))
                self.stdout = iter([])
                self.returncode = 0

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        worker = TurboTransferWorker(
            "gd:src",
            "/tmp/dst",
            transfers=6,
            multi_thread_streams=3,
            remote_name="gd",
            use_fast_list=False,
        )
        with (
            patch("ducksdrive.ui.turbo_transfer_dialog.get_rclone_path", return_value="/usr/bin/rclone"),
            patch("ducksdrive.core.rclone_config.get_remote_type_fast", return_value="drive"),
            patch("ducksdrive.core.rclone_config.has_custom_drive_client_id", return_value=False),
            patch("ducksdrive.ui.turbo_transfer_dialog.subprocess.Popen", side_effect=_FakeProc),
        ):
            worker.run()

        assert len(captured) == 1
        cmd = captured[0]
        assert "--fast-list" not in cmd
        assert "--multi-thread-streams" in cmd and "3" in cmd
        assert "--drive-chunk-size" in cmd and "32M" in cmd
        assert "--buffer-size" in cmd and "32M" in cmd

    def test_nautilus_shell_quoting_handles_spaces(self):
        from ducksdrive.system.filemanager_integration import _strip_autostart_flag_argv

        argv = _strip_autostart_flag_argv('"/opt/My Apps/ducksdrive" --autostart')
        assert argv == ["/opt/My Apps/ducksdrive"]

    def test_stats_poller_preserves_transfer_errors(self, qapp):
        from ducksdrive.core.rclone_daemon import RCCredentials
        from ducksdrive.core.rclone_stats import RcloneStatsPoller, StatsData

        creds = RCCredentials(user="u", password="p", host="127.0.0.1", port=5572)
        poller = RcloneStatsPoller(creds, poll_interval=0.05)
        emitted: list[StatsData] = []
        poller.stats_updated.connect(lambda s: (emitted.append(s), poller.stop(wait=False)))

        online_stats = StatsData(is_online=True, transfers_count=1, errors_count=1)
        with (
            patch("ducksdrive.core.rclone_stats.fetch_rclone_stats", return_value=online_stats),
            patch("ducksdrive.core.rclone_stats.fetch_vfs_stats", return_value={"raw": {}}),
            patch("ducksdrive.core.rclone_stats.rc_request", return_value=(200, {"queue": []})),
            patch(
                "ducksdrive.core.rclone_stats.fetch_rclone_transferred",
                return_value=[{"name": "bad.bin", "size": 123, "completed_at": "t1", "error": "quota exceeded"}],
            ),
        ):
            poller.run()

        assert len(emitted) == 1
        assert emitted[0].recent_transfers[0]["name"] == "bad.bin"
        assert emitted[0].recent_transfers[0]["error"] == "quota exceeded"
