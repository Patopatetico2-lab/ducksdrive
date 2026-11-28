"""
ducksdrive/system/keyring_manager.py - Linux Secret Service / Keyring integration for DucksDrive.

Part of DucksDrive: Modern Rclone GUI & Cloud Drive Client for Linux.
Official Website: https://patopatetico2-lab.github.io/ducksdrive/
Source Repository: https://github.com/Patopatetico2-lab/ducksdrive

Integrates with the Linux Desktop Secret Service API (GNOME Keyring, KWallet, KeePassXC)
via `secret-tool` to securely store and retrieve the Rclone configuration encryption password,
allowing `--password-command` to decrypt `rclone.conf` without hardcoded master keys on disk.
"""

import logging
import os
import shutil
import subprocess
from typing import Optional

from ducksdrive.core.rclone_config import _get_default_rclone_conf_path, get_clean_env, get_rclone_conf_path, get_rclone_path
from ducksdrive.i18n import tr

logger = logging.getLogger(__name__)

DEFAULT_SERVICE = "ducksdrive"
DEFAULT_USER = "rclone"
DEFAULT_LABEL = "DucksDrive Rclone Configuration Password"
_RCLONE_PASS_CMD_ENV = "sh -c 'printf \"%s\\n\" \"$DUCKSDRIVE_RC_PASS\"'"
_RCLONE_CHANGE_PASS_CMD_ENV = (
    "sh -c 'if [ \"${RCLONE_PASSWORD_CHANGE:-}\" = \"1\" ]; "
    "then printf \"%s\\n\" \"$DUCKSDRIVE_NEW_PASS\"; "
    "else printf \"%s\\n\" \"$DUCKSDRIVE_OLD_PASS\"; fi'"
)


def is_keyring_available() -> bool:
    """Checks whether the `secret-tool` utility is available on this system."""
    return shutil.which("secret-tool") is not None


def is_rclone_conf_encrypted() -> bool:
    """Checks whether the active rclone.conf file appears to be encrypted by rclone."""
    conf_path = _get_default_rclone_conf_path()
    if not os.path.isfile(conf_path):
        return False
    try:
        with open(conf_path, "r", encoding="utf-8", errors="ignore") as f:
            for _ in range(10):
                line = f.readline()
                if not line:
                    break
                upper = line.upper()
                if "RCLONE_ENCRYPT" in upper or "RCLONE ENCRYPTED" in upper:
                    return True
    except OSError:
        pass
    return False


def get_password_command(service: str = DEFAULT_SERVICE, user: str = DEFAULT_USER) -> str:
    """Returns the shell command string to be passed to rclone's `--password-command` flag."""
    return f"secret-tool lookup service {service} user {user}"


def store_rclone_password(
    password: str,
    service: str = DEFAULT_SERVICE,
    user: str = DEFAULT_USER,
    label: str = DEFAULT_LABEL,
) -> bool:
    """
    Stores the configuration password in the system keyring via `secret-tool store`.

    Args:
        password: The master password to store.
        service: Secret service identifier attribute.
        user: Username attribute.
        label: Human-readable display label in the desktop keyring manager.

    Returns:
        bool: True if stored successfully, False otherwise.
    """
    tool = shutil.which("secret-tool")
    if not tool:
        logger.warning("secret-tool not found; cannot store password in system keyring.")
        return False

    cmd = [tool, "store", f"--label={label}", "service", service, "user", user]
    try:
        proc = subprocess.run(
            cmd,
            input=password,
            text=True,
            capture_output=True,
            timeout=5,
            env=get_clean_env(include_keyring=False),
        )
        if proc.returncode == 0:
            logger.info("Successfully stored rclone password in system keyring.")
            return True
        logger.warning("Failed to store password in keyring (exit code %d): %s", proc.returncode, proc.stderr.strip())
    except Exception as exc:
        logger.error("Error executing secret-tool store: %s", exc)
    return False


def get_rclone_password(service: str = DEFAULT_SERVICE, user: str = DEFAULT_USER) -> Optional[str]:
    """
    Retrieves the configuration password from the system keyring via `secret-tool lookup`.

    Returns:
        Optional[str]: The decrypted password, or None if not found or on error.
    """
    tool = shutil.which("secret-tool")
    if not tool:
        return None

    cmd = [tool, "lookup", "service", service, "user", user]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=5,
            env=get_clean_env(include_keyring=False),
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout.strip()
    except Exception as exc:
        logger.debug("Error looking up password in keyring: %s", exc)
    return None


def clear_rclone_password(service: str = DEFAULT_SERVICE, user: str = DEFAULT_USER) -> bool:
    """
    Clears the configuration password from the system keyring via `secret-tool clear`.

    Returns:
        bool: True if cleared successfully, False otherwise.
    """
    tool = shutil.which("secret-tool")
    if not tool:
        return False

    cmd = [tool, "clear", "service", service, "user", user]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=5,
            env=get_clean_env(include_keyring=False),
        )
        return proc.returncode == 0
    except Exception as exc:
        logger.error("Error clearing password from keyring: %s", exc)
    return False


