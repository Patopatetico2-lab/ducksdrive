"""
ducksdrive/ui/gui_tray.py - PySide6 System Tray Interface and Dialogs for DucksDrive.

Part of DucksDrive: Modern Rclone GUI & Cloud Drive Client for Linux.
Official Website: https://patopatetico2-lab.github.io/ducksdrive/
Source Repository: https://github.com/Patopatetico2-lab/ducksdrive

Provides the primary user interface including the System Tray icon,
context menus, status notifications, and dialogs for remote management.
"""

import html
import logging
import os
import re
import time
from typing import Any, Callable, Optional

from ducksdrive.i18n import tr
from ducksdrive.resources import get_icon_path
from PySide6.QtCore import Qt, Signal, Slot, QTimer, QUrl
from PySide6.QtGui import (
    QAction,
    QIcon,
    QDesktopServices,
    QPainter,
    QColor,
    QBrush,
    QPen,
    QPixmap
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QSystemTrayIcon,
    QWidget,
)

from ducksdrive.system.filemanager_integration import open_local_folder
from ducksdrive.core.rclone_config import (
    BackgroundTask,
    TaskRunner,
    list_remote_names,
    RemoteCreationThread,
    delete_remote,
    check_remote_connection,
    create_public_link,
    get_provider_web_url,
    reconnect_remote,
)
from ducksdrive.core.rclone_daemon import RcloneDaemon, is_path_mounted
from ducksdrive.core.rclone_settings import (
    apply_app_theme,
    delete_remote_config,
    get_remote_config,
    load_config,
    save_last_remote,
    save_remote_config,
)
from ducksdrive.core.rclone_stats import StatsData, fetch_vfs_queue, rc_vfs_refresh, set_rc_bwlimit
from ducksdrive.ui.new_remote_dialog import NewRemoteDialog
from ducksdrive.ui.status_popup import StatusPopup
from ducksdrive.ui.settings_dialog import SettingsDialog
from ducksdrive.ui.log_viewer import LogViewerDialog
from ducksdrive.ui.remote_settings_dialog import RemoteSettingsDialog
from ducksdrive.system.notifications import notify_sync_complete, notify_mount_success, send_desktop_notification
from ducksdrive.system.vfs_inhibitor import VFSInhibitorManager

logger = logging.getLogger(__name__)

APP_NAME = "DucksDrive"


def get_app_icon() -> QIcon:
    """
    Returns the application icon by loading the physical icon.svg file
    via centralized resource resolution.
    """
    icon_path = get_icon_path()
    if icon_path and os.path.exists(icon_path):
        icon = QIcon(icon_path)
        if not icon.isNull():
            return icon
    return QIcon.fromTheme("network-cloud", QIcon.fromTheme("folder-remote"))


_TRAY_ICON_CACHE: dict[str, QIcon] = {}


def get_tray_icon(state: str = "idle") -> QIcon:
    """
    Returns a dynamic QIcon based on state ('idle', 'syncing', 'error').
    Draws a crisp status badge over the base icon and caches the result.
    """
    if state in _TRAY_ICON_CACHE:
        return _TRAY_ICON_CACHE[state]

    base_icon = get_app_icon()
    pixmap = base_icon.pixmap(64, 64)
    if pixmap.isNull():
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)

    if state in ("syncing", "error"):
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        badge_radius = 11
        center_x = 64 - badge_radius - 2
        center_y = 64 - badge_radius - 2

        # Badge background with white contrast outline
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        if state == "syncing":
            painter.setBrush(QBrush(QColor(41, 128, 185)))  # Blue syncing emblem
        else:
            painter.setBrush(QBrush(QColor(231, 76, 60)))   # Red alert emblem

        painter.drawEllipse(center_x - badge_radius, center_y - badge_radius, badge_radius * 2, badge_radius * 2)

        # Draw glyph inside badge
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if state == "syncing":
            painter.drawArc(center_x - 5, center_y - 5, 10, 10, 30 * 16, 270 * 16)
        else:
            painter.drawLine(center_x, center_y - 5, center_x, center_y + 1)
            painter.drawPoint(center_x, center_y + 4)

        painter.end()

    icon = QIcon(pixmap)
    _TRAY_ICON_CACHE[state] = icon
    return icon


