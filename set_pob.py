#!/usr/bin/env python3
"""Set the PoB KR share link (separate input, saved locally).

Usage:
  python set_pob.py https://pob.co.kr/poe2/b/<code>
  python set_pob.py            # prompts for the link

The link is saved to pob_config.json (local only, gitignored, never
uploaded) and pob_fetch.py --force runs once to build the first
snapshot. Change the link any time the user re-exports from PoB KR —
the share code changes on every new export.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "pob_config.json")
FETCH_PATH = os.path.join(BASE_DIR, "pob_fetch.py")

KST = timezone(timedelta(hours=9))
POB_RE = re.compile(r"^https://pob\.co\.kr/poe2/b/[A-Za-z0-9_-]+/?$")


def main():
    url = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    if not url:
        try:
            url = input("PoB KR 링크 (https://pob.co.kr/poe2/b/...): ").strip()
        except (EOFError, KeyboardInterrupt):
            print("cancelled")
            return 1
    if not POB_RE.match(url):
        print("set_pob: not a PoB KR share link — expected "
              "https://pob.co.kr/poe2/b/<code>", file=sys.stderr)
        return 2
    url = url.rstrip("/")
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(
            {"pob_url": url,
             "updated_at_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")},
            f, ensure_ascii=False, indent=2,
        )
    print(f"set_pob: saved {url}")
    rc = subprocess.run([sys.executable, FETCH_PATH, "--force"]).returncode
    return rc


if __name__ == "__main__":
    sys.exit(main())