def _ensure_rclone_conf_backup(conf_path: str) -> None:
    """Creates a one-time `.bak` copy of `rclone.conf` before modifying encryption state."""
    bak_path = f"{conf_path}.bak"
    if os.path.isfile(conf_path) and not os.path.exists(bak_path):
        try:
            shutil.copy2(conf_path, bak_path)
        except Exception as exc:
            logger.warning("Failed to create backup of %s: %s", conf_path, exc)


def verify_rclone_conf_password(password: str) -> tuple[bool, str]:
    """
    Validates that `password` decrypts the active encrypted `rclone.conf` using
    `rclone config encryption check` without exposing the secret in process argv.
    """
    if not password:
        return False, tr("A senha não pode estar vazia.")
    try:
        rclone_bin = get_rclone_path()
    except FileNotFoundError as exc:
        return False, tr(str(exc))

    env = get_clean_env(include_keyring=False)
    env["DUCKSDRIVE_RC_PASS"] = password
    env["RCLONE_PASSWORD_COMMAND"] = _RCLONE_PASS_CMD_ENV
    try:
        proc = subprocess.run(
            [rclone_bin, "config", "encryption", "check"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=8,
            env=env,
        )
        if proc.returncode == 0:
            return True, tr("Senha validada com sucesso.")
        err = (proc.stderr or proc.stdout or "").strip() or (tr("Código de erro: %d") % proc.returncode)
        return False, tr("A senha informada não descriptografa o arquivo rclone.conf:\n%s") % err
    except Exception as exc:
        return False, str(exc)


def encrypt_rclone_conf(new_password: str, old_password: Optional[str] = None) -> tuple[bool, str]:
    """
    Encrypts an unencrypted `rclone.conf` (or rotates an existing password when `old_password` is given)
    using `rclone config encryption set` and env-backed `RCLONE_PASSWORD_COMMAND`.
    """
    if not new_password:
        return False, tr("A senha não pode estar vazia.")
    conf_path = get_rclone_conf_path()
    if not os.path.isfile(conf_path):
        return False, tr("Arquivo rclone.conf não encontrado.")
    if old_password is None and is_rclone_conf_encrypted():
        return False, tr("O arquivo rclone.conf já está criptografado.")
    try:
        rclone_bin = get_rclone_path()
    except FileNotFoundError as exc:
        return False, tr(str(exc))

    _ensure_rclone_conf_backup(conf_path)
    env = get_clean_env(include_keyring=False)
    if old_password is not None:
        env["DUCKSDRIVE_OLD_PASS"] = old_password
        env["DUCKSDRIVE_NEW_PASS"] = new_password
        env["RCLONE_PASSWORD_COMMAND"] = _RCLONE_CHANGE_PASS_CMD_ENV
    else:
        env["DUCKSDRIVE_RC_PASS"] = new_password
        env["RCLONE_PASSWORD_COMMAND"] = _RCLONE_PASS_CMD_ENV

    try:
        proc = subprocess.run(
            [rclone_bin, "config", "encryption", "set"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
        if proc.returncode == 0:
            from ducksdrive.core import rclone_config
            rclone_config._REMOTE_NAMES_CACHE = None
            return True, tr("Arquivo rclone.conf criptografado com sucesso!")
        err = (proc.stderr or proc.stdout or "").strip() or (tr("Código de erro: %d") % proc.returncode)
        return False, tr("Falha ao criptografar rclone.conf:\n%s") % err
    except Exception as exc:
        return False, str(exc)


def decrypt_rclone_conf(current_password: str) -> tuple[bool, str]:
    """
    Removes encryption from `rclone.conf` via `rclone config encryption remove`
    so the config remains accessible after removing the keyring password.
    """
    if not current_password:
        return False, tr("A senha não pode estar vazia.")
    conf_path = get_rclone_conf_path()
    if not os.path.isfile(conf_path):
        return False, tr("Arquivo rclone.conf não encontrado.")
    try:
        rclone_bin = get_rclone_path()
    except FileNotFoundError as exc:
        return False, tr(str(exc))

    _ensure_rclone_conf_backup(conf_path)
    env = get_clean_env(include_keyring=False)
    env["DUCKSDRIVE_RC_PASS"] = current_password
    env["RCLONE_PASSWORD_COMMAND"] = _RCLONE_PASS_CMD_ENV
    try:
        proc = subprocess.run(
            [rclone_bin, "config", "encryption", "remove"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
        if proc.returncode == 0:
            from ducksdrive.core import rclone_config
            rclone_config._REMOTE_NAMES_CACHE = None
            return True, tr("Criptografia removida do arquivo rclone.conf com sucesso.")
        err = (proc.stderr or proc.stdout or "").strip() or (tr("Código de erro: %d") % proc.returncode)
        return False, tr("Falha ao descriptografar rclone.conf:\n%s") % err
    except Exception as exc:
        return False, str(exc)