class RcloneTrayIcon(QSystemTrayIcon):
    """Main System Tray application logic."""

    request_exit = Signal()

    def __init__(
        self,
        daemon: Optional[RcloneDaemon] = None,
        parent: Optional[QWidget] = None,
        tray_available: bool = True,
        daemons: Optional[dict[str, RcloneDaemon]] = None,
        controller: Optional[Any] = None,
    ) -> None:
        super().__init__(get_tray_icon("idle"), parent)
        self.tray_available = tray_available
        self.controller = controller
        self.daemons: dict[str, RcloneDaemon] = daemons.copy() if daemons else {}
        self._fallback_daemon: Optional[RcloneDaemon] = daemon
        if daemon is not None:
            clean = (daemon.current_remote or "default").rstrip(":")
            self.daemons[clean] = daemon

        self.setToolTip(f"{APP_NAME}: {tr('Desconectado')}")
        self._pending_remote_name: Optional[str] = None
        self._pending_remote_path: str = ""
        self._pending_remote_type: str = ""
        self._newly_created_remotes: set[str] = set()
        self._creation_thread: Optional[RemoteCreationThread] = None
        self._old_creation_threads: list[RemoteCreationThread] = []
        self._settings_dialog: Optional[SettingsDialog] = None
        self._new_remote_dialog: Optional[NewRemoteDialog] = None
        self._log_viewer_dialog: Optional[LogViewerDialog] = None
        self._reconnect_tasks: list[BackgroundTask] = []
        self._connected_daemon_ids: set[int] = set()
        self.latest_stats: Optional[StatsData] = None
        self._latest_update_version: str = ""
        self._latest_release_notes: str = ""
        self._relaunch_cmd_on_exit: Optional[list[str]] = None
        self._remote_latest_stats: dict[str, StatsData] = {}
        self._was_syncing = False
        self._idle_confirm_polls = 0
        self._current_icon_state = "idle"
        self._latest_release_url = "https://github.com/Patopatetico2-lab/ducksdrive/releases/latest"
        self._remote_syncing_state: dict[str, bool] = {}
        self._last_notified_state: dict[str, str] = {}
        self._sync_start_transfers: dict[str, int] = {}
        self._last_menu_sig: Any = None
        self._menu_sigs: dict[int, Any] = {}
        self._last_error_time: float = 0.0
        self._last_error_msg: str = ""
        self._progress_box: Optional[QMessageBox] = None
        self._quit_dialog_open: bool = False
        self._is_shutting_down: bool = False
        self.action_new: Optional[QAction] = None

        # Background runner for rclone subprocess calls (never block the GUI thread)
        self.runner = TaskRunner(self)
        self._remotes_cache: Optional[list[str]] = None
        self._upload_dialog: Optional[QProgressDialog] = None
        self._upload_timer: Optional[QTimer] = None
        self._upload_poll_busy = False

        # Initialize floating status popup panel (or standalone dashboard window)
        self.status_popup = StatusPopup(
            daemon=daemon,
            daemons=self.daemons,
            window_mode=not tray_available,
        )
        self.status_popup._tray = self
        self.status_popup.request_open_settings.connect(self._show_settings_dialog)

        self._remote_vfs_queue: dict[str, int] = {}
        self.inhibitor = VFSInhibitorManager(self, notify_on_release=False)
        self.inhibitor.lock_state_changed.connect(self.status_popup.set_inhibitor_active)

        self._menu = QMenu()

        # Bloco 1 (Topo): Status atual da nuvem (desabilitado)
        self.action_status = QAction(f"DucksDrive • {tr('Desconectado')}", self)
        self.action_status.setEnabled(False)
        self._menu.addAction(self.action_status)

        # Update notification action (shown only when a newer release is detected)
        self.action_update = QAction(tr("★ Nova versão disponível!"), self)
        self.action_update.setVisible(False)
        self.action_update.triggered.connect(self._open_update_url)
        self._menu.addAction(self.action_update)

        self._menu.addSeparator()

        # Bloco 2 (Ações): Produtividade
        self.action_open = QAction(tr("Abrir Pasta Local"), self)
        self.action_open.setEnabled(False)
        self.action_open.triggered.connect(self._open_folder)
        self._menu.addAction(self.action_open)

        self.action_refresh_vfs = QAction(tr("Atualizar Pastas"), self)
        self.action_refresh_vfs.setEnabled(False)
        self.action_refresh_vfs.triggered.connect(self._refresh_vfs)
        self._menu.addAction(self.action_refresh_vfs)

        self.action_panel = QAction(tr("Abrir Painel de Transferências"), self)
        self.action_panel.triggered.connect(self._show_transfer_panel)
        self._menu.addAction(self.action_panel)

        self._menu.addSeparator()

        # Bloco 3 (Gerenciamento): Submenu dinâmico de Nuvens
        self.menu_remotes = self._menu.addMenu(tr("Gerenciar Nuvens"))
        self.menu_remotes.aboutToShow.connect(self._on_remotes_menu_about_to_show)
        self._populate_remotes_menu()

        self.action_settings = QAction(tr("Configurações..."), self)
        self.action_settings.triggered.connect(self._show_settings_dialog)
        self._menu.addAction(self.action_settings)

        self._menu.addSeparator()

        # Bloco 4 (Fundo): Sair
        self.action_exit = QAction(tr("Sair"), self)
        self.action_exit.triggered.connect(self._confirm_quit)
        self._menu.addAction(self.action_exit)

        # Dedicated contextual menu for StatusPopup (avoids duplicating Panel / Open Folder / Refresh actions)
        self._popup_menu = QMenu()
        self._popup_menu.aboutToShow.connect(self._sync_popup_menu_state)

        self.popup_action_update = QAction(tr("★ Nova versão disponível!"), self)
        self.popup_action_update.setVisible(False)
        self.popup_action_update.triggered.connect(self._open_update_url)
        self._popup_menu.addAction(self.popup_action_update)

        self.popup_menu_remotes = self._popup_menu.addMenu(tr("Gerenciar Nuvens"))
        self.popup_menu_remotes.aboutToShow.connect(self._on_popup_remotes_menu_about_to_show)
        self._populate_remotes_submenu(self.popup_menu_remotes)

        self.popup_action_copy_link = QAction(tr("Copiar Link Compartilhável..."), self)
        self.popup_action_copy_link.triggered.connect(self._copy_popup_selected_remote_link)
        self._popup_menu.addAction(self.popup_action_copy_link)

        self.popup_action_open_web = QAction(tr("Abrir na Web"), self)
        self.popup_action_open_web.triggered.connect(self._open_popup_selected_remote_web)
        self._popup_menu.addAction(self.popup_action_open_web)

        self.popup_action_cloud_settings = QAction(tr("Configurações da Nuvem Atual..."), self)
        self.popup_action_cloud_settings.triggered.connect(self._open_popup_selected_remote_settings)
        self._popup_menu.addAction(self.popup_action_cloud_settings)

        self.popup_action_disconnect_current = QAction(tr("Desconectar Nuvem Atual"), self)
        self.popup_action_disconnect_current.triggered.connect(self._unmount_popup_selected_remote)
        self._popup_menu.addAction(self.popup_action_disconnect_current)

        self._popup_menu.addSeparator()

        self.popup_action_new_remote = QAction(tr("Adicionar Nova Nuvem..."), self)
        self.popup_action_new_remote.triggered.connect(self._show_new_remote_dialog)
        self._popup_menu.addAction(self.popup_action_new_remote)

        self.popup_action_settings = QAction(tr("Configurações..."), self)
        self.popup_action_settings.triggered.connect(self._show_settings_dialog)
        self._popup_menu.addAction(self.popup_action_settings)

        self._popup_menu.addSeparator()

        self.popup_action_exit = QAction(tr("Sair"), self)
        self.popup_action_exit.triggered.connect(self._confirm_quit)
        self._popup_menu.addAction(self.popup_action_exit)

        self.setContextMenu(self._menu)
        self.status_popup.set_tray_menu(self._popup_menu)
        self.apply_theme(str(load_config().get("theme") or "auto"))

        for r, d in list(self.daemons.items()):
            self._connect_daemon_signals(r, d)

        self.activated.connect(self._on_activated)

    def _connect_daemon_signals(self, remote_name: str, daemon: RcloneDaemon) -> None:
        """Connects a daemon's signals once, preventing duplicate slot invocations."""
        did = id(daemon)
        if did in self._connected_daemon_ids:
            return
        self._connected_daemon_ids.add(did)
        clean = remote_name.rstrip(":")
        daemon.state_changed.connect(lambda s, rem=clean: self._on_state_changed(s, rem))
        daemon.mount_error.connect(self._on_mount_error)

    @property
    def daemon(self) -> RcloneDaemon:
        active = self.get_active_daemon()
        if active is not None:
            return active
        if self._fallback_daemon is not None:
            return self._fallback_daemon
        self._fallback_daemon = RcloneDaemon(parent=self)
        return self._fallback_daemon

    @daemon.setter
    def daemon(self, value: Optional[RcloneDaemon]) -> None:
        self._fallback_daemon = value
        if value is not None:
            clean = (value.current_remote or "default").rstrip(":")
            self.daemons[clean] = value

    def get_active_daemon(self) -> Optional[RcloneDaemon]:
        for d in self.daemons.values():
            if d.is_running():
                return d
        if self.daemons:
            return next(iter(self.daemons.values()))
        return self._fallback_daemon

    def active_daemons(self) -> dict[str, RcloneDaemon]:
        return {r: d for r, d in self.daemons.items() if d.is_running()}

    def get_or_create_daemon(self, remote_name: str) -> RcloneDaemon:
        clean = remote_name.rstrip(":")
        if clean in self.daemons:
            return self.daemons[clean]
        d = RcloneDaemon(parent=self, remote_name=clean)
        self.register_daemon(clean, d)
        return d

    def register_daemon(self, remote_name: str, daemon: RcloneDaemon) -> None:
        clean = remote_name.rstrip(":")
        self.daemons[clean] = daemon
        self.status_popup.register_daemon(clean, daemon)
        self._connect_daemon_signals(clean, daemon)

    def remove_daemon(self, remote_name: str) -> None:
        """Removes a deleted remote's daemon and state from tray and popup."""
        clean = remote_name.rstrip(":")
        removed = self.daemons.pop(clean, None)
        if removed is not None:
            self._connected_daemon_ids.discard(id(removed))
        self._remote_latest_stats.pop(clean, None)
        self._remote_syncing_state.pop(clean, None)
        self._remote_vfs_queue.pop(clean, None)
        self._sync_start_transfers.pop(clean, None)
        self._last_notified_state.pop(clean, None)
        self.inhibitor.update_queue_status(sum(self._remote_vfs_queue.values()))
        self.status_popup.remove_daemon(clean)
        self._populate_remotes_menu(force=True)

    def _open_update_url(self) -> None:
        """Shows in-app release notes dialog (or opens GitHub releases page directly)."""
        if self._latest_update_version:
            from ducksdrive.ui.popup_widgets import show_release_notes_dialog

            show_release_notes_dialog(
                None,
                self._latest_update_version,
                self._latest_release_url,
                self._latest_release_notes,
                tray=self,
            )
            return
        QDesktopServices.openUrl(QUrl(self._latest_release_url))

    def request_restart(self, relaunch_cmd: list[str]) -> None:
        """Requests a safe quit (checking pending VFS uploads) and relaunches the updated app."""
        self._relaunch_cmd_on_exit = list(relaunch_cmd)
        self._confirm_quit()

    def notify_update_available(self, latest_ver: str, release_url: str, release_notes: str = "") -> None:
        """Shows update action in menu and displays a tray message if available."""
        self._latest_update_version = latest_ver
        self._latest_release_url = release_url
        self._latest_release_notes = release_notes
        update_label = tr("★ Nova versão %s disponível!") % latest_ver
        self.action_update.setText(update_label)
        self.action_update.setVisible(True)
        self.popup_action_update.setText(update_label)
        self.popup_action_update.setVisible(True)
        if self.tray_available:
            self.showMessage(
                APP_NAME,
                tr("Nova versão do DucksDrive disponível (%s)!") % latest_ver,
                QSystemTrayIcon.MessageIcon.Information,
                5000,
            )

    def show_window_mode(self) -> None:
        """Shows the dashboard window for environments without a system tray."""
        self.status_popup.show_window_mode()

    def apply_theme(self, theme_pref: Optional[str] = None) -> None:
        """Applies the active theme globally to QApplication, the tray menus, and the status popup."""
        active_pref = theme_pref or str(load_config().get("theme") or "auto")
        palette = apply_app_theme(active_pref)
        if palette is not None:
            self._menu.setPalette(palette)
            self.menu_remotes.setPalette(palette)
            self._popup_menu.setPalette(palette)
            self.popup_menu_remotes.setPalette(palette)
        self.status_popup.apply_theme(active_pref)

    def refresh_remotes(self, callback: Optional[Callable[[list[str]], None]] = None) -> None:
        """
        Lists the configured remotes in a background thread, updates the cache/menu and then
        calls `callback(remotes)` in the GUI thread. On failure the previous list is kept.
        """
        def _done(result: object) -> None:
            names = result if isinstance(result, list) else (self._remotes_cache or [])
            changed = names != self._remotes_cache
            self._remotes_cache = names
            self.status_popup.set_configured_remotes(names)
            if changed:
                self._populate_remotes_menu()
            if callback is not None:
                callback(names)

        self.runner.submit(list_remote_names, callback=_done)

    def _on_remotes_menu_about_to_show(self) -> None:
        """Shows the cached list instantly and refreshes it in the background."""
        self._populate_remotes_submenu(self.menu_remotes)
        self.refresh_remotes()

    def _on_popup_remotes_menu_about_to_show(self) -> None:
        """Shows the cached list in the popup's Manage Clouds submenu and refreshes in background."""
        self._populate_remotes_submenu(self.popup_menu_remotes)
        self.refresh_remotes()

    def _get_popup_selected_remote(self) -> str:
        """Returns the remote currently selected in StatusPopup (or active fallback)."""
        selected = (
            self.status_popup.current_remote_name
            or str(self.status_popup.remote_combo.currentData() or "")
        ).rstrip(":")
        if not selected:
            active_d = self.get_active_daemon()
            selected = (active_d.current_remote or "").rstrip(":") if active_d else ""
        return selected

    def _sync_popup_menu_state(self) -> None:
        """Synchronizes contextual actions in the StatusPopup menu before display."""
        selected = self._get_popup_selected_remote()
        self.popup_action_cloud_settings.setEnabled(bool(selected))
        d = self.daemons.get(selected) if selected else None
        is_mounted = bool(d and d.is_running())
        self.popup_action_copy_link.setVisible(is_mounted)
        self.popup_action_copy_link.setEnabled(is_mounted)
        web_url = get_provider_web_url(selected) if selected else None
        self.popup_action_open_web.setVisible(bool(web_url))
        self.popup_action_open_web.setEnabled(bool(web_url))
        self.popup_action_disconnect_current.setVisible(is_mounted)
        self.popup_action_disconnect_current.setEnabled(is_mounted)
        self._populate_remotes_submenu(self.popup_menu_remotes)

    def _copy_popup_selected_remote_link(self) -> None:
        remote = self._get_popup_selected_remote()
        if remote:
            self._copy_share_link_for_remote(remote)

    def _open_popup_selected_remote_web(self) -> None:
        remote = self._get_popup_selected_remote()
        if not remote:
            return
        web_url = get_provider_web_url(remote)
        if web_url:
            QDesktopServices.openUrl(QUrl(web_url))

    def _copy_share_link_for_remote(self, remote_name: str) -> None:
        """Prompts for a file or folder inside the mounted cloud drive and copies its public rclone link."""
        clean_r = remote_name.rstrip(":")
        d = self.daemons.get(clean_r)
        if d is None or not d.is_running():
            return
        mount_abs = os.path.abspath(os.path.expanduser(d.mount_point))

        choice_box = QMessageBox(
            QMessageBox.Icon.Question,
            tr("Copiar Link Compartilhável (%s)") % clean_r,
            tr("Deseja gerar um link público para um arquivo ou uma pasta?"),
            parent=None,
        )
        btn_file = choice_box.addButton(tr("Selecionar Arquivo..."), QMessageBox.ButtonRole.AcceptRole)
        btn_folder = choice_box.addButton(tr("Selecionar Pasta..."), QMessageBox.ButtonRole.ActionRole)
        btn_cancel = choice_box.addButton(tr("Cancelar"), QMessageBox.ButtonRole.RejectRole)
        choice_box.setDefaultButton(btn_file)
        choice_box.setEscapeButton(btn_cancel)
        choice_box.exec()
        clicked = choice_box.clickedButton()
        if clicked is btn_file:
            chosen, _ = QFileDialog.getOpenFileName(
                None,
                tr("Selecionar Arquivo para Link Compartilhável (%s)") % clean_r,
                mount_abs,
            )
        elif clicked is btn_folder:
            chosen = QFileDialog.getExistingDirectory(
                None,
                tr("Selecionar Pasta para Link Compartilhável (%s)") % clean_r,
                mount_abs,
            )
        else:
            return

        if not chosen:
            return
        chosen_abs = os.path.abspath(chosen)
        try:
            inside_mount = os.path.commonpath([mount_abs, chosen_abs]) == mount_abs
        except ValueError:
            inside_mount = False
        if not inside_mount:
            QMessageBox.warning(
                None,
                tr("Caminho Inválido"),
                tr("Selecione um arquivo ou pasta dentro da unidade montada em:\n%s") % mount_abs,
            )
            return
        rel = os.path.relpath(chosen_abs, mount_abs)
        rel_path = "" if rel == "." else rel.replace(os.sep, "/")
        target_rel = rel_path or clean_r

        def _on_link_done(res: Any) -> None:
            self._on_public_link_created(clean_r, target_rel, res)

        self.runner.submit(
            create_public_link,
            clean_r,
            rel_path,
            callback=_on_link_done,
        )

    def _on_public_link_created(self, remote_name: str, target_label: str, result: Any) -> None:
        if not isinstance(result, tuple) or len(result) != 2:
            return
        ok, payload = result
        if ok:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(payload)
            send_desktop_notification(
                APP_NAME,
                tr("Link de '%s' copiado para a área de transferência!") % target_label,
                fallback_tray=self if self.tray_available else None,
            )
        else:
            QMessageBox.warning(None, tr("Link Compartilhável"), str(payload))

    def _open_popup_selected_remote_settings(self) -> None:
        remote = self._get_popup_selected_remote()
        if remote:
            self._show_remote_settings_dialog(remote)

    def _unmount_popup_selected_remote(self) -> None:
        remote = self._get_popup_selected_remote()
        if remote:
            self._unmount_remote(remote)

    def _open_turbo_for_remote(self, remote_name: str) -> None:
        """Opens the parallel Turbo Transfer dialog for the given active remote."""
        clean = remote_name.rstrip(":")
        d = self.daemons.get(clean)
        if d is None:
            return
        from ducksdrive.ui.turbo_transfer_dialog import TurboTransferDialog

        dlg = TurboTransferDialog(
            remote_name=clean,
            mount_point=d.mount_point,
            daemon=d,
            parent=self.status_popup if not self.tray_available else None,
        )
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def shutdown_workers(self) -> None:
        """Waits for pending background rclone calls and creation threads. Call only when the app is exiting."""
        self.runner.wait_all(3000, run_queued=False)
        if hasattr(self, "_creation_thread") and self._creation_thread is not None:
            self._creation_thread.cancel()
            if self._creation_thread.isRunning():
                self._creation_thread.wait(2000)
        for t in list(getattr(self, "_old_creation_threads", [])):
            try:
                if t.isRunning():
                    t.wait(2000)
            except RuntimeError:
                pass
        for t in list(getattr(self, "_reconnect_tasks", [])):
            try:
                if t.isRunning():
                    t.wait(1500)
            except RuntimeError:
                pass
        self.status_popup.shutdown_workers()
        self.inhibitor.shutdown()

    def _safe_unmount_or_switch(self, on_confirmed: Callable[[], None]) -> None:
        """
        Verifies if there are files waiting in the VFS queue or actively transferring
        before stopping or switching remotes. If files are pending, asks confirmation.
        """
        if not self.daemon.is_running():
            on_confirmed()
            return

        creds = self.daemon.rc_credentials
        if creds is None:
            on_confirmed()
            return

        def _on_queue_checked(pending: Optional[int]) -> None:
            pending_count = int(pending or 0)
            has_active = self._has_active_transfer()
            if pending_count > 0 or has_active:
                if pending_count > 0:
                    msg = (
                        tr("Ainda existem %d arquivo(s) sendo sincronizados com a nuvem.\n"
                           "Desconectar agora pode causar perda de dados ou envios incompletos.\n\n"
                           "Tem certeza de que deseja desconectar?")
                        % pending_count
                    )
                else:
                    msg = tr(
                        "Transferências de arquivos estão em andamento.\n"
                        "Desconectar agora pode causar perda de dados ou envios incompletos.\n\n"
                        "Tem certeza de que deseja desconectar?"
                    )
                res = QMessageBox.warning(
                    None,
                    tr("Transferências Pendentes"),
                    msg,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if res != QMessageBox.StandardButton.Yes:
                    return
            on_confirmed()

        self.runner.submit(fetch_vfs_queue, creds, callback=_on_queue_checked)

    def _mount_remote(self, remote_name: str, read_only: bool = False) -> None:
        """Starts mounting the specified remote in background without disconnecting others."""
        clean = remote_name.rstrip(":")
        if self.controller is not None and hasattr(self.controller, "mount_remote"):
            self.controller.mount_remote(clean, read_only=read_only)
        else:
            d = self.get_or_create_daemon(clean)
            d.start(clean, read_only=read_only)

    def _unmount_remote(self, remote_name: str) -> None:
        """Unmounts the specified remote safely checking for active uploads."""
        clean = remote_name.rstrip(":")
        d = self.daemons.get(clean)
        if not d or not d.is_running():
            return

        def _do_stop() -> None:
            if self.controller is not None and hasattr(self.controller, "unmount_remote"):
                self.controller.unmount_remote(clean)
            else:
                d.stop_async()

        self._safe_unmount_daemon(d, _do_stop)

    def _unmount_all(self) -> None:
        """Unmounts all running cloud drives after checking pending transfers across all active daemons."""
        active = list(self.active_daemons().values())
        if not active:
            return

        def _do_stop_all() -> None:
            if self.controller is not None and hasattr(self.controller, "unmount_all"):
                self.controller.unmount_all()
            else:
                for d in active:
                    d.stop_async()

        active_creds = [d.rc_credentials for d in active if d.rc_credentials]
        if not active_creds:
            _do_stop_all()
            return

        def _check_all() -> int:
            total = 0
            for creds in active_creds:
                try:
                    p = fetch_vfs_queue(creds)
                    if p:
                        total += int(p)
                except Exception:
                    pass
            return total

        def _on_queue_checked(pending: Optional[int]) -> None:
            pending_count = int(pending or 0)
            if pending_count > 0 or self._has_active_transfer():
                if pending_count > 0:
                    msg = (
                        tr("Ainda existem %d arquivo(s) sendo sincronizados com a nuvem.\n"
                           "Desconectar agora pode causar perda de dados ou envios incompletos.\n\n"
                           "Tem certeza de que deseja desconectar todas as nuvens?")
                        % pending_count
                    )
                else:
                    msg = tr(
                        "Transferências de arquivos estão em andamento.\n"
                        "Desconectar agora pode causar perda de dados ou envios incompletos.\n\n"
                        "Tem certeza de que deseja desconectar todas as nuvens?"
                    )
                res = QMessageBox.warning(
                    None,
                    tr("Transferências Pendentes"),
                    msg,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if res != QMessageBox.StandardButton.Yes:
                    return
            _do_stop_all()

        self.runner.submit(_check_all, callback=_on_queue_checked)

    def _safe_unmount_daemon(self, daemon: RcloneDaemon, on_confirmed: Callable[[], None]) -> None:
        """Checks pending uploads on a specific daemon before unmounting."""
        if not daemon.is_running() or not daemon.rc_credentials:
            on_confirmed()
            return

        creds = daemon.rc_credentials

        def _on_queue_checked(pending: Optional[int]) -> None:
            pending_count = int(pending or 0)
            if pending_count > 0:
                msg = (
                    tr("Ainda existem %d arquivo(s) sendo sincronizados com a nuvem.\n"
                       "Desconectar agora pode causar perda de dados ou envios incompletos.\n\n"
                       "Tem certeza de que deseja desconectar?")
                    % pending_count
                )
                res = QMessageBox.warning(
                    None,
                    tr("Transferências Pendentes"),
                    msg,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if res != QMessageBox.StandardButton.Yes:
                    return
            on_confirmed()

        self.runner.submit(fetch_vfs_queue, creds, callback=_on_queue_checked)

    def _show_remote_settings_dialog(self, remote_name: str) -> None:
        """Opens per-remote configuration dialog."""
        dialog = RemoteSettingsDialog(remote_name, parent=None)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.saved:
            clean_r = remote_name.rstrip(":")
            if self.status_popup.current_remote_name == clean_r:
                self.status_popup.sync_bwlimit_combo()
            if getattr(dialog, "oauth_creds_changed", False):
                reauth_res = QMessageBox.question(
                    None,
                    tr("Reautorizar Nuvem"),
                    tr(
                        "As credenciais OAuth (Client ID / Secret) de '%s' foram atualizadas.\nTokens do Google ficam vinculados ao Client ID anterior.\n\nDeseja reautorizar no navegador agora?"
                    )
                    % clean_r,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reauth_res == QMessageBox.StandardButton.Yes:
                    self._reauthorize_oauth(clean_r)
                    return
            d = self.daemons.get(clean_r)
            if d is not None and d.is_running():
                res = QMessageBox.question(
                    None,
                    tr("Remontar Nuvem"),
                    tr("Deseja remontar o drive '%s' agora para aplicar as novas configurações?") % clean_r,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if res == QMessageBox.StandardButton.Yes:
                    def _make_remount(r: str) -> Callable[[], None]:
                        def _cb() -> None:
                            self._mount_remote(r)
                        return _cb

                    self._safe_unmount_daemon(d, _make_remount(clean_r))

    def _show_log_viewer_dialog(self, initial_level: Optional[str] = None) -> None:
        """Opens the diagnostic log viewer dialog."""
        if self._log_viewer_dialog is not None and self._log_viewer_dialog.isVisible():
            if initial_level:
                self._log_viewer_dialog.set_level_filter(initial_level)
            self._log_viewer_dialog.raise_()
            self._log_viewer_dialog.activateWindow()
            return
        dialog = LogViewerDialog(parent=None, initial_level=initial_level)
        self._log_viewer_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _populate_remotes_menu(self, force: bool = False) -> None:
        """Populates both the tray and popup 'Gerenciar Nuvens' submenus."""
        self._populate_remotes_submenu(self.menu_remotes, force=force)
        if hasattr(self, "popup_menu_remotes"):
            self._populate_remotes_submenu(self.popup_menu_remotes, force=force)

    def _populate_remotes_submenu(self, target_menu: QMenu, force: bool = False) -> None:
        """Dynamically populates a 'Gerenciar Nuvens' submenu with multi-mount actions."""
        menu_sig = (
            tuple(self._remotes_cache) if self._remotes_cache is not None else None,
            tuple((r, d.is_running(), d.state) for r, d in sorted(self.daemons.items())),
            tr("Gerenciar Nuvens"),
        )
        menu_id = id(target_menu)
        if not force and self._menu_sigs.get(menu_id) == menu_sig and not target_menu.isEmpty():
            return
        self._menu_sigs[menu_id] = menu_sig
        self._last_menu_sig = menu_sig

        for act in target_menu.actions():
            submenu = act.menu()
            if submenu is not None:
                submenu.deleteLater()
            act.deleteLater()
        target_menu.clear()

        remotes = self._remotes_cache
        if remotes is None:
            loading_action = QAction(tr("Carregando nuvens..."), target_menu)
            loading_action.setEnabled(False)
            target_menu.addAction(loading_action)
            target_menu.addSeparator()
        elif remotes:
            for remote in remotes:
                clean_r = remote.rstrip(":")
                d = self.daemons.get(clean_r)
                is_active = d is not None and d.is_running()
                label = f"✓ {remote} (" + tr("Ativo") + ")" if is_active else remote
                remote_menu = QMenu(label, target_menu)
                if is_active and d is not None:
                    action_open_r = QAction(tr("Abrir Pasta Local"), remote_menu)
                    action_open_r.triggered.connect(
                        lambda checked=False, mp=d.mount_point: open_local_folder(mp)
                    )
                    remote_menu.addAction(action_open_r)

                    action_disconnect = QAction(tr("Desconectar"), remote_menu)
                    action_disconnect.triggered.connect(
                        lambda checked=False, r=remote: self._unmount_remote(r)
                    )
                    remote_menu.addAction(action_disconnect)

                    action_refresh_r = QAction(tr("Atualizar Pastas"), remote_menu)
                    action_refresh_r.triggered.connect(
                        lambda checked=False, daemon_item=d: self._refresh_single_vfs(daemon_item)
                    )
                    remote_menu.addAction(action_refresh_r)

                    action_turbo_r = QAction(tr("⚡ Transferência Turbo..."), remote_menu)
                    action_turbo_r.triggered.connect(
                        lambda checked=False, r=remote: self._open_turbo_for_remote(r)
                    )
                    remote_menu.addAction(action_turbo_r)

                    action_copy_link = QAction(tr("Copiar Link Compartilhável..."), remote_menu)
                    action_copy_link.triggered.connect(
                        lambda checked=False, r=remote: self._copy_share_link_for_remote(r)
                    )
                    remote_menu.addAction(action_copy_link)
                else:
                    action_mount = QAction(tr("Conectar"), remote_menu)
                    action_mount.triggered.connect(
                        lambda checked=False, r=remote: self._mount_remote(r, read_only=False)
                    )
                    remote_menu.addAction(action_mount)

                    action_mount_ro = QAction(tr("Conectar (Somente Leitura)"), remote_menu)
                    action_mount_ro.triggered.connect(
                        lambda checked=False, r=remote: self._mount_remote(r, read_only=True)
                    )
                    remote_menu.addAction(action_mount_ro)

                web_url = get_provider_web_url(remote)
                if web_url:
                    action_web = QAction(tr("Abrir na Web"), remote_menu)
                    action_web.triggered.connect(
                        lambda checked=False, u=web_url: QDesktopServices.openUrl(QUrl(u))
                    )
                    remote_menu.addAction(action_web)

                remote_menu.addSeparator()
                action_cfg = QAction(tr("Configurações da Nuvem..."), remote_menu)
                action_cfg.triggered.connect(
                    lambda checked=False, r=remote: self._show_remote_settings_dialog(r)
                )
                remote_menu.addAction(action_cfg)

                action_test = QAction(tr("Testar Conexão"), remote_menu)
                action_test.triggered.connect(lambda checked=False, r=remote: self._test_connection(r))
                remote_menu.addAction(action_test)

                action_delete_remote = QAction(tr("Remover"), remote_menu)
                action_delete_remote.triggered.connect(lambda checked=False, r=remote: self._request_delete_remote(r))
                remote_menu.addAction(action_delete_remote)

                target_menu.addMenu(remote_menu)

            active_count = len(self.active_daemons())
            if active_count > 1:
                target_menu.addSeparator()
                action_unmount_all = QAction(tr("Desconectar Todas as Nuvens"), target_menu)
                action_unmount_all.triggered.connect(self._unmount_all)
                target_menu.addAction(action_unmount_all)

            target_menu.addSeparator()
        else:
            empty_action = QAction(tr("Nenhuma nuvem configurada"), target_menu)
            empty_action.setEnabled(False)
            target_menu.addAction(empty_action)
            target_menu.addSeparator()

        action_new = QAction(tr("Adicionar Nova Nuvem..."), target_menu)
        action_new.triggered.connect(self._show_new_remote_dialog)
        target_menu.addAction(action_new)
        if target_menu is self.menu_remotes:
            self.action_new = action_new

    def retranslate_ui(self) -> None:
        """Updates all tray menu labels and the floating status popup in real time when language changes."""
        self.action_open.setText(tr("Abrir Pasta Local"))
        self.action_refresh_vfs.setText(tr("Atualizar Pastas"))
        self.action_panel.setText(tr("Abrir Painel de Transferências"))
        self.menu_remotes.setTitle(tr("Gerenciar Nuvens"))
        self.action_settings.setText(tr("Configurações..."))
        self.action_exit.setText(tr("Sair"))

        self.popup_menu_remotes.setTitle(tr("Gerenciar Nuvens"))
        self.popup_action_copy_link.setText(tr("Copiar Link Compartilhável..."))
        self.popup_action_open_web.setText(tr("Abrir na Web"))
        self.popup_action_cloud_settings.setText(tr("Configurações da Nuvem Atual..."))
        self.popup_action_disconnect_current.setText(tr("Desconectar Nuvem Atual"))
        self.popup_action_new_remote.setText(tr("Adicionar Nova Nuvem..."))
        self.popup_action_settings.setText(tr("Configurações..."))
        self.popup_action_exit.setText(tr("Sair"))

        if self._latest_update_version:
            update_label = tr("★ Nova versão %s disponível!") % self._latest_update_version
        else:
            update_label = tr("★ Nova versão disponível!")
        self.action_update.setText(update_label)
        self.popup_action_update.setText(update_label)

        active = self.active_daemons()
        if len(active) > 1:
            names = ", ".join(active.keys())
            status_header = f"DucksDrive • {tr('%d Nuvens Conectadas') % len(active)} ({names})"
        elif len(active) == 1:
            r_name = next(iter(active.keys()))
            status_header = f"{r_name} • {tr('Conectado')}"
        else:
            status_header = f"DucksDrive • {tr('Desconectado')}"

        self.action_status.setText(status_header)
        self.setToolTip(status_header)
        self._populate_remotes_menu(force=True)
        self.status_popup.retranslate_ui()

    def _show_settings_dialog(self) -> None:
        """Opens the settings configuration dialog and applies language/bwlimit changes live."""
        if hasattr(self, "_settings_dialog") and self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.raise_()
            self._settings_dialog.activateWindow()
            return
        dialog = SettingsDialog(
            parent=None,
            daemon=self.get_active_daemon(),
            daemons=self.daemons,
            runner=self.runner,
        )
        dialog._tray = self  # type: ignore[attr-defined]
        self._settings_dialog = dialog
        dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.apply_theme(str(dialog.config.get("theme") or "auto"))
            if dialog.language_changed:
                self.retranslate_ui()
            context_menu_enabled = bool(dialog.config.get("context_menu_integration", True))
            if dialog.context_menu_changed or (dialog.language_changed and context_menu_enabled):
                from ducksdrive.system.filemanager_integration import (
                    install_filemanager_context_menus,
                    remove_filemanager_context_menus,
                )

                self.runner.submit(
                    install_filemanager_context_menus if context_menu_enabled else remove_filemanager_context_menus
                )
            if dialog.bwlimit_changed:
                new_rate = str(dialog.config.get("bwlimit") or "off")
                for r_name, d in self.active_daemons().items():
                    if d.rc_credentials and not d.is_user_paused:
                        rem_bw = str(get_remote_config(r_name).get("bwlimit") or "").strip()
                        effective_rate = rem_bw or new_rate
                        self.runner.submit(set_rc_bwlimit, d.rc_credentials, effective_rate)
                self.status_popup.sync_bwlimit_combo()

    def update_tray_icon(self, state: str) -> None:
        """
        Updates the tray icon dynamically based on state ('idle', 'syncing', 'error').
        Only changes the icon if the state actually changes to avoid unnecessary repaints.
        """
        if getattr(self, "_current_icon_state", None) == state:
            return
        self._current_icon_state = state
        self.setIcon(get_tray_icon(state))

    @Slot(str)
    def _on_state_changed(self, state: str, remote_name: Optional[str] = None) -> None:
        """Updates UI elements based on daemon state across multi-mounts."""
        clean_remote = remote_name.rstrip(":") if remote_name else (self.daemon.current_remote or "")
        prev_state = self._last_notified_state.get(clean_remote) if clean_remote else None
        if clean_remote:
            self._last_notified_state[clean_remote] = state

        active = self.active_daemons()
        has_any_mounted = len(active) > 0

        self.action_open.setEnabled(has_any_mounted)
        self.action_refresh_vfs.setEnabled(has_any_mounted)

        if state in ("stopped", "unmounting", "error") and clean_remote:
            self._remote_vfs_queue.pop(clean_remote, None)
            self._sync_start_transfers.pop(clean_remote, None)
            self.inhibitor.update_queue_status(sum(self._remote_vfs_queue.values()))

        status_map = {
            "stopped": tr("Desconectado"),
            "starting": tr("Conectando..."),
            "mounted": tr("Conectado"),
            "unmounting": tr("Desconectando..."),
            "error": tr("Erro"),
        }
        state_label = status_map.get(state, state.capitalize())

        if len(active) > 1:
            names = ", ".join(active.keys())
            status_header = f"DucksDrive • {tr('%d Nuvens Conectadas') % len(active)} ({names})"
        elif len(active) == 1:
            r_name = next(iter(active.keys()))
            status_header = f"{r_name} • {tr('Conectado')}"
        elif clean_remote:
            status_header = f"{clean_remote} • {state_label}"
        else:
            status_header = f"DucksDrive • {tr('Desconectado')}"

        self.action_status.setText(status_header)
        self.setToolTip(status_header)
        self._populate_remotes_menu()
        self.status_popup.update_mounted_remotes()
        self._sync_popup_menu_state()

        if state == "mounted":
            self.update_tray_icon("idle")
            if prev_state != "mounted":
                d = self.daemons.get(clean_remote)
                mp = d.mount_point if d else os.path.expanduser(f"~/CloudDrives/{clean_remote}")
                notify_mount_success(clean_remote, mp, fallback_tray=self if self.tray_available else None)
                if clean_remote in self._newly_created_remotes:
                    self._newly_created_remotes.discard(clean_remote)
                    QTimer.singleShot(300, lambda path=mp: open_local_folder(path))
        elif state == "error":
            self.update_tray_icon("error")
        elif not any(d.state == "error" for d in self.daemons.values()):
            if not any(self._remote_syncing_state.values()):
                self.update_tray_icon("idle")

    @staticmethod
    def _humanize_mount_error(error: str) -> str:
        low = (error or "").lower()
        if any(kw in low for kw in ("fusermount", "fuse:", "/dev/fuse", "failed to mount fuse")):
            return tr(
                "Não foi possível criar a pasta virtual porque o componente FUSE3 não está disponível no sistema (instale o pacote 'fuse3')."
            )
        if any(
            kw in low
            for kw in ("device or resource busy", "transport endpoint is not connected", "already mounted")
        ):
            return tr(
                "A pasta local desta nuvem já está em uso ou ficou presa. Feche as janelas abertas dessa pasta e tente conectar novamente."
            )
        if any(
            kw in low
            for kw in (
                "no such host",
                "network is unreachable",
                "temporary failure in name resolution",
                "dial tcp",
                "i/o timeout",
                "connection refused",
            )
        ):
            return tr(
                "Sem conexão com a internet ou com o servidor da nuvem. Verifique sua rede e tente novamente."
            )
        if any(kw in low for kw in ("rate_limit", "user rate limit", "ratelimitexceeded", "403")):
            return tr(
                "O provedor limitou temporariamente as conexões (Erro 403). No Google Drive, configure seu próprio Client ID nas Configurações da Nuvem."
            )
        if "directory not empty" in low:
            return tr(
                "A pasta local escolhida já possui arquivos. Escolha uma pasta vazia nas Configurações da Nuvem."
            )
        return tr("Não foi possível conectar a nuvem. Clique em 'Mostrar detalhes' para ver a mensagem técnica.")

    @Slot(str)
    def _on_mount_error(self, error: str) -> None:
        now = time.time()
        last_time = getattr(self, "_last_error_time", 0)
        last_msg = getattr(self, "_last_error_msg", "")

        if error == last_msg and now - last_time < 2:
            return

        self._last_error_time = now
        self._last_error_msg = error
        self.update_tray_icon("error")

        low_err = error.lower()
        is_oauth_err = any(
            kw in low_err
            for kw in (
                "empty token",
                "invalid_grant",
                "invalid_client",
                "unauthorized_client",
                "token expired",
                "token has expired",
                "token revoked",
            )
        )
        sender = self.sender()
        remote_name = sender.current_remote if isinstance(sender, RcloneDaemon) and sender.current_remote else ""
        if is_oauth_err and remote_name:
            box = QMessageBox(
                QMessageBox.Icon.Warning,
                tr("Autorização OAuth Necessária"),
                tr(
                    "A nuvem '%s' está sem token válido ou precisa ser reautorizada.\n\nDeseja abrir o navegador para autorizar agora?"
                )
                % remote_name.rstrip(":"),
                parent=None,
            )
            btn_reauth = box.addButton(tr("Reautorizar no Navegador"), QMessageBox.ButtonRole.AcceptRole)
            btn_cancel = box.addButton(tr("Cancelar"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_reauth)
            box.setEscapeButton(btn_cancel)
            box.exec()
            if box.clickedButton() is btn_reauth:
                self._reauthorize_oauth(remote_name)
            return

        err_box = QMessageBox(
            QMessageBox.Icon.Critical,
            tr("Erro ao Conectar Nuvem"),
            self._humanize_mount_error(error),
            QMessageBox.StandardButton.Ok,
            parent=None,
        )
        err_box.setDetailedText(error)
        err_box.exec()

    def _set_status_and_tooltip(self, status_text: Optional[str] = None, tooltip_text: Optional[str] = None) -> None:
        """Updates menu status action text and tray tooltip only when changed to avoid redundant DBus IPC."""
        if status_text is not None and self.action_status.text() != status_text:
            self.action_status.setText(status_text)
        if tooltip_text is not None and self.toolTip() != tooltip_text:
            self.setToolTip(tooltip_text)

    def update_stats_for_remote(self, remote_name: str, stats: StatsData) -> None:
        """Updates live telemetry for a specific remote across tray and status popup."""
        clean = remote_name.rstrip(":")
        self.latest_stats = stats
        self._remote_latest_stats[clean] = stats
        self.status_popup.update_stats_for_remote(clean, stats)

        self._remote_vfs_queue[clean] = stats.vfs_queue_count
        self.inhibitor.update_queue_status(sum(self._remote_vfs_queue.values()))

        if stats.is_online:
            has_active = stats.has_active_transfers
            was_syncing = self._remote_syncing_state.get(clean, False)

            if has_active:
                if not was_syncing:
                    self._sync_start_transfers[clean] = stats.transfers_count
                self._remote_syncing_state[clean] = True
                self.update_tray_icon("syncing")
                syncing_remotes = [r for r, flag in self._remote_syncing_state.items() if flag]
                if len(syncing_remotes) > 1:
                    total_files = 0
                    total_mb_s = 0.0
                    for sr in syncing_remotes:
                        st_r = self._remote_latest_stats.get(sr)
                        if st_r is not None:
                            total_files += len(st_r.active_transfers) if st_r.active_transfers else max(1, st_r.vfs_queue_count)
                            total_mb_s += float(st_r.speed_mb_s)
                    names = ", ".join(syncing_remotes)
                    menu_header = f"DucksDrive • {tr('%d Nuvens Sincronizando...') % len(syncing_remotes)} ({names})"
                    tooltip_detail = f"{tr('%d arquivos em andamento') % total_files} • {total_mb_s:.2f} MB/s"
                    self._set_status_and_tooltip(menu_header, f"{APP_NAME}: {tooltip_detail}")
                else:
                    menu_header = f"{clean} • {tr('Sincronizando...')}"
                    if stats.active_transfers:
                        t = stats.active_transfers[0]
                        name = t.get("name", tr("Arquivo"))
                        pct = max(0, min(100, int(t.get("percentage") or 0)))
                        tooltip_detail = f"{tr('Transferindo:')} {name} ({pct}%) • {stats.speed_str} • {tr('ETA:')} {stats.eta_str}"
                        self._set_status_and_tooltip(menu_header, f"{APP_NAME}: {tooltip_detail}")
                    else:
                        self._set_status_and_tooltip(menu_header, f"{APP_NAME}: {stats.status_text}")
            else:
                if was_syncing:
                    self._remote_syncing_state[clean] = False
                    if not any(self._remote_syncing_state.values()):
                        self.update_tray_icon("idle")
                    start_count = self._sync_start_transfers.pop(clean, 0)
                    delta = stats.transfers_count - start_count
                    completed_in_batch = delta if delta > 0 else (1 if stats.transfers_count > 0 else 0)
                    notify_sync_complete(
                        clean,
                        file_count=completed_in_batch,
                        fallback_tray=self if self.tray_available else None,
                    )
                if not any(self._remote_syncing_state.values()):
                    active = self.active_daemons()
                    if len(active) > 1:
                        names = ", ".join(active.keys())
                        menu_header = f"DucksDrive • {tr('%d Nuvens Conectadas') % len(active)} ({names})"
                        self._set_status_and_tooltip(menu_header, menu_header)
                    elif len(active) == 1:
                        menu_header = f"{clean} • {tr('Conectado')}"
                        self._set_status_and_tooltip(menu_header, f"{APP_NAME}: {stats.status_text}")
                else:
                    syncing_remotes = [r for r, flag in self._remote_syncing_state.items() if flag]
                    if len(syncing_remotes) == 1:
                        sr = syncing_remotes[0]
                        st_r = self._remote_latest_stats.get(sr)
                        menu_header = f"{sr} • {tr('Sincronizando...')}"
                        if st_r and st_r.active_transfers:
                            t = st_r.active_transfers[0]
                            name = t.get("name", tr("Arquivo"))
                            pct = max(0, min(100, int(t.get("percentage") or 0)))
                            tooltip_detail = f"{tr('Transferindo:')} {name} ({pct}%) • {st_r.speed_str} • {tr('ETA:')} {st_r.eta_str}"
                            self._set_status_and_tooltip(menu_header, f"{APP_NAME}: {tooltip_detail}")
        else:
            self._remote_syncing_state[clean] = False
            if not any(self._remote_syncing_state.values()):
                self.update_tray_icon("idle")

    @Slot(object)
    def update_stats(self, stats: StatsData) -> None:
        """Backward-compatible update_stats."""
        clean = (self.daemon.current_remote or "default").rstrip(":")
        self.update_stats_for_remote(clean, stats)

    def _has_active_transfer(self) -> bool:
        """Checks if any active remote currently has file transfers in progress."""
        if any(st.has_active_transfers for st in self._remote_latest_stats.values()):
            return True
        return bool(self.latest_stats and self.latest_stats.has_active_transfers)

    def _show_transfer_panel(self) -> None:
        """Shows or toggles the floating status popup panel."""
        if self.status_popup.isVisible():
            self.status_popup.close()
        else:
            self.status_popup.show_near_cursor()

    @Slot(QSystemTrayIcon.ActivationReason)
    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """
        Left-click (Trigger) toggles the floating status popup.
        Right-click (Context) is handled natively by setContextMenu().
        """
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.status_popup.isVisible():
                self.status_popup.close()
            else:
                self.status_popup.show_near_cursor()

    def _confirm_quit(self) -> None:
        """
        Checks (off the GUI thread) whether files are still waiting in any VFS upload queue
        before exiting, so the user can wait for them instead of relying on the 15s kill timeout.
        """
        if getattr(self, "_upload_dialog", None) is not None or getattr(self, "_quit_dialog_open", False):
            return
        active_creds = [d.rc_credentials for d in self.daemons.values() if d.is_running() and d.rc_credentials]
        if not active_creds:
            self.request_exit.emit()
            return

        self._quit_dialog_open = True

        def _check_all() -> int:
            total = 0
            for creds in active_creds:
                try:
                    p = fetch_vfs_queue(creds)
                    if p:
                        total += int(p)
                except Exception:
                    pass
            return total

        self.runner.submit(_check_all, callback=self._on_quit_queue_checked)

    def _on_quit_queue_checked(self, pending: Optional[int]) -> None:
        """GUI-thread continuation of _confirm_quit with the number of files still queued for upload."""
        self._quit_dialog_open = False
        pending_count = int(pending or 0)

        if pending_count > 0:
            box = QMessageBox(
                QMessageBox.Icon.Warning,
                tr("Transferências Ativas"),
                tr("%d arquivo(s) ainda estão sendo enviados para a nuvem.\nSe sair agora, o envio será retomado na próxima vez que esta nuvem for montada.") % pending_count,
                parent=None,
            )
            btn_wait = box.addButton(tr("Aguardar e sair"), QMessageBox.ButtonRole.AcceptRole)
            btn_quit = box.addButton(tr("Sair assim mesmo"), QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = box.addButton(tr("Cancelar"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_wait)
            box.setEscapeButton(btn_cancel)
            box.exec()
            clicked = box.clickedButton()
            if clicked is btn_wait:
                self._wait_for_uploads_then_quit(pending_count)
            elif clicked is btn_quit:
                self.request_exit.emit()
            else:
                self._relaunch_cmd_on_exit = None
            return

        if self._has_active_transfer():
            res = QMessageBox.warning(
                None,
                tr("Transferências Ativas"),
                tr("Transferências de arquivos estão em andamento.\nTem certeza que deseja sair e interrompê-las?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if res != QMessageBox.StandardButton.Yes:
                self._relaunch_cmd_on_exit = None
                return
        self.request_exit.emit()

    def _wait_for_uploads_then_quit(self, pending: int) -> None:
        """Shows a cancellable progress dialog and exits once all VFS upload queues are empty."""
        if self._upload_dialog is not None:
            return
        global_rate = str(load_config().get("bwlimit") or "off")
        for r_name, d in self.daemons.items():
            if d.is_running() and d.rc_credentials is not None:
                d.is_user_paused = False
                rem_bw = str(get_remote_config(r_name).get("bwlimit") or "").strip()
                effective_rate = rem_bw or global_rate
                self.runner.submit(set_rc_bwlimit, d.rc_credentials, effective_rate)

        self.status_popup.is_paused = False
        self.status_popup._apply_pause_button_ui()

        dialog = QProgressDialog(
            tr("Aguardando o envio de %d arquivo(s) para a nuvem...") % pending,
            tr("Cancelar"), 0, 0, None
        )
        dialog.setWindowTitle(tr("Aguardando envios"))
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.canceled.connect(self._cancel_upload_wait)
        self._upload_dialog = dialog

        timer = QTimer(self)
        timer.setInterval(1000)
        timer.timeout.connect(self._poll_upload_queue)
        self._upload_timer = timer

        dialog.show()
        timer.start()

    def _poll_upload_queue(self) -> None:
        active_creds = [d.rc_credentials for d in self.daemons.values() if d.is_running() and d.rc_credentials]
        if not active_creds:
            self._finish_upload_wait(proceed=True)  # mounts are gone; nothing left to wait for
            return
        if self._upload_poll_busy:
            return
        self._upload_poll_busy = True

        def _check_all() -> int:
            total = 0
            for creds in active_creds:
                try:
                    p = fetch_vfs_queue(creds)
                    if p:
                        total += int(p)
                except Exception:
                    pass
            return total

        self.runner.submit(_check_all, callback=self._on_upload_poll_result)

    def _on_upload_poll_result(self, pending: Optional[int]) -> None:
        self._upload_poll_busy = False
        dialog = self._upload_dialog
        if dialog is None:
            return  # cancelled meanwhile
        if pending is None or pending <= 0:
            self._finish_upload_wait(proceed=True)
        else:
            dialog.setLabelText(tr("Aguardando o envio de %d arquivo(s) para a nuvem...") % pending)

    def _cancel_upload_wait(self) -> None:
        self._finish_upload_wait(proceed=False)

    def _finish_upload_wait(self, proceed: bool) -> None:
        dialog, timer = self._upload_dialog, self._upload_timer
        self._upload_dialog = None
        self._upload_timer = None
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        if dialog is not None:
            try:
                dialog.canceled.disconnect(self._cancel_upload_wait)  # close() would emit canceled()
            except (RuntimeError, TypeError):
                pass
            dialog.close()
            dialog.deleteLater()
        if proceed:
            self.request_exit.emit()

    def _open_folder(self) -> None:
        """Opens the mount point in the system file manager without blocking the GUI thread on FUSE stat."""
        active = self.active_daemons()
        if len(active) == 1:
            d = next(iter(active.values()))
            path = d.mount_point
        elif len(active) > 1:
            cd_path = os.path.abspath(os.path.expanduser("~/CloudDrives"))
            path = cd_path if (is_path_mounted(cd_path) or os.path.isdir(cd_path)) else next(iter(active.values())).mount_point
        else:
            active_d = self.get_active_daemon()
            if active_d is None:
                return
            path = active_d.mount_point

        if is_path_mounted(path) or os.path.exists(path):
            open_local_folder(path)
        else:
            QMessageBox.warning(None, tr("Pasta Ausente"), tr("O diretório %s não existe.") % path)

    def _refresh_single_vfs(self, daemon_item: RcloneDaemon) -> None:
        """Sends POST /vfs/refresh asynchronously for a single active daemon."""
        if not daemon_item.is_running() or not daemon_item.rc_credentials:
            return
        creds = daemon_item.rc_credentials
        self.runner.submit(lambda c=creds: rc_vfs_refresh(c, timeout=15.0, recursive=True, async_mode=True))
        send_desktop_notification(
            APP_NAME,
            tr("Atualizando cache de pastas do rclone em segundo plano..."),
            fallback_tray=self if self.tray_available else None,
        )

    def _refresh_vfs(self) -> None:
        """Sends POST /vfs/refresh for all active daemons."""
        active = self.active_daemons()
        if not active:
            return
        for r, d in active.items():
            if d.rc_credentials:
                creds = d.rc_credentials
                self.runner.submit(lambda c=creds: rc_vfs_refresh(c, timeout=15.0, recursive=True, async_mode=True))
        send_desktop_notification(
            APP_NAME,
            tr("Atualizando cache de pastas do rclone em segundo plano..."),
            fallback_tray=self if self.tray_available else None,
        )

    def _test_connection(self, remote: str) -> None:
        """Executes non-blocking rclone about diagnostic in background."""
        clean_remote = remote.rstrip(":")
        send_desktop_notification(
            APP_NAME,
            tr("Testando conexão com '%s'...") % clean_remote,
            fallback_tray=self if self.tray_available else None,
        )
        def _make_conn_cb(r: str) -> Callable[[Any], None]:
            def _cb(res: Any) -> None:
                self._on_connection_tested(r, res)
            return _cb

        self.runner.submit(
            check_remote_connection,
            clean_remote,
            callback=_make_conn_cb(clean_remote),
        )

    def _on_connection_tested(self, remote: str, result: Any) -> None:
        """GUI-thread callback for connection test results."""
        if not isinstance(result, tuple) or len(result) != 3:
            return
        is_healthy, message, is_oauth_expired = result
        if is_healthy:
            QMessageBox.information(None, tr("Teste de Conexão"), message)
        elif is_oauth_expired:
            box = QMessageBox(
                QMessageBox.Icon.Warning,
                tr("Token OAuth Expirado"),
                message + "\n\n" + tr("Deseja reautorizar o acesso à sua conta agora através do navegador?"),
                parent=None,
            )
            btn_reauth = box.addButton(tr("Reautorizar no Navegador"), QMessageBox.ButtonRole.AcceptRole)
            btn_cancel = box.addButton(tr("Cancelar"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_reauth)
            box.setEscapeButton(btn_cancel)
            box.exec()
            if box.clickedButton() is btn_reauth:
                self._reauthorize_oauth(remote)
        else:
            QMessageBox.warning(None, tr("Falha na Conexão"), message)

    def _reauthorize_oauth(self, remote: str) -> None:
        """Handles non-blocking OAuth reauthorization in a dedicated thread, unmounting asynchronously if active."""
        clean_remote = remote.rstrip(":")
        d = self.daemons.get(clean_remote)
        was_mounted = bool(d and (d.is_running() or d.is_process_alive()))

        def _launch_reconnect() -> None:
            send_desktop_notification(
                APP_NAME,
                tr("Abrindo o navegador para reautorizar '%s'...") % clean_remote,
                fallback_tray=self if self.tray_available else None,
            )
            task = BackgroundTask(reconnect_remote, clean_remote)
            self._reconnect_tasks.append(task)

            def _done(finished_task: BackgroundTask) -> None:
                if finished_task in self._reconnect_tasks:
                    self._reconnect_tasks.remove(finished_task)
                res = finished_task.result
                finished_task.wait()
                finished_task.deleteLater()
                self._on_reconnect_done(clean_remote, was_mounted, res)

            task.completed.connect(_done)
            task.start()

        if was_mounted and d:
            d.stop_async(on_done=_launch_reconnect)
        else:
            _launch_reconnect()

    def _on_reconnect_done(self, remote: str, was_mounted: bool, result: Any) -> None:
        """GUI-thread handler after rclone config reconnect finishes."""
        if not isinstance(result, tuple):
            return
        ret_code, output = result
        if ret_code == 0:
            QMessageBox.information(
                None,
                tr("Reautorização Concluída"),
                tr("A nuvem '%s' foi reautorizada com sucesso!") % remote,
            )
            if was_mounted:
                self._mount_remote(remote)
        else:
            clean_out = output.strip() if output else tr("Código de erro %d") % ret_code
            QMessageBox.warning(
                None,
                tr("Falha na Reautorização"),
                tr("Não foi possível reautorizar '%s':\n%s") % (remote, clean_out),
            )

    def _request_delete_remote(self, remote: str) -> None:
        """Initiates deletion of the selected remote, checking pending uploads first if active."""
        clean_remote = remote.rstrip(":")
        d = self.daemons.get(clean_remote)
        if d and d.is_running() and d.rc_credentials is not None:
            def _make_queue_cb(r: str) -> Callable[[Any], None]:
                def _cb(pending: Any) -> None:
                    self._confirm_and_delete_remote(r, int(pending or 0))
                return _cb

            self.runner.submit(
                fetch_vfs_queue, d.rc_credentials,
                callback=_make_queue_cb(remote),
            )
        else:
            self._confirm_and_delete_remote(remote, 0)

    def _confirm_and_delete_remote(self, remote: str, pending: int) -> None:
        text = tr("Tem certeza que deseja excluir as configurações de '%s'?\nEsta ação não pode ser desfeita.") % remote
        if pending > 0:
            text += "\n\n" + tr("ATENÇÃO: %d arquivo(s) ainda aguardam envio para esta nuvem e não serão enviados.") % pending
        res = QMessageBox.warning(
            None,
            tr("Confirmar Exclusão"),
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if res != QMessageBox.StandardButton.Yes:
            return

        clean_remote = remote.rstrip(":")
        d = self.daemons.get(clean_remote)
        if d and d.is_running():
            logger.info("Active remote '%s' is being deleted. Stopping daemon...", remote)
            d.stop_async(on_done=lambda: self._delete_remote_in_background(remote))
        else:
            self._delete_remote_in_background(remote)

    def _delete_remote_in_background(self, remote: str) -> None:
        def _make_del_cb(r: str) -> Callable[[Any], None]:
            def _cb(deleted: Any) -> None:
                self._on_remote_deleted(r, bool(deleted))
            return _cb

        self.runner.submit(
            delete_remote, remote,
            callback=_make_del_cb(remote),
        )

    def _on_remote_deleted(self, remote: str, deleted: bool) -> None:
        clean = remote.rstrip(":")
        if deleted:
            if self.controller is not None and hasattr(self.controller, "remove_daemon"):
                self.controller.remove_daemon(clean)
            else:
                self.remove_daemon(clean)
            delete_remote_config(clean)
            if str(load_config().get("last_remote") or "").rstrip(":") == clean:
                save_last_remote("")
            self.refresh_remotes()
            QMessageBox.information(None, tr("Nuvem Removida"), tr("A nuvem '%s' foi removida com sucesso.") % remote)
        else:
            self.refresh_remotes()
            QMessageBox.critical(None, tr("Erro"), tr("Falha ao remover a nuvem '%s'.") % remote)

    def _show_new_remote_dialog(self, _checked: bool = False) -> None:
        """Handles the flow for creating a new remote via background thread."""
        if hasattr(self, "_new_remote_dialog") and self._new_remote_dialog is not None and self._new_remote_dialog.isVisible():
            self._new_remote_dialog.raise_()
            self._new_remote_dialog.activateWindow()
            return
        if hasattr(self, "_progress_box") and self._progress_box is not None and self._progress_box.isVisible():
            self._progress_box.raise_()
            self._progress_box.activateWindow()
            return
        self.refresh_remotes(lambda names: self._open_new_remote_dialog(names))

    def _reopen_new_remote_with_options(
        self,
        prefill_name: str = "",
        prefill_type: str = "",
        expand_drive_advanced: bool = False,
    ) -> None:
        """Reopens the wizard pre-populated (e.g. expanded Drive Client ID fields after 403)."""
        self.refresh_remotes(
            lambda names: self._open_new_remote_dialog(
                names,
                prefill_name=prefill_name,
                prefill_type=prefill_type,
                expand_drive_advanced=expand_drive_advanced,
            )
        )

    def _open_new_remote_dialog(
        self,
        existing_names: list[str],
        prefill_name: str = "",
        prefill_type: str = "",
        expand_drive_advanced: bool = False,
    ) -> None:
        dialog = NewRemoteDialog(parent=None, existing_names=existing_names)
        if prefill_name or prefill_type or expand_drive_advanced:
            dialog.prefill(
                name=prefill_name,
                rtype=prefill_type,
                expand_drive_advanced=expand_drive_advanced,
            )
        self._new_remote_dialog = dialog
        dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        dialog.raise_()
        dialog.activateWindow()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            name, rtype, extra_params = dialog.get_data()
            if not name:
                QMessageBox.warning(None, tr("Erro de Input"), tr("O nome da nuvem não pode estar vazio."))
                return

            self._pending_remote_name = name
            self._pending_remote_path = dialog.get_remote_path()
            self._pending_remote_type = rtype
            if hasattr(self, "_creation_thread") and self._creation_thread is not None:
                old_t = self._creation_thread
                for sig, slot in (
                    (old_t.output_line, self._on_creation_output_line),
                    (old_t.finished_creation, self._close_progress),
                    (old_t.finished_creation, self._on_creation_finished),
                ):
                    try:
                        sig.disconnect(slot)
                    except (RuntimeError, TypeError):
                        pass
                if old_t.isRunning():
                    if not hasattr(self, "_old_creation_threads"):
                        self._old_creation_threads = []
                    self._old_creation_threads.append(old_t)
                    old_t.finished.connect(lambda t=old_t: self._cleanup_old_creation_thread(t))
                else:
                    old_t.deleteLater()
            self._creation_thread = RemoteCreationThread(name, rtype, extra_params=extra_params)

            uses_browser_oauth = rtype in ("drive", "onedrive", "dropbox", "box", "pcloud") and not any(
                extra_params.get(k) for k in ("token", "service_account_file", "service_account_credentials")
            )
            if uses_browser_oauth and rtype == "drive" and extra_params.get("client_id"):
                msg = (
                    tr(
                        "Autorizando '%s' no navegador com seu Client ID próprio...\n\nSe o Google exibir 'Erro 403', verifique se seu e-mail está em 'Usuários de teste' na Tela de permissão OAuth."
                    )
                    % name
                )
            elif uses_browser_oauth:
                msg = tr("Por favor, complete a autorização no seu navegador para '%s'...") % name
            else:
                msg = tr("Configurando nuvem '%s'...") % name

            # Show a progress message since this can take time
            progress = QMessageBox(QMessageBox.Icon.Information, tr("Configurando"), msg, QMessageBox.StandardButton.Cancel, parent=None)
            progress.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            self._progress_box = progress
            # Cancel button and the window "X" both end up in rejected()
            progress.rejected.connect(self._creation_thread.cancel)

            self._creation_thread.output_line.connect(self._on_creation_output_line)
            self._creation_thread.finished_creation.connect(self._close_progress)
            self._creation_thread.finished_creation.connect(self._on_creation_finished)

            self._creation_thread.start()
            progress.exec()

    def _cleanup_old_creation_thread(self, thread: RemoteCreationThread) -> None:
        if hasattr(self, "_old_creation_threads") and thread in self._old_creation_threads:
            self._old_creation_threads.remove(thread)
        thread.deleteLater()

    @Slot(str)
    def _on_creation_output_line(self, line: str) -> None:
        """Displays any OAuth URL emitted by rclone inside the progress dialog so the user can click or copy it."""
        progress = getattr(self, "_progress_box", None)
        if progress is None or ("http://" not in line and "https://" not in line):
            return
        if "make sure your redirect url is set to" in line.lower():
            return
        match = re.search(r"https?://[^\s\"']+", line)
        if not match:
            return
        url = match.group(0).rstrip(".,;)")
        if progress.informativeText() and "/auth" not in url:
            return
        escaped_url = html.escape(url, quote=True)
        progress.setInformativeText(f'<a href="{escaped_url}">{html.escape(url)}</a>')

    @Slot(bool, str)
    def _close_progress(self, success: bool, message: str) -> None:
        """Closes the progress box without letting close() trigger rejected() -> cancel()."""
        progress = getattr(self, "_progress_box", None)
        if progress is None:
            return
        self._progress_box = None
        try:
            if self._creation_thread is not None:
                progress.rejected.disconnect(self._creation_thread.cancel)
        except (RuntimeError, TypeError):
            pass
        progress.close()

    def _on_creation_finished(self, success: bool, message: str) -> None:
        """
        Handles remote creation completion. If successful, persists optional remote subpath
        and automatically initiates silent background FUSE mount after a 1-second delay.
        """
        if success:
            self.refresh_remotes()
            logger.info("Remote successfully configured. Starting silent mount for '%s'", self._pending_remote_name)
            if self._pending_remote_name:
                remote_name = self._pending_remote_name
                pending_path = getattr(self, "_pending_remote_path", "")
                self._pending_remote_name = None
                self._pending_remote_path = ""
                self._pending_remote_type = ""
                if pending_path:
                    save_remote_config(remote_name, {"remote_path": pending_path})

                self._newly_created_remotes.add(remote_name.rstrip(":"))
                # Mount the newly configured cloud drive in background without disconnecting others
                QTimer.singleShot(1000, lambda: self._mount_remote(remote_name))
            else:
                self._pending_remote_path = ""
                self._pending_remote_type = ""
        else:
            failed_name = self._pending_remote_name or ""
            failed_type = self._pending_remote_type
            self._pending_remote_name = None
            self._pending_remote_path = ""
            self._pending_remote_type = ""
            self.refresh_remotes()
            if not getattr(self._creation_thread, "is_cancelled", False):
                if failed_type == "drive" and ("403" in message or "access_denied" in message.lower()):
                    box = QMessageBox(
                        QMessageBox.Icon.Warning,
                        tr("Google bloqueou o login padrão (Erro 403)"),
                        message,
                        parent=None,
                    )
                    btn_retry = box.addButton(tr("Configurar com meu Client ID"), QMessageBox.ButtonRole.AcceptRole)
                    btn_close = box.addButton(tr("Fechar"), QMessageBox.ButtonRole.RejectRole)
                    box.setDefaultButton(btn_retry)
                    box.setEscapeButton(btn_close)
                    box.exec()
                    if box.clickedButton() is btn_retry:
                        QTimer.singleShot(
                            0,
                            lambda n=failed_name: self._reopen_new_remote_with_options(
                                n, "drive", expand_drive_advanced=True
                            ),
                        )
                else:
                    QMessageBox.critical(None, tr("Falha na Configuração"), message)
