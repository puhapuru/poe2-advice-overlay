#!/usr/bin/env python3
"""Build + loot-filter updater — desktop-local, stdlib only.

Runs in the background (spawned by update_advice_local.py on toggle,
detached, non-blocking) and writes build_status.json, which the updater
shows in the advice only when something needs attention.

What it CAN automate:
  - Loot filter: checks the latest NeverSink PoE2 release
    (NeverSinkDev/NeverSink-Filter-for-PoE2) via the GitHub API,
    downloads the release zipball, and installs the configured
    strictness file into the PoE2 folder, overwriting the existing
    file in place (backup kept) so the in-game selection stays valid.
    The installed file's bytes are compared first — identical content
    is not rewritten.
  - Maxroll freshness: fetches the planner page for the configured
    planner id and reads the profile date. If it is newer than the
    stored baseline, the advice shows an alert. The .build files
    themselves are NOT downloaded here: the planner's Build File
    Export builds them client-side in the browser (verified: the
    planner JSON lacks the passive-tree/item/stat databases needed
    to regenerate .build files offline), so re-downloading still
    needs the browser Export. This script only detects the change.

What it CANNOT do:
  - Change the stage advice table when the build changes. The stage
    table in update_advice_local.py is hard-coded for the configured
    build (Minion Army Spirit Walker). If build_config.json names a
    different build, the advice shows a warning instead of silently
    giving the old build's advice.

Cache: at most once per 6 hours unless --force. Failures are recorded
in build_status.json and never crash the overlay.
"""

import io
import json
import os
import re
import sys
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "build_config.json")
STATUS_PATH = os.path.join(BASE_DIR, "build_status.json")

KST = timezone(timedelta(hours=9))
CACHE_TTL_HOURS = 6
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PoE2-advice-overlay/1.0"}
NS_REPO = "NeverSinkDev/NeverSink-Filter-for-PoE2"
NS_API = f"https://api.github.com/repos/{NS_REPO}/releases/latest"
HARDCODED_BUILD = "Minion Army Spirit Walker"


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def load_status():
    try:
        with open(STATUS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_status(status):
    from atomic_write import write_json
    write_json(STATUS_PATH, status)


def http_get_json(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def http_get_bytes(url, timeout=120):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def find_poe2_docs_dir():
    """Resolve redirected Windows Documents and prefer the active PoE2 folder."""
    override = os.environ.get("POE2_DOCS_DIR")
    if override:
        return override
    candidates = []
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            folder = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, folder) == 0:
                candidates.append(os.path.join(folder.value, "My Games", "Path of Exile 2"))
        except Exception:
            pass
    home = os.path.expanduser("~")
    candidates.extend([
        os.path.join(home, "Documents", "My Games", "Path of Exile 2"),
        os.path.join(home, "OneDrive", "Documents", "My Games", "Path of Exile 2"),
    ])
    for candidate in candidates:
        if os.path.isdir(candidate):
            try:
                if any(name.lower().endswith(".filter") for name in os.listdir(candidate)):
                    return candidate
            except OSError:
                pass
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return candidates[0] if candidates else os.path.join(home, "Documents", "My Games", "Path of Exile 2")


def filter_target_name(strictness):
    # "2-SEMI-STRICT" -> "SEMI-STRICT" for the stable file name.
    return strictness.split("-", 1)[-1] if "-" in strictness else strictness


def filter_zip_member_matches(path, strictness, style=""):
    """Match the exact NeverSink release member, allowing whitespace before .filter."""
    filename = path.rsplit("/", 1)[-1]
    expected = f"NeverSink's filter 2 - {strictness}"
    if style:
        if f"(style) {style.lower()}/" not in path.lower():
            return False
        expected += f" ({style.lower()})"
    elif "(style)" in path.lower():
        return False
    return re.fullmatch(re.escape(expected) + r"\s*\.filter", filename,
                        re.IGNORECASE) is not None


def is_same_filter(filename, strictness, style=""):
    """Match only the installed file for this exact strictness and style."""
    short = filter_target_name(strictness)
    stable_name = f"NeverSink-PoE2-{short}.filter"
    if filename.casefold() == stable_name.casefold():
        return True
    expected = f"NeverSink's filter 2 - {strictness}"
    if style:
        expected += f" ({style.lower()})"
    return re.fullmatch(re.escape(expected) + r"\s*\.filter", filename,
                        re.IGNORECASE) is not None


def check_filter(config, status):
    """Return (installed_tag, updated, error). Installs when newer."""
    strictness = config.get("filter_strictness", "2-SEMI-STRICT")
    style = config.get("filter_style", "")
    try:
        rel = http_get_json(NS_API)
        tag = rel.get("tag_name")
        if not tag:
            return status.get("filter_installed_tag"), False, "no tag in API response"
        if tag == status.get("filter_installed_tag"):
            return tag, False, None
        zip_url = rel.get("zipball_url")
        if not zip_url:
            return status.get("filter_installed_tag"), False, "no zipball_url"
        data = http_get_bytes(zip_url)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names_in_zip = zf.namelist()
            names = [n for n in names_in_zip
                     if filter_zip_member_matches(n, strictness, style)]
            want = f"NeverSink's filter 2 - {strictness}" + (
                f" ({style.lower()})" if style else ""
            ) + ".filter"
            if not names:
                return status.get("filter_installed_tag"), False, f"filter file not in release: {want}"
            new_bytes = zf.read(names[0])
        docs = find_poe2_docs_dir()
        os.makedirs(docs, exist_ok=True)
        short = filter_target_name(strictness)
        existing = [n for n in os.listdir(docs)
                    if is_same_filter(n, strictness, style)]
        target = (os.path.join(docs, sorted(existing)[0]) if existing
                  else os.path.join(docs, f"NeverSink-PoE2-{short}.filter"))
        old_bytes = None
        if os.path.exists(target):
            with open(target, "rb") as f:
                old_bytes = f.read()
        if old_bytes == new_bytes:
            return tag, False, None
        from atomic_write import write_bytes
        if old_bytes is not None:
            bak = target + f".{status.get('filter_installed_tag') or 'old'}.bak"
            write_bytes(bak, old_bytes)
            backups = sorted(
                (os.path.join(docs, name) for name in os.listdir(docs)
                 if name.startswith(os.path.basename(target) + ".") and name.endswith(".bak")),
                key=os.path.getmtime, reverse=True,
            )
            for stale in backups[2:]:
                try:
                    os.remove(stale)
                except OSError:
                    pass
        write_bytes(target, new_bytes)
        return tag, True, None
    except Exception as e:
        return status.get("filter_installed_tag"), False, repr(e)


def check_maxroll(config, status):
    """Return (profile_date, updated, error). Baseline inits on first run."""
    planner_id = config.get("planner_id", "cm547b06")
    try:
        url = f"https://maxroll.gg/poe2/planner/{planner_id}"
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=30) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        m = re.search(
            r'"poe2-planner-by-id":\{"profile":\{"id":"[^"]+","date":"([^"]+)"',
            html,
        )
        if not m:
            return status.get("maxroll_profile_date"), False, "profile date not found"
        date = m.group(1)
        baseline = status.get("maxroll_baseline_date")
        if not baseline:
            return date, False, None  # first run: adopt current date
        return date, date > baseline, None
    except Exception as e:
        return status.get("maxroll_profile_date"), False, repr(e)


