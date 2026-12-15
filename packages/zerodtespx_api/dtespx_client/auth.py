"""Authentication and credential storage for the dtespx_client package."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet

from .exceptions import AuthError


class CredentialStore:
    """Interface for storing and retrieving encrypted credentials."""

    def save(self, email: str, password: str) -> None:
        raise NotImplementedError

    def load(self) -> Optional[tuple[str, str]]:
        """Return (email, password) or None if not stored."""
        raise NotImplementedError

    def clear(self) -> None:
        raise NotImplementedError


class FernetCredentialStore(CredentialStore):
    """Fernet-encrypted file-based credential store."""

    def __init__(self, key_file: str | Path = "data/.secret.key"):
        self._key_file = Path(key_file)
        self._key: Optional[bytes] = None
        self._fernet: Optional[Fernet] = None

    def _load_key(self) -> bytes:
        """Load or generate the Fernet key file."""
        if self._key is not None:
            return self._key

        if self._key_file.exists():
            self._key = self._key_file.read_bytes()
        else:
            # Generate new key and set restrictive permissions
            self._key_file.parent.mkdir(parents=True, exist_ok=True)
            self._key = Fernet.generate_key()
            self._key_file.write_bytes(self._key)
            os.chmod(self._key_file, 0o600)

        self._fernet = Fernet(self._key)
        return self._key

    def save(self, email: str, password: str) -> None:
        """Encrypt and save credentials."""
        self._load_key()
        assert self._fernet is not None

        data = json.dumps({"email": email, "password": password}).encode("utf-8")
        encrypted = self._fernet.encrypt(data)
        self._key_file.with_suffix(".enc").write_bytes(encrypted)

    def load(self) -> Optional[tuple[str, str]]:
        """Load and decrypt credentials. Returns None if not found."""
        self._load_key()
        assert self._fernet is not None

        enc_file = self._key_file.with_suffix(".enc")
        if not enc_file.exists():
            return None

        try:
            encrypted = enc_file.read_bytes()
            decrypted = self._fernet.decrypt(encrypted)
            data = json.loads(decrypted.decode("utf-8"))
            return (data["email"], data["password"])
        except Exception:
            return None

    def clear(self) -> None:
        """Remove stored credentials."""
        enc_file = self._key_file.with_suffix(".enc")
        if enc_file.exists():
            enc_file.unlink()


class AuthManager:
    """Manages authentication state and auto-relogin."""

    def __init__(
        self,
        credential_store: Optional[CredentialStore] = None,
    ):
        self._token: Optional[str] = None
        self._email: Optional[str] = None
        self._password: Optional[str] = None
        self._store = credential_store

    @property
    def token(self) -> Optional[str]:
        return self._token

    @property
    def email(self) -> Optional[str]:
        return self._email

    def set_token(self, token: str) -> None:
        self._token = token

    def set_credentials(self, email: str, password: str) -> None:
        """Set credentials for auto-relogin. Optionally persist them."""
        self._email = email
        self._password = password
        if self._store:
            self._store.save(email, password)

    def load_credentials(self) -> bool:
        """Load credentials from store. Returns True if found."""
        if not self._store:
            return False
        creds = self._store.load()
        if creds:
            self._email, self._password = creds
            return True
        return False

    def clear_credentials(self) -> None:
        """Clear stored credentials."""
        self._email = None
        self._password = None
        if self._store:
            self._store.clear()

    async def relogin(self, login_func) -> bool:
        """Attempt auto-relogin using stored credentials."""
        if not self._email or not self._password:
            return False
        try:
            token = await login_func(self._email, self._password)
            self._token = token
            return True
        except Exception:
            return False