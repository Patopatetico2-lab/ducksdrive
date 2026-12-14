"""
ducksdrive/ui/new_remote_dialog.py - Wizard dialog for creating a new Rclone cloud remote.
"""

import json
import os
import re
from typing import Optional

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ducksdrive.core.rclone_config import S3_PROVIDER_PRESETS, SUPPORTED_REMOTE_TYPES
from ducksdrive.core.rclone_settings import apply_app_theme, load_config
from ducksdrive.i18n import tr


def parse_oauth_token_json(raw: str) -> Optional[str]:
    """
    Parses a pasted rclone OAuth token JSON string (plain JSON, `token = {...}`, or
    `rclone authorize` output wrapped in `---> ... <---`) and returns compact JSON, or None.
    """
    cleaned = re.sub(r"^\s*token\s*=\s*", "", (raw or "").strip(), flags=re.IGNORECASE)
    if not cleaned:
        return None
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    candidate = cleaned[start : end + 1]
    try:
        obj = json.loads(candidate)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict) or not (obj.get("access_token") or obj.get("refresh_token")):
        return None
    return json.dumps(obj, separators=(",", ":"))


class NewRemoteDialog(QDialog):
    """Dialog to gather details for creating a new rclone remote with conditional parameters for non-OAuth providers."""

    def __init__(self, parent: Optional[QWidget] = None, existing_names: Optional[list[str]] = None) -> None:
        super().__init__(parent)
        # Names already configured, listed by the caller in the background (no subprocess here)
        self._existing_names = list(existing_names or [])
        self.setWindowTitle(tr("Configurar Nova Nuvem"))
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText(tr("ex: meu_drive"))

        self.type_combo = QComboBox()
        for provider in SUPPORTED_REMOTE_TYPES:
            self.type_combo.addItem(tr(provider["label"]), provider["type"])
        self.type_combo.currentIndexChanged.connect(self._on_provider_changed)

        form.addRow(tr("Nome da Nuvem:"), self.name_input)
        form.addRow(tr("Provedor:"), self.type_combo)

        # Conditional input container widget
        self.conditional_container = QWidget()
        self.conditional_layout = QFormLayout(self.conditional_container)
        self.conditional_layout.setContentsMargins(0, 0, 0, 0)

        # WebDAV URL field
        self.webdav_url_input = QLineEdit()
        self.webdav_url_input.setPlaceholderText("https://nextcloud.example.com/remote.php/dav/files/user/")
        self.conditional_layout.addRow(tr("URL WebDAV:"), self.webdav_url_input)

        # S3 Fields + Ready Presets
        self.s3_preset_combo = QComboBox()
        for label, prov_key, region_hint, endpoint_hint in S3_PROVIDER_PRESETS:
            self.s3_preset_combo.addItem(tr(label), prov_key)
        self.s3_preset_combo.currentIndexChanged.connect(self._on_s3_preset_changed)

        self.s3_key_input = QLineEdit()
        self.s3_key_input.setPlaceholderText("Access Key ID")
        self.s3_secret_input = QLineEdit()
        self.s3_secret_input.setPlaceholderText("Secret Access Key")
        self.s3_secret_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.s3_region_input = QLineEdit()
        self.s3_region_input.setPlaceholderText(tr("Vazio = us-east-1 / auto; ou ex: sa-east-1"))
        self.s3_endpoint_input = QLineEdit()
        self.s3_endpoint_input.setPlaceholderText(tr("Vazio = Amazon S3; ou endpoint MinIO/Wasabi/etc."))
        self.conditional_layout.addRow(tr("Preset S3:"), self.s3_preset_combo)
        self.conditional_layout.addRow(tr("S3 Access Key:"), self.s3_key_input)
        self.conditional_layout.addRow(tr("S3 Secret Key:"), self.s3_secret_input)
        self.conditional_layout.addRow(tr("S3 Region:"), self.s3_region_input)
        self.conditional_layout.addRow(tr("S3 Endpoint:"), self.s3_endpoint_input)

        # Backblaze B2 Fields
        self.b2_account_input = QLineEdit()
        self.b2_account_input.setPlaceholderText("keyID (Application Key ID)")
        self.b2_key_input = QLineEdit()
        self.b2_key_input.setPlaceholderText("applicationKey")
        self.b2_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.conditional_layout.addRow(tr("B2 Key ID (Account):"), self.b2_account_input)
        self.conditional_layout.addRow(tr("B2 Application Key:"), self.b2_key_input)

        # Mega Fields
        self.mega_user_input = QLineEdit()
        self.mega_user_input.setPlaceholderText("email@example.com")
        self.mega_pass_input = QLineEdit()
        self.mega_pass_input.setPlaceholderText(tr("Password"))
        self.mega_pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.conditional_layout.addRow(tr("Mega Email:"), self.mega_user_input)
        self.conditional_layout.addRow(tr("Mega Password:"), self.mega_pass_input)

        # Proton Drive Fields
        self.proton_user_input = QLineEdit()
        self.proton_user_input.setPlaceholderText("usuario@proton.me")
        self.proton_pass_input = QLineEdit()
        self.proton_pass_input.setPlaceholderText(tr("Password"))
        self.proton_pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.proton_2fa_input = QLineEdit()
        self.proton_2fa_input.setPlaceholderText(tr("Opcional (código 2FA de 6 dígitos, se ativado)"))
        self.conditional_layout.addRow(tr("Usuário Proton:"), self.proton_user_input)
        self.conditional_layout.addRow(tr("Senha Proton:"), self.proton_pass_input)
        self.conditional_layout.addRow(tr("Código 2FA (Opcional):"), self.proton_2fa_input)

        # FTP / SFTP / SMB Fields
        self.ftp_host_input = QLineEdit()
        self.ftp_host_input.setPlaceholderText(tr("ftp.example.com ou ip"))
        self.ftp_user_input = QLineEdit()
        self.ftp_user_input.setPlaceholderText(tr("Username"))
        self.ftp_pass_input = QLineEdit()
        self.ftp_pass_input.setPlaceholderText(tr("Password"))
        self.ftp_pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.smb_domain_input = QLineEdit()
        self.smb_domain_input.setPlaceholderText("WORKGROUP")
        self.conditional_layout.addRow(tr("Host:"), self.ftp_host_input)
        self.conditional_layout.addRow(tr("User:"), self.ftp_user_input)
        self.conditional_layout.addRow(tr("Password:"), self.ftp_pass_input)
        self.conditional_layout.addRow(tr("Domínio SMB (Opcional):"), self.smb_domain_input)

        # Google Drive Authentication Modes & Custom OAuth Credentials (Anti Rate-Limit)
        self.drive_auth_mode_combo = QComboBox()
        self.drive_auth_mode_combo.addItem(tr("OAuth no Navegador (Client ID próprio recomendado)"), "oauth")
        self.drive_auth_mode_combo.addItem(tr("Client ID + Token OAuth Manual (sem navegador)"), "token")
        self.drive_auth_mode_combo.addItem(tr("Conta de Serviço — Service Account JSON (sem navegador)"), "service_account")
        self.drive_auth_mode_combo.currentIndexChanged.connect(self._on_drive_auth_mode_changed)

        self.drive_client_id_input = QLineEdit()
        self.drive_client_id_input.setPlaceholderText(tr("Opcional — ex: 123456-abc.apps.googleusercontent.com"))
        self.drive_client_secret_input = QLineEdit()
        self.drive_client_secret_input.setPlaceholderText(tr("Opcional — ex: GOCSPX-..."))
        self.drive_client_secret_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.drive_client_id_input.textChanged.connect(self._update_drive_ui_state)
        self.drive_client_secret_input.textChanged.connect(self._update_drive_ui_state)

        self.drive_token_input = QLineEdit()
        self.drive_token_input.setPlaceholderText(
            '{"access_token":"...","token_type":"Bearer","refresh_token":"...","expiry":"..."}'
        )

        self.drive_sa_container = QWidget()
        sa_row = QHBoxLayout(self.drive_sa_container)
        sa_row.setContentsMargins(0, 0, 0, 0)
        sa_row.setSpacing(6)
        self.drive_sa_file_input = QLineEdit()
        self.drive_sa_file_input.setPlaceholderText(tr("/caminho/para/service-account.json"))
        self.btn_drive_sa_browse = QPushButton(tr("Procurar..."))
        self.btn_drive_sa_browse.clicked.connect(self._on_browse_service_account)
        sa_row.addWidget(self.drive_sa_file_input, 1)
        sa_row.addWidget(self.btn_drive_sa_browse)

        self.drive_auth_hint_widget = QWidget()
        hint_col = QVBoxLayout(self.drive_auth_hint_widget)
        hint_col.setContentsMargins(0, 0, 0, 0)
        hint_col.setSpacing(4)
        self.drive_auth_hint_label = QLabel()
        self.drive_auth_hint_label.setWordWrap(True)
        hint_col.addWidget(self.drive_auth_hint_label)

        drive_actions_row = QHBoxLayout()
        drive_actions_row.setContentsMargins(0, 0, 0, 0)
        self.btn_drive_copy_auth_cmd = QPushButton(tr("Copiar comando rclone authorize"))
        self.btn_drive_copy_auth_cmd.clicked.connect(self._copy_rclone_authorize_cmd)
        self.btn_drive_client_id_guide = QPushButton(tr("Como criar meu Client ID..."))
        self.btn_drive_client_id_guide.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://rclone.org/drive/#making-your-own-client-id"))
        )
        drive_actions_row.addWidget(self.btn_drive_copy_auth_cmd)
        drive_actions_row.addStretch()
        drive_actions_row.addWidget(self.btn_drive_client_id_guide)
        hint_col.addLayout(drive_actions_row)

        self.conditional_layout.addRow(tr("Método de Login:"), self.drive_auth_mode_combo)
        self.conditional_layout.addRow(tr("Client ID (Opcional):"), self.drive_client_id_input)
        self.conditional_layout.addRow(tr("Client Secret (Opcional):"), self.drive_client_secret_input)
        self.conditional_layout.addRow(tr("Token OAuth (JSON):"), self.drive_token_input)
        self.conditional_layout.addRow(tr("Arquivo JSON (Service Account):"), self.drive_sa_container)
        self.conditional_layout.addRow("", self.drive_auth_hint_widget)

        # Optional Remote Bucket / Subfolder (S3, B2, SMB, SFTP, FTP, WebDAV)
        self.remote_path_input = QLineEdit()
        self.remote_path_input.setPlaceholderText(tr("Opcional — ex: meu-bucket, Public ou Documentos"))
        self.conditional_layout.addRow(tr("Bucket / Subpasta Remota:"), self.remote_path_input)

        # Encrypted Vault (rclone crypt) Fields
        self.crypt_no_base_label = QLabel(
            tr("Configure primeiro uma nuvem base (Google Drive, OneDrive, S3, etc.) antes de criar um cofre criptografado.")
        )
        self.crypt_no_base_label.setWordWrap(True)
        self.crypt_no_base_label.setStyleSheet("color: #e67e22; font-size: 8.5pt; font-weight: bold;")

        self.crypt_base_combo = QComboBox()
        for existing in self._existing_names:
            clean_existing = existing.rstrip(":")
            if clean_existing:
                self.crypt_base_combo.addItem(clean_existing, clean_existing)
        self.crypt_base_combo.setEnabled(self.crypt_base_combo.count() > 0)

        self.crypt_folder_input = QLineEdit()
        self.crypt_folder_input.setText("Cofre")
        self.crypt_folder_input.setPlaceholderText(tr("ex: Cofre ou Backups/Seguro"))

        self.crypt_pass_input = QLineEdit()
        self.crypt_pass_input.setPlaceholderText(tr("Senha forte do cofre"))
        self.crypt_pass_input.setEchoMode(QLineEdit.EchoMode.Password)

        self.crypt_salt_input = QLineEdit()
        self.crypt_salt_input.setPlaceholderText(tr("Opcional (salt extra para maior segurança)"))
        self.crypt_salt_input.setEchoMode(QLineEdit.EchoMode.Password)

        self.crypt_filename_combo = QComboBox()
        self.crypt_filename_combo.addItem(tr("Padrão — criptografa nomes de arquivos e pastas (Recomendado)"), "standard")
        self.crypt_filename_combo.addItem(tr("Ofuscado — nomes ofuscados"), "obfuscate")
        self.crypt_filename_combo.addItem(tr("Desativado — apenas conteúdo criptografado"), "off")

        self.conditional_layout.addRow("", self.crypt_no_base_label)
        self.conditional_layout.addRow(tr("Nuvem Base:"), self.crypt_base_combo)
        self.conditional_layout.addRow(tr("Subpasta do Cofre:"), self.crypt_folder_input)
        self.conditional_layout.addRow(tr("Senha de Criptografia:"), self.crypt_pass_input)
        self.conditional_layout.addRow(tr("Salt (Senha 2 Opcional):"), self.crypt_salt_input)
        self.conditional_layout.addRow(tr("Criptografar Nomes:"), self.crypt_filename_combo)

        form.addRow(self.conditional_container)
        layout.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.addStretch()

        self.btn_cancel = QPushButton(tr("Cancelar"))
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_create = QPushButton(tr("Iniciar Autorização no Browser"))
        self.btn_create.setDefault(True)
        self.btn_create.setStyleSheet(
            "background-color: #3498db; color: white; border: none; padding: 8px 14px; border-radius: 4px; font-weight: bold;"
        )
        self.btn_create.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_create)
        layout.addLayout(btn_row)

        self._on_s3_preset_changed(0)
        self._on_provider_changed(0)
        self.apply_theme(str(load_config().get("theme") or "auto"))

    def apply_theme(self, theme_pref: Optional[str] = None) -> None:
        """Applies the active theme palette to the NewRemoteDialog."""
        active_pref = theme_pref or str(load_config().get("theme") or "auto")
        palette = apply_app_theme(active_pref)
        if palette is not None:
            self.setPalette(palette)
            for child in self.findChildren(QWidget):
                child.setPalette(palette)
            style_obj = self.style()
            if style_obj is not None:
                style_obj.unpolish(self)
                style_obj.polish(self)
            self.update()

    def _on_s3_preset_changed(self, index: int) -> None:
        if index < 0 or index >= len(S3_PROVIDER_PRESETS):
            return
        _label, prov_key, region_hint, endpoint_hint = S3_PROVIDER_PRESETS[index]
        self.s3_region_input.setPlaceholderText(tr(region_hint))
        if endpoint_hint:
            self.s3_endpoint_input.setPlaceholderText(endpoint_hint)
        else:
            self.s3_endpoint_input.setPlaceholderText(tr("Vazio = Amazon S3; ou endpoint MinIO/Wasabi/etc."))
        if prov_key == "Cloudflare" and not self.s3_region_input.text().strip():
            self.s3_region_input.setText("auto")
        elif prov_key == "Wasabi" and not self.s3_endpoint_input.text().strip():
            self.s3_endpoint_input.setText("s3.wasabisys.com")

    def _on_provider_changed(self, index: int) -> None:
        rtype = self.type_combo.currentData()
        all_fields = (
            self.webdav_url_input,
            self.s3_preset_combo,
            self.s3_key_input,
            self.s3_secret_input,
            self.s3_region_input,
            self.s3_endpoint_input,
            self.b2_account_input,
            self.b2_key_input,
            self.mega_user_input,
            self.mega_pass_input,
            self.proton_user_input,
            self.proton_pass_input,
            self.proton_2fa_input,
            self.ftp_host_input,
            self.ftp_user_input,
            self.ftp_pass_input,
            self.smb_domain_input,
            self.drive_auth_mode_combo,
            self.drive_client_id_input,
            self.drive_client_secret_input,
            self.drive_token_input,
            self.drive_sa_container,
            self.drive_auth_hint_widget,
            self.remote_path_input,
            self.crypt_no_base_label,
            self.crypt_base_combo,
            self.crypt_folder_input,
            self.crypt_pass_input,
            self.crypt_salt_input,
            self.crypt_filename_combo,
        )
        for field in all_fields:
            self.conditional_layout.setRowVisible(field, False)

        if rtype == "webdav":
            self.ftp_pass_input.setPlaceholderText(tr("Password"))
            self.remote_path_input.setPlaceholderText(tr("Opcional — subpasta remota (ex: Documentos)"))
            self.conditional_layout.setRowVisible(self.webdav_url_input, True)
            self.conditional_layout.setRowVisible(self.ftp_user_input, True)
            self.conditional_layout.setRowVisible(self.ftp_pass_input, True)
            self.conditional_layout.setRowVisible(self.remote_path_input, True)
            self.btn_create.setText(tr("Criar Nuvem WebDAV"))
        elif rtype == "s3":
            self.remote_path_input.setPlaceholderText(tr("Opcional — nome do bucket (ex: meu-bucket)"))
            for f in (
                self.s3_preset_combo,
                self.s3_key_input,
                self.s3_secret_input,
                self.s3_region_input,
                self.s3_endpoint_input,
                self.remote_path_input,
            ):
                self.conditional_layout.setRowVisible(f, True)
            self.btn_create.setText(tr("Criar Nuvem S3"))
        elif rtype == "b2":
            self.remote_path_input.setPlaceholderText(tr("Opcional — nome do bucket B2 (ex: meu-bucket)"))
            self.conditional_layout.setRowVisible(self.b2_account_input, True)
            self.conditional_layout.setRowVisible(self.b2_key_input, True)
            self.conditional_layout.setRowVisible(self.remote_path_input, True)
            self.btn_create.setText(tr("Criar Nuvem Backblaze B2"))
        elif rtype == "mega":
            self.conditional_layout.setRowVisible(self.mega_user_input, True)
            self.conditional_layout.setRowVisible(self.mega_pass_input, True)
            self.btn_create.setText(tr("Criar Nuvem Mega"))
        elif rtype == "protondrive":
            self.conditional_layout.setRowVisible(self.proton_user_input, True)
            self.conditional_layout.setRowVisible(self.proton_pass_input, True)
            self.conditional_layout.setRowVisible(self.proton_2fa_input, True)
            self.btn_create.setText(tr("Criar Nuvem Proton Drive"))
        elif rtype in ("ftp", "sftp", "smb"):
            if rtype == "sftp":
                self.ftp_pass_input.setPlaceholderText(tr("Opcional se usar chave SSH / ssh-agent"))
                self.ftp_host_input.setPlaceholderText(tr("ftp.example.com ou ip"))
                self.remote_path_input.setPlaceholderText(tr("Opcional — subpasta remota (ex: /dados)"))
            elif rtype == "smb":
                self.ftp_pass_input.setPlaceholderText(tr("Opcional para compartilhamento convidado"))
                self.ftp_host_input.setPlaceholderText(tr("nas.local ou 192.168.1.10"))
                self.remote_path_input.setPlaceholderText(tr("Opcional — compartilhamento (ex: Public)"))
            else:
                self.ftp_pass_input.setPlaceholderText(tr("Password"))
                self.ftp_host_input.setPlaceholderText(tr("ftp.example.com ou ip"))
                self.remote_path_input.setPlaceholderText(tr("Opcional — subpasta remota (ex: /public)"))
            self.conditional_layout.setRowVisible(self.ftp_host_input, True)
            self.conditional_layout.setRowVisible(self.ftp_user_input, True)
            self.conditional_layout.setRowVisible(self.ftp_pass_input, True)
            if rtype == "smb":
                self.conditional_layout.setRowVisible(self.smb_domain_input, True)
            self.conditional_layout.setRowVisible(self.remote_path_input, True)
            self.btn_create.setText(tr("Criar Nuvem %s") % rtype.upper())
        elif rtype == "crypt":
            has_base = self.crypt_base_combo.count() > 0
            self.conditional_layout.setRowVisible(self.crypt_no_base_label, not has_base)
            for f in (
                self.crypt_base_combo,
                self.crypt_folder_input,
                self.crypt_pass_input,
                self.crypt_salt_input,
                self.crypt_filename_combo,
            ):
                self.conditional_layout.setRowVisible(f, True)
            self.btn_create.setText(tr("Criar Cofre Criptografado"))
        else:
            if rtype == "drive":
                self._update_drive_ui_state()
            else:
                self.btn_create.setText(tr("Iniciar Autorização no Browser"))
        self.adjustSize()

    def _on_browse_service_account(self) -> None:
        initial = os.path.dirname(os.path.expanduser(self.drive_sa_file_input.text().strip())) or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("Selecionar JSON da Conta de Serviço"),
            initial,
            tr("Arquivos JSON (*.json);;Todos os arquivos (*)"),
        )
        if path:
            self.drive_sa_file_input.setText(path)

    def _copy_rclone_authorize_cmd(self) -> None:
        cid = self.drive_client_id_input.text().strip()
        cmd_text = f'rclone authorize "drive" "{cid}" "<CLIENT_SECRET>"' if cid else 'rclone authorize "drive"'
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(cmd_text)

    def _on_drive_auth_mode_changed(self, _index: int) -> None:
        if self.type_combo.currentData() != "drive":
            return
        self._update_drive_ui_state()
        self.adjustSize()

    def _update_drive_ui_state(self) -> None:
        if self.type_combo.currentData() != "drive":
            return
        mode = str(self.drive_auth_mode_combo.currentData() or "oauth")
        self.conditional_layout.setRowVisible(self.drive_auth_mode_combo, True)
        self.conditional_layout.setRowVisible(self.drive_auth_hint_widget, True)

        cid = self.drive_client_id_input.text().strip()
        csec = self.drive_client_secret_input.text().strip()

        if mode == "oauth":
            self.conditional_layout.setRowVisible(self.drive_client_id_input, True)
            self.conditional_layout.setRowVisible(self.drive_client_secret_input, True)
            self.conditional_layout.setRowVisible(self.drive_token_input, False)
            self.conditional_layout.setRowVisible(self.drive_sa_container, False)
            self.btn_drive_copy_auth_cmd.setVisible(False)
            self.btn_drive_client_id_guide.setVisible(True)
            if cid and csec:
                self.drive_auth_hint_label.setText(
                    tr(
                        "✓ Seu Client ID próprio será usado na autorização do navegador (o Google exige aprovar sua conta 1 vez para gerar o token). Se der Erro 403: adicione seu e-mail em 'Usuários de teste' na Tela de permissão OAuth."
                    )
                )
                self.drive_auth_hint_label.setStyleSheet("font-size: 8.5pt; font-weight: bold; color: #27ae60;")
                self.btn_create.setText(tr("Autorizar com meu Client ID"))
            elif bool(cid) != bool(csec):
                self.drive_auth_hint_label.setText(
                    tr("⚠️ Informe tanto o Google Client ID quanto o Client Secret (ou deixe ambos em branco).")
                )
                self.drive_auth_hint_label.setStyleSheet("font-size: 8.5pt; font-weight: bold; color: #e67e22;")
                self.btn_create.setText(tr("Iniciar Autorização no Browser"))
            else:
                self.drive_auth_hint_label.setText(
                    tr(
                        "⚠️ Sem Client ID próprio, o login usa o Client ID compartilhado do Rclone (sujeito a erro 403 / rate-limit). Informe seu Client ID e Secret acima ou use Token Manual / Service Account."
                    )
                )
                self.drive_auth_hint_label.setStyleSheet("font-size: 8.5pt; font-weight: bold; color: #e67e22;")
                self.btn_create.setText(tr("Iniciar Autorização no Browser"))
        elif mode == "token":
            self.conditional_layout.setRowVisible(self.drive_client_id_input, True)
            self.conditional_layout.setRowVisible(self.drive_client_secret_input, True)
            self.conditional_layout.setRowVisible(self.drive_token_input, True)
            self.conditional_layout.setRowVisible(self.drive_sa_container, False)
            self.btn_drive_copy_auth_cmd.setVisible(True)
            self.btn_drive_client_id_guide.setVisible(True)
            self.drive_auth_hint_label.setText(
                tr(
                    "Crie a nuvem sem abrir o navegador: cole o JSON do token obtido com 'rclone authorize' ou copiado de um rclone.conf existente."
                )
            )
            self.drive_auth_hint_label.setStyleSheet("font-size: 8.5pt;")
            self.btn_create.setText(tr("Criar Nuvem Google Drive"))
        else:
            self.conditional_layout.setRowVisible(self.drive_client_id_input, False)
            self.conditional_layout.setRowVisible(self.drive_client_secret_input, False)
            self.conditional_layout.setRowVisible(self.drive_token_input, False)
            self.conditional_layout.setRowVisible(self.drive_sa_container, True)
            self.btn_drive_copy_auth_cmd.setVisible(False)
            self.btn_drive_client_id_guide.setVisible(False)
            self.drive_auth_hint_label.setText(
                tr(
                    "Autenticação direta sem navegador usando um arquivo JSON de Conta de Serviço (Service Account) do Google Cloud. Compartilhe as pastas/Drives com o e-mail da conta de serviço."
                )
            )
            self.drive_auth_hint_label.setStyleSheet("font-size: 8.5pt;")
            self.btn_create.setText(tr("Criar Nuvem Google Drive"))

    def accept(self) -> None:
        name = self.name_input.text().strip().rstrip(":")
        if not name:
            QMessageBox.warning(self, tr("Erro de Input"), tr("O nome da nuvem não pode estar vazio."))
            return

        if not re.match(r"^[A-Za-z0-9_-]+$", name):
            QMessageBox.warning(
                self,
                tr("Erro de Input"),
                tr("O nome da nuvem só pode conter letras, números, '-' e '_'."),
            )
            return

        if name in self._existing_names:
            QMessageBox.warning(self, tr("Erro de Duplicado"), tr("Já existe uma nuvem com o nome '%s'.") % name)
            return

        rtype = self.type_combo.currentData()
        missing_msg = tr("Por favor, preencha todos os campos obrigatórios do provedor selecionado.")
        if rtype == "webdav":
            if not (self.webdav_url_input.text().strip() and self.ftp_user_input.text().strip() and self.ftp_pass_input.text().strip("\r\n")):
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "s3":
            if not (self.s3_key_input.text().strip() and self.s3_secret_input.text().strip("\r\n")):
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "b2":
            if not (self.b2_account_input.text().strip() and self.b2_key_input.text().strip("\r\n")):
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "mega":
            if not (self.mega_user_input.text().strip() and self.mega_pass_input.text().strip("\r\n")):
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "protondrive":
            if not (self.proton_user_input.text().strip() and self.proton_pass_input.text().strip("\r\n")):
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "ftp":
            if not (self.ftp_host_input.text().strip() and self.ftp_user_input.text().strip() and self.ftp_pass_input.text().strip("\r\n")):
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "sftp":
            if not (self.ftp_host_input.text().strip() and self.ftp_user_input.text().strip()):
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "smb":
            if not self.ftp_host_input.text().strip():
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "crypt":
            if self.crypt_base_combo.count() == 0:
                QMessageBox.warning(
                    self,
                    tr("Erro de Input"),
                    tr("Configure primeiro uma nuvem base antes de criar um cofre criptografado."),
                )
                return
            if not self.crypt_pass_input.text().strip("\r\n"):
                QMessageBox.warning(self, tr("Erro de Input"), missing_msg)
                return
        elif rtype == "drive":
            mode = str(self.drive_auth_mode_combo.currentData() or "oauth")
            if mode in ("oauth", "token"):
                cid = self.drive_client_id_input.text().strip()
                csec = self.drive_client_secret_input.text().strip()
                if bool(cid) != bool(csec):
                    QMessageBox.warning(
                        self,
                        tr("Credenciais Incompletas"),
                        tr("Informe tanto o Google Client ID quanto o Client Secret (ou deixe ambos em branco)."),
                    )
                    return
            if mode == "token":
                if parse_oauth_token_json(self.drive_token_input.text()) is None:
                    QMessageBox.warning(
                        self,
                        tr("Erro de Input"),
                        tr("Informe um Token OAuth JSON válido (contendo 'access_token' ou 'refresh_token')."),
                    )
                    return
            elif mode == "service_account":
                sa_path = os.path.abspath(os.path.expanduser(self.drive_sa_file_input.text().strip()))
                if not self.drive_sa_file_input.text().strip() or not os.path.isfile(sa_path):
                    QMessageBox.warning(
                        self,
                        tr("Erro de Input"),
                        tr("Selecione um arquivo JSON válido da Conta de Serviço (Service Account)."),
                    )
                    return
                try:
                    with open(sa_path, "r", encoding="utf-8") as f:
                        sa_data = json.load(f)
                except Exception:
                    QMessageBox.warning(
                        self,
                        tr("Erro de Input"),
                        tr("O arquivo selecionado não é um JSON válido."),
                    )
                    return
                if not isinstance(sa_data, dict):
                    QMessageBox.warning(
                        self,
                        tr("Erro de Input"),
                        tr("O arquivo selecionado não é um JSON válido."),
                    )
                    return
                if ("installed" in sa_data or "web" in sa_data) and sa_data.get("type") != "service_account":
                    QMessageBox.warning(
                        self,
                        tr("Erro de Input"),
                        tr(
                            "Este arquivo JSON é de credenciais OAuth (Client ID/Secret), não de Conta de Serviço. Use o modo 'OAuth no Navegador' ou 'Token OAuth Manual'."
                        ),
                    )
                    return
                if sa_data.get("type") != "service_account":
                    QMessageBox.warning(
                        self,
                        tr("Erro de Input"),
                        tr("O arquivo JSON selecionado não possui \"type\": \"service_account\"."),
                    )
                    return

        super().accept()

    def get_remote_path(self) -> str:
        """Returns the optional remote bucket or subfolder configured in the wizard."""
        rtype = str(self.type_combo.currentData() or "")
        if rtype in ("s3", "b2", "smb", "sftp", "ftp", "webdav"):
            return self.remote_path_input.text().strip().strip("/")
        return ""

    def get_data(self) -> tuple[str, str, dict[str, str]]:
        rtype = str(self.type_combo.currentData() or "")
        extra_params: dict[str, str] = {}
        if rtype == "webdav":
            url = self.webdav_url_input.text().strip()
            user = self.ftp_user_input.text().strip()
            password = self.ftp_pass_input.text().strip("\r\n")
            extra_params["vendor"] = "other"
            if url:
                extra_params["url"] = url
            if user:
                extra_params["user"] = user
            if password:
                extra_params["pass"] = password
        elif rtype == "s3":
            key = self.s3_key_input.text().strip()
            secret = self.s3_secret_input.text().strip("\r\n")
            region = self.s3_region_input.text().strip()
            endpoint = self.s3_endpoint_input.text().strip()
            preset_provider = str(self.s3_preset_combo.currentData() or "AWS")
            # A custom endpoint needs provider "Other" if AWS was left selected; otherwise honor explicit preset
            if preset_provider == "AWS" and endpoint:
                preset_provider = "Other"
            extra_params["provider"] = preset_provider
            if key:
                extra_params["access_key_id"] = key
            if secret:
                extra_params["secret_access_key"] = secret
            if region:
                extra_params["region"] = region
            if endpoint:
                extra_params["endpoint"] = endpoint
        elif rtype == "b2":
            account = self.b2_account_input.text().strip()
            key = self.b2_key_input.text().strip("\r\n")
            if account:
                extra_params["account"] = account
            if key:
                extra_params["key"] = key
        elif rtype == "mega":
            user = self.mega_user_input.text().strip()
            password = self.mega_pass_input.text().strip("\r\n")
            if user:
                extra_params["user"] = user
            if password:
                extra_params["pass"] = password
        elif rtype == "protondrive":
            user = self.proton_user_input.text().strip()
            password = self.proton_pass_input.text().strip("\r\n")
            twofa = self.proton_2fa_input.text().strip()
            if user:
                extra_params["username"] = user
            if password:
                extra_params["password"] = password
            if twofa:
                extra_params["2fa"] = twofa
        elif rtype in ("ftp", "sftp", "smb"):
            host = self.ftp_host_input.text().strip()
            user = self.ftp_user_input.text().strip()
            password = self.ftp_pass_input.text().strip("\r\n")
            if host:
                extra_params["host"] = host
            if user:
                extra_params["user"] = user
            if password:
                extra_params["pass"] = password
            if rtype == "smb":
                domain = self.smb_domain_input.text().strip()
                if domain:
                    extra_params["domain"] = domain
        elif rtype == "drive":
            mode = str(self.drive_auth_mode_combo.currentData() or "oauth")
            if mode in ("oauth", "token"):
                cid = self.drive_client_id_input.text().strip()
                csec = self.drive_client_secret_input.text().strip()
                if cid and csec:
                    extra_params["client_id"] = cid
                    extra_params["client_secret"] = csec
            if mode == "token":
                parsed_tok = parse_oauth_token_json(self.drive_token_input.text())
                if parsed_tok is not None:
                    extra_params["token"] = parsed_tok
            elif mode == "service_account":
                raw_sa = self.drive_sa_file_input.text().strip()
                if raw_sa:
                    extra_params["service_account_file"] = os.path.abspath(os.path.expanduser(raw_sa))
        elif rtype == "crypt":
            base_remote = str(
                self.crypt_base_combo.currentData() or self.crypt_base_combo.currentText() or ""
            ).strip().rstrip(":")
            subfolder = self.crypt_folder_input.text().strip().strip("/")
            extra_params["remote"] = f"{base_remote}:{subfolder}" if subfolder else f"{base_remote}:"
            extra_params["password"] = self.crypt_pass_input.text().strip("\r\n")
            salt = self.crypt_salt_input.text().strip("\r\n")
            if salt:
                extra_params["password2"] = salt
            fn_mode = str(self.crypt_filename_combo.currentData() or "standard")
            extra_params["filename_encryption"] = fn_mode
            extra_params["directory_name_encryption"] = "false" if fn_mode == "off" else "true"
        return self.name_input.text().strip().rstrip(":"), rtype, extra_params
