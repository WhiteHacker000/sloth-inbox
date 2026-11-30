import os

from cryptography.fernet import Fernet, InvalidToken


class SecretEncryptionError(RuntimeError):
    pass


def get_fernet(encryption_key: str) -> Fernet:
    key = encryption_key.strip() or os.getenv("SLOTH_ENCRYPTION_KEY", "").strip()
    if not key:
        raise SecretEncryptionError(
            "SLOTH_ENCRYPTION_KEY is required to store Gmail or BYOK credentials."
        )
    try:
        return Fernet(key.encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise SecretEncryptionError(
            "SLOTH_ENCRYPTION_KEY must be a valid Fernet key."
        ) from exc


def encrypt_secret(value: str, encryption_key: str) -> str:
    if not value:
        raise SecretEncryptionError("Cannot encrypt an empty credential.")
    return get_fernet(encryption_key).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str, encryption_key: str) -> str:
    try:
        return get_fernet(encryption_key).decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, ValueError) as exc:
        raise SecretEncryptionError("A stored credential could not be decrypted.") from exc
