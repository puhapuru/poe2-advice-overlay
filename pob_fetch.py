#!/usr/bin/env python3
"""PoB snapshot fetcher — desktop-local, stdlib only.

Reads the user's PoB KR share link from pob_config.json (local only,
gitignored, never uploaded), downloads that share page, extracts the
embedded build data (figures / items / skills / passive tree), and
writes two local files:

  - pob_snapshot.json     — the parsed PoB snapshot (fetched_at, level,
                             main skill, resists/life/EHP, items, skills)
  - personal_checklist.json — gear/resist lines derived from the snapshot
                             by fixed rules (no LLM, no agent)

The updater (update_advice_local.py) never fetches the network itself:
on every toggle it spawns this script in the background (pythonw,
detached) and keeps showing the cached checklist. A fetch runs at most
once per 30 minutes unless --force is given.

Important: a PoB share link is a snapshot of the last PoB export, not a
live view of the game. Gems/gear changed in-game only show up after the
user re-exports from PoB KR and updates the link with set_pob.py.
That is why skill presence is NOT derived here — only gear/resists,
which is what PoB measures. Skill guidance stays in the static stage
guide in update_advice_local.py.
"""

import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "pob_config.json")
SNAPSHOT_PATH = os.path.join(BASE_DIR, "pob_snapshot.json")
CHECKLIST_PATH = os.path.join(BASE_DIR, "personal_checklist.json")

KST = timezone(timedelta(hours=9))
CACHE_TTL_MIN = 30
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PoE2-advice-overlay/1.0"}

POB_RE = re.compile(r"^https://pob\.co\.kr/poe2/b/[A-Za-z0-9_-]+/?$")

# Gear slots the checklist cares about, in display order.
SLOT_KO = {
    "Amulet": "목걸이",
    "Ring": "반지",
    "Helmet": "투구",
    "Gloves": "장갑",
    "Boots": "신발",
    "Belt": "허리띠",
    "Body Armour": "흉갑",
    "Crossbow": "석궁",
}


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        url = (data.get("pob_url") or "").strip()
        if POB_RE.match(url):
            return url.rstrip("/")
    except Exception:
        pass
    return None


