"""Save the TMDB key you just copied. Copy it on TMDB's site, then run `python3 add_key.py`.

The key goes from the clipboard to .env and is never printed. (macOS only: elsewhere, edit .env by hand.)
"""
import os
import re
import subprocess
import sys

from finder import tmdb


def save(text):
    """Store a copied key and return a message. Anything that isn't shaped like a TMDB key is refused."""
    key = text.strip()
    if not re.fullmatch(r"[0-9a-f]{32}|eyJ[\w-]+\.[\w-]+\.[\w-]+", key):
        return False, "The clipboard doesn't hold a TMDB key. Copy the API Key on TMDB's page, then run this again."
    with open(os.open(tmdb.ENV_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(f"TMDB_KEY={key}\n")
    try:
        tmdb._open("/configuration")
    except tmdb.KeyRejected:
        return False, "Saved, but TMDB rejected the key. Check that you copied all of it, then run this again."
    except tmdb.TmdbError:
        return True, "Saved, but TMDB couldn't be reached to check it."
    return True, "Saved, and TMDB accepted the key. Posters are on."


if __name__ == "__main__":
    ok, message = save(subprocess.run(["pbpaste"], capture_output=True, text=True).stdout)
    print(message)
    sys.exit(0 if ok else 1)
