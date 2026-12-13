#!/usr/bin/env python3
"""Change the followed build / loot-filter strictness (separate input).

Usage:
  python set_build.py --planner cm547b06 --name "Minion Army Spirit Walker"
  python set_build.py --strictness 3-STRICT
  python set_build.py --style COBALT

The planner id is verified by fetching the Maxroll planner page first.
Changing the planner resets the Maxroll freshness baseline to that
planner's current date, so no false "guide updated" alert appears.

Note: changing the build changes the data sources (planner freshness,
filter) automatically, but the stage advice table in
update_advice_local.py is hard-coded for Minion Army Spirit Walker.
After a build change the advice shows a warning until a stage table
for the new build is made.
"""

import argparse
import json
import os
import re
import sys
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "build_config.json")
STATUS_PATH = os.path.join(BASE_DIR, "build_status.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PoE2-advice-overlay/1.0"}


def verify_planner(planner_id):
    url = f"https://maxroll.gg/poe2/planner/{planner_id}"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        html = resp.read().decode("utf-8", errors="ignore")
    m = re.search(
        r'"poe2-planner-by-id":\{"profile":\{"id":"[^"]+","date":"([^"]+)","name":"([^"]+)"',
        html,
    )
    if not m:
        return None, None
    return m.group(1), m.group(2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--planner")
    ap.add_argument("--name")
    ap.add_argument("--strictness")
    ap.add_argument("--style")
    args = ap.parse_args()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            config = json.load(f)
    except Exception:
        config = {}
    if args.planner:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", args.planner):
            print("set_build: bad planner id", file=sys.stderr)
            return 2
        date, pname = verify_planner(args.planner)
        if date is None:
            print(f"set_build: planner {args.planner} not found on Maxroll",
                  file=sys.stderr)
            return 2
        config["planner_id"] = args.planner
        if args.name:
            config["build_name"] = args.name
        elif pname:
            config["build_name"] = pname
        # Reset freshness baseline to the new planner's current date.
        try:
            status = json.load(open(STATUS_PATH, encoding="utf-8"))
        except Exception:
            status = {}
        status["maxroll_baseline_date"] = date
        status["maxroll_profile_date"] = date
        status["maxroll_updated"] = False
        status["planner_id"] = args.planner
        status["build_name"] = config.get("build_name")
        with open(STATUS_PATH, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=2)
        print(f"set_build: planner={args.planner} date={date} name={pname}")
    if args.strictness:
        config["filter_strictness"] = args.strictness
    if args.style is not None:
        config["filter_style"] = args.style
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    print("set_build: saved", json.dumps(config, ensure_ascii=False))
    print("NOTE: stage advice is still Minion Army based until a stage "
          "table for the new build is made.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
