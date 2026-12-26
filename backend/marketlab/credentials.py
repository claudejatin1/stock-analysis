"""Store Groww credentials in the operating system's keyring instead of a file.

    python -m marketlab.credentials set      # prompts, input hidden
    python -m marketlab.credentials status   # which fields are set, never their values
    python -m marketlab.credentials clear
"""

from __future__ import annotations

import getpass
import sys

from .config import CREDENTIAL_FIELDS, KEYRING_SERVICE, get_settings


def main(argv: list[str]) -> int:
    import keyring

    action = argv[0] if argv else "status"
    if action == "set":
        print("Leave a field empty to keep what is stored. Use key + secret, or TOTP token + TOTP secret.")
        for field in CREDENTIAL_FIELDS[:-1]:
            value = getpass.getpass(f"{field}: ").strip()
            if value:
                keyring.set_password(KEYRING_SERVICE, field, value)
        print("Saved to the system keyring.")
    elif action == "clear":
        for field in CREDENTIAL_FIELDS:
            try:
                keyring.delete_password(KEYRING_SERVICE, field)
            except keyring.errors.PasswordDeleteError:
                pass
        print("Removed from the system keyring.")
    elif action == "status":
        s = get_settings()
        for field in CREDENTIAL_FIELDS:
            print(f"{field:20} {'set' if s.secret(field) else 'not set'}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
