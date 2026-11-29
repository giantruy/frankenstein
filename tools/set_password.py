"""Set (or change) the password for the Frankenstein web UI.

  py tools/set_password.py            asks twice; nothing is echoed or printed
  py tools/set_password.py --off      remove the password (login off: anyone on the network can use the UI)

Stores only a salted PBKDF2-SHA256 hash in secrets/ui-password.json (git-ignored). Changing it logs everyone out.
The running dispatcher notices the change by itself; no restart needed.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from frankenstein.webauth import MIN_LEN, hash_password, password_file  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--off", action="store_true", help="remove the password")
    a = ap.parse_args()
    path = password_file() or os.path.join(ROOT, "secrets", "ui-password.json")
    if a.off:
        if os.path.exists(path):
            os.remove(path)
        print("Login is off: anyone who can reach the dispatcher can use the web UI.")
        return
    while True:
        pw = getpass.getpass(f"New web UI password (at least {MIN_LEN} characters): ")
        if len(pw) < MIN_LEN:
            print(f"Too short: use at least {MIN_LEN} characters.")
            continue
        if getpass.getpass("Type it again: ") != pw:
            print("The two passwords differ. Try again.")
            continue
        break
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(hash_password(pw), f)
    os.replace(tmp, path)
    print("Password set. Everyone is logged out and signs in again at http://<main-laptop>:8700/login")


if __name__ == "__main__":
    main()
