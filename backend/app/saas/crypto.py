import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import settings

CIPHERTEXT_PREFIX = "enc:v1:"
_DEV_FALLBACK_SEED = "fli-local-dev-only-key-do-not-use-in-prod"


class SecretDecryptionError(ValueError):
    """Wird ausgelöst, wenn ein gespeicherter Token nicht entschlüsselt werden kann."""


def _derive_fernet_key(raw_key: str) -> bytes:
    cleaned = raw_key.strip()
    if len(cleaned) == 44:
        try:
            decoded = base64.urlsafe_b64decode(cleaned.encode("ascii"))
            if len(decoded) == 32:
                return cleaned.encode("ascii")
        except Exception:
            pass
    digest = hashlib.sha256(cleaned.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


class SecretVaultService:
    """
    Authentifizierte symmetrische Verschlüsselung (Fernet / AES-128-CBC + HMAC-SHA256)
    mit MultiFernet-Schlüsselrotation für sensible Mandanten-Secrets
    (tenants.hubspot_token_encrypted, Webhook-Signing-Secrets).
    """

    def __init__(self, raw_keys: str | None = None) -> None:
        effective = (raw_keys if raw_keys is not None else settings.app_encryption_key) or ""
        key_parts = [k.strip() for k in effective.split(",") if k.strip()]

        if not key_parts:
            env = settings.app_env.strip().lower()
            if env in {"prod", "production", "staging"}:
                raise RuntimeError(
                    "APP_ENCRYPTION_KEY muss in Staging/Produktion zwingend gesetzt sein."
                )
            key_parts = [_DEV_FALLBACK_SEED]

        fernets = [Fernet(_derive_fernet_key(part)) for part in key_parts]
        self._cipher = MultiFernet(fernets)

    def encrypt_secret(self, plaintext: str) -> str:
        cleaned = plaintext.strip()
        if not cleaned:
            raise ValueError("Zu verschlüsselndes Secret darf nicht leer sein.")
        token = self._cipher.encrypt(cleaned.encode("utf-8")).decode("ascii")
        return f"{CIPHERTEXT_PREFIX}{token}"

    def decrypt_secret(self, ciphertext: str) -> str:
        if not ciphertext or not ciphertext.startswith(CIPHERTEXT_PREFIX):
            raise SecretDecryptionError("Ungültiges Verschlüsselungsformat.")
        raw_token = ciphertext[len(CIPHERTEXT_PREFIX) :].encode("ascii")
        try:
            return self._cipher.decrypt(raw_token).decode("utf-8")
        except InvalidToken as exc:
            raise SecretDecryptionError(
                "Secret konnte nicht entschlüsselt werden (falscher APP_ENCRYPTION_KEY)."
            ) from exc