def _main():
    force = "--force" in sys.argv
    config = load_config()
    status = load_status()
    if not force and status.get("checked_at_kst"):
        try:
            checked = datetime.strptime(
                status["checked_at_kst"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=KST)
            if (datetime.now(KST) - checked) < timedelta(hours=CACHE_TTL_HOURS):
                print("build_update: cache fresh (<6h), skipping")
                return 0
        except Exception:
            pass
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
    installed_tag, filter_updated, filter_error = check_filter(config, status)
    profile_date, maxroll_updated, maxroll_error = check_maxroll(config, status)
    if not status.get("maxroll_baseline_date") and profile_date:
        status["maxroll_baseline_date"] = profile_date
        maxroll_updated = False
    build_name = config.get("build_name", HARDCODED_BUILD)
    status.update({
        "checked_at_kst": now,
        "planner_id": config.get("planner_id", "cm547b06"),
        "build_name": build_name,
        "build_changed": build_name != HARDCODED_BUILD,
        "filter_installed_tag": installed_tag,
        "filter_updated": filter_updated,
        "filter_error": filter_error,
        "maxroll_profile_date": profile_date,
        "maxroll_updated": maxroll_updated,
        "maxroll_error": maxroll_error,
    })
    save_status(status)
    print(
        f"build_update: filter={installed_tag} updated={filter_updated} "
        f"maxroll={profile_date} updated={maxroll_updated} "
        f"build_changed={status['build_changed']}"
    )
    return 0


def main():
    from process_lock import process_lock
    lock_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".build_update.lock")
    with process_lock(lock_path) as acquired:
        if not acquired:
            print("build_update: another refresh is already running")
            return 0
        return _main()


if __name__ == "__main__":
    sys.exit(main())
