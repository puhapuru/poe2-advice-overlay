#!/usr/bin/env python3
"""Save the local PoE2 character name used to filter level-up log messages.

Usage:
  python set_character.py <character name>
  python set_character.py  # prompt interactively
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "character_config.json")


def main():
    name = " ".join(sys.argv[1:]).strip() if len(sys.argv) > 1 else ""
    if not name:
        try:
            name = input("캐릭터 이름: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("cancelled")
            return 1
    if not name:
        print("set_character: empty name", file=sys.stderr)
        return 2
    if len(name) > 64 or any(ord(ch) < 32 for ch in name):
        print("set_character: invalid character name", file=sys.stderr)
        return 2

    from atomic_write import write_json
    write_json(CONFIG_PATH, {"character_name": name})
    print("set_character: saved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
