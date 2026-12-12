"""No command to print credentials. Only subprocess injection and presence checks."""

from .safety import OpsError, name


def backend():
    try:
        import keyring
    except ImportError:
        raise OpsError("KEYRING_NOT_INSTALLED", "The keyring package is not installed. Run 'envport doctor' "
                       "for the install command.") from None
    try:
        implementation = keyring.get_keyring()
        # Reject plaintext, third-party file and composite fallbacks. Fail closed.
        if not type(implementation).__module__.startswith(("keyring.backends.SecretService", "keyring.backends.macOS")):
            raise ValueError()
        return implementation
    except Exception:
        raise OpsError("KEYRING_UNAVAILABLE", "No supported keychain is available. On Linux, unlock GNOME "
                       "Keyring or KWallet in a desktop session; on macOS, Keychain is used.") from None


def lookup(reference):
    try:
        store = backend()
        value = store.get_password("envport", name(reference))
        if value is None:
            raise ValueError()
        return value
    except Exception:
        raise OpsError("SECRET_UNAVAILABLE", "A credential is missing or the operating-system keyring is locked.") from None


def save(reference, value):
    name(reference)
    if not value:
        raise OpsError("EMPTY_SECRET", "Empty credentials are not accepted.")
    try:
        backend().set_password("envport", reference, value)
    except Exception:
        raise OpsError("KEYRING_UNAVAILABLE", "Could not save the credential in the operating-system keyring.") from None
    return {"ok": True, "stored": True}
