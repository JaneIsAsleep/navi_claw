"""Authenticated encryption for POSIX campus sessions; key stays outside the checkout."""
import os
from pathlib import Path
import sys
import tempfile

from cryptography.fernet import Fernet


PREFIX = b"FERNET\0"


def user_key_directory():
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Navi"
    root = os.environ.get("XDG_DATA_HOME")
    return (Path(root) if root and Path(root).is_absolute() else Path.home() / ".local/share") / "navi"


def session_key(create=False):
    directory = user_key_directory()
    path = directory / "campus-session.key"
    if create and not path.exists():
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        directory.chmod(0o700)
        # Publish a complete key atomically without replacing a key created by
        # another Navi checkout. Never regenerate a key while decrypting.
        descriptor, temporary = tempfile.mkstemp(prefix=".campus-key-", dir=directory)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(Fernet.generate_key())
            os.chmod(temporary, 0o600)
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)
    key = path.read_bytes()
    if os.name != "nt":
        directory.chmod(0o700)
        path.chmod(0o600)
    return key


def protect(raw):
    return PREFIX + Fernet(session_key(create=True)).encrypt(raw)


def unprotect(payload):
    return Fernet(session_key()).decrypt(payload[len(PREFIX):])