def extract_json_value(text, key, start_idx=0):
    """Parse the JSON value following "key": with a forward scan."""
    pat = '"' + key + '":'
    i = text.find(pat, start_idx)
    if i < 0:
        return None, -1
    j = i + len(pat)
    while j < len(text) and text[j] in " \t\r\n":
        j += 1
    if j >= len(text):
        return None, -1
    opener = text[j]
    closer = {"{": "}", "[": "]"}.get(opener)
    if not closer:
        m = re.match(r"[^,\}\]]+", text[j:])
        return (m.group(0).strip() if m else None), j
    depth = 0
    in_str = False
    esc = False
    for k in range(j, len(text)):
        c = text[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        else:
            if c == '"':
                in_str = True
            elif c == opener:
                depth += 1
            elif c == closer:
                depth -= 1
                if depth == 0:
                    return json.loads(text[j:k + 1]), k + 1
    return None, -1


def extract_level(text):
    """Extract level independently of whether ascendancy has been selected."""
    match = re.search(r'"ascendClassName":"[^"]*","level":(\\d+)', text)
    return int(match.group(1)) if match else None


def fetch_build(url):
    """Download the PoB KR share page and extract the embedded build."""
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        html = resp.read().decode("utf-8", errors="ignore")
    # The build lives in Next.js RSC flight payloads:
    # self.__next_f.push([1,"...escaped JSON..."])
    payloads = re.findall(
        r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', html
    )
    texts = []
    for p in payloads:
        try:
            texts.append(json.loads('"' + p + '"'))
        except Exception:
            continue
    text = "\n".join(texts)
    if '"figures"' not in text:
        # Fallback: the raw HTML itself (escaped form) still contains the
        # figures object; unescape the whole page the same way.
        text = html.replace('\\"', '"').replace("\\\\", "\\")
    figures, _ = extract_json_value(text, "figures")
    items, _ = extract_json_value(text, "items")
    skills, _ = extract_json_value(text, "skills")
    main_skill, _ = extract_json_value(text, "mainSkill")
    if not isinstance(figures, dict) or not isinstance(items, list):
        raise ValueError("PoB build data not found in page (layout changed?)")
    m = re.search(r'"ascendClassName":"[^"]*","level":(\d+)', text)
    level = int(m.group(1)) if m else None
    tree, _ = extract_json_value(text, "tree")
    allocated = []
    if isinstance(tree, dict) and isinstance(tree.get("allocated"), list):
        allocated = tree["allocated"]
    share = re.search(r'"shareId":"([^"]+)"', text)
    return {
        "level": level,
        "share_id": share.group(1) if share else None,
        "figures": figures,
        "items": items,
        "skills": skills if isinstance(skills, list) else [],
        "main_skill": main_skill if isinstance(main_skill, dict) else {},
        "tree_allocated": len(allocated),
    }


def item_name(it):
    nm = it.get("name") or {}
    return nm.get("en") or nm.get("ko") or "?"


def item_ko_name(it):
    nm = it.get("name") or {}
    return nm.get("ko") or nm.get("en") or "?"


def item_ilvl(it):
    m = re.search(r"Item Level:\s*(\d+)", it.get("raw") or "")
    return int(m.group(1)) if m else None


def section_texts(it, kind):
    """English explicit/implicit mod lines of one item."""
    out = []
    for sec in it.get("sections") or []:
        if sec.get("kind") != kind:
            continue
        for line in sec.get("lines") or []:
            txt = (line.get("text") or {}).get("en") or ""
            if txt:
                out.append(txt)
    return out


def derive_checklist(build, fetched_date):
    """Fixed rules: resists, crossbow flat damage, white/old gear, keeps."""
    figs = build["figures"]
    items = build["items"]
    lines = [f"[내 장비 체크 (PoB {fetched_date})]"]

    fire = figs.get("FireResist")
    cold = figs.get("ColdResist")
    light = figs.get("LightningResist")
    if any(isinstance(v, (int, float)) and v < 0 for v in (fire, cold, light)):
        lines.append(f"- 저항 급함: 화 {fire}% / 냉 {cold}% / 번 {light}%")

    crossbow = next((it for it in items if it.get("type") == "Crossbow"), None)
    if crossbow is not None:
        explicit = " | ".join(section_texts(crossbow, "explicit"))
        has_flat = bool(re.search(
            r"Adds \d+ to \d+ (Physical|Lightning|Fire|Cold) Damage to Attacks",
            explicit,
        ))
        if not has_flat:
            lines.append("- 석궁 교체: 평타(물리/번개 추가) 없음")

    white = []
    old = []
    for it in items:
        t = it.get("type")
        if t not in SLOT_KO or t == "Crossbow":
            continue
        ilvl = item_ilvl(it)
        if it.get("rarity") == "NORMAL":
            white.append(f"{SLOT_KO[t]}({ilvl}렙)" if ilvl else SLOT_KO[t])
        elif ilvl is not None and ilvl <= 5:
            old.append(f"{SLOT_KO[t]}({ilvl}렙)")
    if white:
        lines.append("- 백템 교체: " + "·".join(white) + " — 명시 옵션 없음")
    if old:
        lines.append("- 오래된 장비: " + "·".join(old) + " — 생명력+저항 붙은 걸로 교체")
    if white or old:
        lines.append("  → 생명력+저항 붙은 걸로 교체")

    keeps = []
    boots = next((it for it in items if it.get("type") == "Boots"), None)
    if boots is not None:
        m = re.search(r"(\d+)% increased Movement Speed",
                      " | ".join(section_texts(boots, "explicit")))
        keeps.append(f"신발(이속 {m.group(1)}%)" if m else "신발")
    belt = next((it for it in items if it.get("type") == "Belt"), None)
    if belt is not None:
        m = re.search(r"\+(\d+) to maximum Life",
                      " | ".join(section_texts(belt, "explicit")))
        keeps.append(f"허리띠(+{m.group(1)} 생명력)" if m else "허리띠")
    heated = next((it for it in items
                   if (it.get("name") or {}).get("en", "").startswith("Heated")), None)
    if heated is not None:
        keeps.append("가열 반지")
    if keeps:
        lines.append("- 유지: " + "·".join(keeps))
    return lines


def snapshot_summary(build):
    items = []
    for it in build["items"]:
        items.append({
            "type": it.get("type"),
            "rarity": it.get("rarity"),
            "name_en": item_name(it),
            "name_ko": item_ko_name(it),
            "ilvl": item_ilvl(it),
            "explicit_en": section_texts(it, "explicit"),
        })
    skills = []
    for sk in build["skills"] or []:
        gems = sk.get("gems") or []
        if not gems:
            continue
        main = gems[0]
        skills.append({
            "name_en": (main.get("name") or {}).get("en"),
            "name_ko": (main.get("name") or {}).get("ko"),
            "level": main.get("level"),
            "supports_en": [
                (g.get("name") or {}).get("en")
                for g in gems[1:] if g.get("support")
            ],
        })
    return {
        "level": build["level"],
        "share_id": build["share_id"],
        "main_skill_en": (build["main_skill"].get("en")
                          if isinstance(build["main_skill"], dict) else None),
        "figures": build["figures"],
        "tree_allocated": build["tree_allocated"],
        "items": items,
        "skills": skills,
    }


def snapshot_is_fresh():
    try:
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
            snap = json.load(f)
        fetched = datetime.strptime(
            snap.get("fetched_at_kst", ""), "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=KST)
        return (datetime.now(KST) - fetched) < timedelta(minutes=CACHE_TTL_MIN)
    except Exception:
        return False


def _main():
    force = "--force" in sys.argv
    url = load_config()
    if not url:
        print("pob_fetch: no pob_config.json (run set_pob.py first)", file=sys.stderr)
        return 2
    if not force and snapshot_is_fresh():
        print("pob_fetch: cache fresh (<30min), skipping")
        return 0
    try:
        build = fetch_build(url)
    except Exception as e:
        print(f"pob_fetch: fetch failed: {e!r} (keeping cached snapshot)", file=sys.stderr)
        return 1
    now = datetime.now(KST)
    fetched_at = now.strftime("%Y-%m-%d %H:%M:%S")
    checklist = derive_checklist(build, now.strftime("%m/%d"))
    snap = {
        "fetched_at_kst": fetched_at,
        "pob_url": url,
        **snapshot_summary(build),
        "checklist": checklist,
    }
    from atomic_write import write_json
    write_json(SNAPSHOT_PATH, snap)
    write_json(CHECKLIST_PATH, {"late": checklist})
    figs = build["figures"]
    print(
        f"pob_fetch: level={build['level']} life={figs.get('Life')} "
        f"resists={figs.get('FireResist')}/{figs.get('ColdResist')}/"
        f"{figs.get('LightningResist')} items={len(build['items'])} "
        f"skills={len(snap['skills'])} checklist_lines={len(checklist)}"
    )
    return 0


def main():
    from process_lock import process_lock
    lock_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".pob_fetch.lock")
    with process_lock(lock_path) as acquired:
        if not acquired:
            print("pob_fetch: another refresh is already running")
            return 0
        return _main()


if __name__ == "__main__":
    sys.exit(main())
