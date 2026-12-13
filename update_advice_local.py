#!/usr/bin/env python3
"""PoE2 advice updater — desktop-local version (toggle-driven).

Runs on the Windows desktop (not the Muse VM). Reads the local PoE2 Kakao
game log directly, extracts the character level + current zone/act, maps them
to the Minion Army Spirit Walker build stage, and rewrites the local
advice.txt. The overlay reloads advice.txt every time it is shown.

This script is started by the overlay (refresh_advice) every time the
advice panel is toggled on with LT+Start, or run manually.
No schedule, no background loop, no trigger watcher.
No SSH, no SCP, no network, no LLM — everything is local to the desktop,
so a toggle costs zero tokens.

Toggle-time automation (all local, deterministic):
  1. POV snapshot — the current game screen is captured (Pillow
     ImageGrab, downscaled to max 1280px, JPEG) and saved under
     snapshots/ together with a state JSON (level/zone/act/stage,
     stage change, advice hash). The overlay is hidden at refresh
     time, so the shot is a clean game POV. If the capture fails
     (for example a headless/session-0 run), advice is still
     generated and the failure is only recorded in the snapshot.
  2. Deterministic upgrade — the stage is recomputed from the log
     every time; when the level/act crosses a stage boundary the
     advice switches stage automatically. No agent is involved per
     toggle. Snapshots are kept locally for a later batch review
     (when the user chats for advice), and old snapshots are pruned.
  3. Personal checklist — an optional local file
     personal_checklist.json (gitignored, never uploaded) adds the
     user's own gear/skill notes to the late stage. The public repo
     ships only personal_checklist.example.json.

If the level/zone cannot be determined, it leaves advice.txt unchanged.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

# Script directory = overlay directory. No hard-coded user path, so the
# project works for anyone who clones it.
OVERLAY_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_ADVICE = os.path.join(OVERLAY_DIR, "advice.txt")
STATE_FILE = os.path.join(OVERLAY_DIR, "updater_state.txt")
TRANSLATION_PATH = os.path.join(OVERLAY_DIR, "translation_table.json")
PERSONAL_PATH = os.path.join(OVERLAY_DIR, "personal_checklist.json")
SNAPSHOT_DIR = os.path.join(OVERLAY_DIR, "snapshots")
LATEST_PATH = os.path.join(SNAPSHOT_DIR, "latest.json")

# PoE2 Kakao log. Override with the POE2_LOG_PATH environment variable.
LOG_PATH = os.environ.get(
    "POE2_LOG_PATH", r"C:\Daum Games\Path of Exile2\logs\KakaoClient.txt"
)

KST = timezone(timedelta(hours=9))
SNAPSHOT_KEEP = 100          # keep at most this many snapshots
SNAPSHOT_MAX_AGE_DAYS = 7    # and drop anything older than this


def load_translations():
    """영문명 -> 공식 한국어명 테이블. 긴 키부터 (부분 매칭 방지)."""
    try:
        with open(TRANSLATION_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        data.pop("_unconfirmed", None)
        return sorted(data.items(), key=lambda kv: -len(kv[0]))
    except Exception:
        return []


def apply_translations(text, table):
    for eng, kor in table:
        if eng in text:
            text = text.replace(eng, kor)
    return text


def load_personal_checklist(stage):
    """Local-only personal notes (personal_checklist.json, gitignored).

    File format: a JSON list (used for the late stage) or a dict keyed by
    stage, e.g. {"late": ["[내 장비 체크]", "- ..."]}.
    Returns [] when the file is absent or unreadable — the public repo
    ships only personal_checklist.example.json, never real gear data.
    """
    try:
        with open(PERSONAL_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return list(data) if stage == "late" else []
        if isinstance(data, dict):
            lines = data.get(stage, [])
            return list(lines) if isinstance(lines, list) else []
    except Exception:
        pass
    return []


def extract_state():
    """Read the local game log and extract level/zone/act."""
    state = {}
    try:
        with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except Exception as e:
        print(f"extract: cannot read log: {e}", file=sys.stderr)
        return {}
    lines = content.splitlines()

    lvl = None
    for line in reversed(lines):
        m = re.search(r"님이 (\d+)레벨이 되었습니다", line)
        if m:
            lvl = m.group(1)
            break
    state["LEVEL"] = lvl or ""

    code = ""
    alvl = ""
    for line in reversed(lines):
        m = re.search(r'Generating level (\d+) area "([^"]+)"', line)
        if m:
            alvl = m.group(1)
            code = m.group(2)
            break
    state["AREA_CODE"] = code
    state["AREA_LEVEL"] = alvl
    act = ""
    m2 = re.match(r"^G(\d+)_", code)
    if m2:
        act = m2.group(1)
    state["ACT"] = act

    zone = ""
    tail = lines[-3000:]
    for line in reversed(tail):
        mm = re.search(r"\[SCENE\] Set Source \[([^\]]+)\]", line)
        if mm:
            n = mm.group(1)
            if n not in ("(null)", "(unknown)") and not re.match(r"^\d+장$", n):
                zone = n
                break
    state["ZONE"] = zone
    return state


def to_int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def stage_for(level, act):
    """Map character level (+act) to a build stage key."""
    if level is None:
        return "unknown"
    if level <= 1:
        return "start"
    if level <= 7:
        return "early"
    if level <= 12:
        return "mid"
    if level <= 21:
        return "late"
    if act is not None and act >= 3:
        return "minion"
    return "transition"


# Stage-specific blocks: (지금 할 일, 보조 젬, 패시브, 다음 목표)
# 보조 젬 이름은 1.0 기준 영문명. 1.0(0.3.0)에서 개명됨:
#   Primal Armament -> Elemental Armament I (원소 병기 I)
#   Magnified Effect -> Magnified Area I (범위 확대 I)
#   Scattershot -> Multishot I (다중 사격 I)
#   Lightning Infusion -> Lightning Attunement (번개 조율)
#   Persistence -> Prolonged Duration I (지속시간 연장 I)
#   Expedite -> Short Fuse I (짧은 퓨즈 I)
#   Single Out -> Mark for Death I (죽음의 징표 I)
#   Minion Melee Splash -> Minion Splash I (소환수 방사 I)
#   Meat Shield -> Meat Shield I (육탄 방어 I), Brutality -> Brutality I (포악함 I)
#   구 영문명도 translation_table.json에 별칭으로 남아 있어 Maxroll 구 .build와 호환됨.
# translation_table.json이 게임 내 한국어 표기로 바꿔줌.
#   Crossbow Shot은 카카오 클라이언트에서 "쇠뇌 사격" (스킬명).
#   단, 무기 분류 탭과 무기 자체는 "석궁" (사진 확인) — 무기 지칭은 석궁으로 쓸 것.
STAGES = {
    "start": (
        [
            "- 창으로 시작 (Whirling Slash, Twister)",
            "- Renly에게서 석궁 사거나 루팅 → 석궁 교체",
            "- 2레벨부터 폭발 유탄이 주력",
        ],
        ["- 2레벨: Crossbow Shot에 Multishot I"],
        ["- 패시브: Primal Instincts 방향으로 찍기"],
        ["- 다음: 클리어펠 벗어나 사냥터로 전진"],
    ),
    "early": (
        [
            "- 석궁 교체: 물리+번개 고정 피해 높은 것",
            "- 생명력/원소 저항 장비 우선, 물약은 잡몹으로 충전",
        ],
        [
            "- Explosive Grenade: Elemental Armament + Magnified Area",
            "- Flash Grenade: Lightning Attunement + Elemental Armament",
            "- Crossbow Shot: Multishot I",
            "- Permafrost Bolts: 보조 젬 없음 (그대로 사용)",
        ],
        [
            "- 패시브: Primal Instincts → Blur → Careful Aim",
            "  (작은 노드: Projectile Damage / Evasion / Dexterity)",
        ],
        [
            "- 다음: 1장 보상 챙기기 (Crowbell +2, Una's Lute +2)",
            "- King in the Mists +30 Spirit / Candlemass 생명력 +20",
        ],
    ),
    "mid": (
        [
            "- 8레벨: Gas Grenade + War Banner 추가",
            "- 전쟁 깃발: 정신력 30 예약 — 연무 속의 왕 +30 받아야 켜짐",
            "- 석궁: 물리+번개 고정 피해 / 부츠 이동 속도",
        ],
        [
            "- Explosive Grenade: Elemental Armament + Magnified Area",
            "- Flash Grenade: Lightning Attunement + Elemental Armament",
            "- Gas Grenade: Corrosion + Armour Explosion",
            "- War Banner: Prolonged Duration I",
            "- Crossbow Shot: Multishot I + Lightning Attunement",
        ],
        [
            "- 패시브: Heavy Ammunition → Clean Shot",
            "  (작은 노드: Projectile Damage / Evasion / Dexterity)",
        ],
        [
            "- 다음: 1장 보상 마무리 (Beira 냉기 저항 +10%)",
            "- 2장 진입 준비 (Trial of the Sekhemas)",
        ],
    ),
    "late": (
        [
            "- 동결의 징표 추가 (보스용)",
            "- Explosive Grenade 보조 젬 교체: Magnified Area → Short Fuse I",
            "- 전쟁 깃발 켜짐: Prolonged Duration I 추가",
            "- 저항 우선: 생명력/원소 저항 붙은 장비로 교체",
        ],
        [
            "- Explosive Grenade: Elemental Armament + Short Fuse I",
            "- Flash Grenade: Lightning Attunement + Elemental Armament",
            "- Gas Grenade: Corrosion + Armour Explosion",
            "- War Banner: Prolonged Duration I",
        ],
        [
            "- 패시브: 작은 노드로 채우기",
            "  (Projectile Damage / Evasion / Dexterity)",
        ],
        [
            "- 다음: Trial of the Sekhemas 클리어 → 첫 승급",
            "- 22레벨 전환 준비: 골드 ~5,000 모으기",
        ],
    ),
    "transition": (
        [
            "- Trial of the Sekhemas 클리어 → Wild Protector 승급",
            "- 패시브 리스펙 (~5,000 골드) → 미니언 전환",
            "- 스킬: Skeletal Warriors, Skeletal Snipers, Pain Offering",
        ],
        [
            "- Wild Protector: Minion Splash I + Lightning Attunement",
            "- Skeletal Warriors, Skeletal Snipers: Last Gasp",
            "- Pain Offering: Meat Shield I + Danse Macabre",
            "- Ravenous Swarm: Corrosion + Brutality II",
            "- Freezing Mark: Mark for Death I",
        ],
        [
            "- 미니언 노터블: Bond of the Cat → Bond of the Wolf → Bond of the Ape",
            "- Trusted Kinship 키스톤 필수",
        ],
        [
            "- ExileCompass 빌드를 Campaign Minions Lv22로 교체",
            "- 장비: Rattling Sceptre / Enfolding Dawn (+100 Spirit)",
            "- 다음: 2장 보상 (Keth +2, Deshar +2)",
        ],
    ),
    "minion": (
        [
            "- 미니언 세팅 유지 (Skeletal Warriors, Skeletal Snipers + Pain Offering)",
            "- Jungle Ruins에서 Mighty Silverfist 길들이기",
            "- (2차 승급 The Natural Order 필요)",
            "- 본인 스킬: Freezing Mark, Sniper's Mark 지원",
        ],
        [
            "- Wild Protector: Minion Splash I + Lightning Attunement",
            "- Skeletal Warriors, Skeletal Snipers: Last Gasp",
            "- Pain Offering: Meat Shield I + Danse Macabre",
            "- Ravenous Swarm: Corrosion + Brutality II",
        ],
        [
            "- 미니언 노터블: Bond of the Cat → Bond of the Wolf → Bond of the Ape",
            "- Trusted Kinship 키스톤 필수",
        ],
        [
            "- 장비: Rattling Sceptre / Enfolding Dawn (+100 Spirit)",
            "- 다음: 3장 진행, 36레벨 Soul Mantle",
        ],
    ),
    "unknown": (
        [
            "- 폭발 유탄 주력",
            "- 석궁: 물리+번개 고정 피해 높은 것",
        ],
        [
            "- Explosive Grenade: Elemental Armament + Magnified Area",
            "- Flash Grenade: Lightning Attunement + Elemental Armament",
        ],
        ["- 패시브: Primal Instincts → Blur → Careful Aim"],
        ["- 다음: 1장 보상 챙기기 (Crowbell +2, Una's Lute +2)"],
    ),
}


def render_advice(level, zone, act, area_level, level_is_area):
    """Build the advice text (list of lines, kept under 42)."""
    stage = stage_for(level, act)
    now_lines, gems_lines, passive_lines, next_lines = STAGES[stage]
    now_lines = list(now_lines)
    # 능묘(드레이븐 보스) 지역에 있으면 보스전 팁 추가
    if "능묘" in zone and stage in ("early", "mid"):
        now_lines.append("- 보스 드레이븐: 구르기로 장판 피하고 멀리서 유탄")

    zone_disp = zone if zone else "지역 확인 안 됨"
    act_disp = f"{act}장" if act else "?"
    if level is None:
        lvl_disp = f"지역 {area_level}레벨" if area_level else "레벨 확인 안 됨"
        lvl_note = " (캐릭터 레벨 확인 안 돼서 지역 레벨 기준)" if area_level else ""
    else:
        lvl_disp = f"{level}레벨"
        lvl_note = " (지역 레벨 기준)" if level_is_area else ""

    lines = []
    now_kst = datetime.now(KST).strftime("%H:%M")
    lines.append(
        f"[헌트리스 {lvl_disp} — {zone_disp} ({act_disp}) | 업데이트 {now_kst}{lvl_note}]"
    )
    lines.append("")
    lines.append("[지금 할 일]")
    lines.extend(now_lines)
    lines.append("")
    lines.append("[보조 젬]")
    lines.extend(gems_lines)
    personal = load_personal_checklist(stage)
    if personal:
        lines.append("")
        lines.extend(personal)
    lines.append("")
    lines.append("[패시브 순서]")
    lines.extend(passive_lines)
    lines.append("")
    lines.append("[다음 목표]")
    lines.extend(next_lines)
    lines.append("")
    lines.append("[아껴둘 것]")
    lines.append("- 미가공 보조 젬: 미니언용으로 보관")
    if stage in ("early", "mid", "late"):
        lines.append("- 골드 ~5,000: 22레벨 리스펙용")
    else:
        lines.append("- 골드: 리스펙/장비 업그레이드용으로 모으기")
    if act == 1:
        lines.append("")
        lines.append("[Act 1 보상]")
        lines.append("- Crowbell +2 / Una's Lute +2")
        lines.append("- King in the Mists +30 Spirit")
        lines.append("- Candlemass 생명력 +20 / Beira 냉기 저항 +10%")
    if stage in ("late", "transition"):
        lines.append("")
        lines.append("[22레벨 전환]")
        lines.append("- Trial of the Sekhemas → Wild Protector 승급")
        lines.append("- 패시브 리스펙 → 미니언 전환")
        lines.append("- ExileCompass 빌드를 Campaign Minions Lv22로 교체")
    return lines


def take_pov_screenshot(path):
    """Capture the current game screen (POV) to a JPEG file.

    Pillow only; no extra install on a normal Windows Python. The image
    is downscaled to max 1280px wide so one shot stays small. Returns the
    file name on success, None on any failure — the caller never lets a
    screenshot failure block the advice itself.
    """
    try:
        from PIL import ImageGrab

        img = ImageGrab.grab()
        if img.mode != "RGB":
            img = img.convert("RGB")
        if img.width > 1280:
            h = int(img.height * 1280 / img.width)
            img = img.resize((1280, h))
        img.save(path, "JPEG", quality=82, optimize=True)
        return os.path.basename(path)
    except Exception as e:
        print(f"snapshot: screenshot skipped: {e!r}", file=sys.stderr)
        return None


def prune_snapshots():
    """Keep snapshots bounded: newest SNAPSHOT_KEEP, max 7 days old."""
    try:
        entries = []
        for name in os.listdir(SNAPSHOT_DIR):
            if name == "latest.json":
                continue
            p = os.path.join(SNAPSHOT_DIR, name)
            if os.path.isfile(p):
                entries.append((os.path.getmtime(p), p))
        entries.sort()
        now = time.time()
        max_age = SNAPSHOT_MAX_AGE_DAYS * 86400
        for mtime, p in entries:
            if now - mtime > max_age:
                try:
                    os.remove(p)
                except Exception:
                    pass
        entries = [(m, p) for (m, p) in entries if os.path.exists(p)]
        while len(entries) > SNAPSHOT_KEEP:
            _, p = entries.pop(0)
            try:
                os.remove(p)
            except Exception:
                pass
    except Exception:
        pass


def save_snapshot(level, area_level, act, zone, stage, text, take_shot):
    """Write one toggle snapshot (state JSON + POV screenshot). Local only.

    snapshots/ is gitignored and never uploaded. Returns the snapshot dict.
    """
    now = datetime.now(KST)
    stamp = now.strftime("%Y-%m-%d_%H%M%S")
    prev_stage = None
    try:
        with open(LATEST_PATH, "r", encoding="utf-8") as f:
            prev_stage = json.load(f).get("stage")
    except Exception:
        prev_stage = None

    shot_name = None
    if take_shot:
        try:
            os.makedirs(SNAPSHOT_DIR, exist_ok=True)
            lvl_tag = level if level is not None else "unknown"
            shot_path = os.path.join(SNAPSHOT_DIR, f"{stamp}_lv{lvl_tag}.jpg")
            shot_name = take_pov_screenshot(shot_path)
        except Exception:
            shot_name = None

    snap = {
        "timestamp_kst": now.strftime("%Y-%m-%d %H:%M:%S"),
        "level": level,
        "area_level": area_level,
        "act": act,
        "zone": zone,
        "stage": stage,
        "prev_stage": prev_stage,
        "stage_changed": prev_stage is not None and prev_stage != stage,
        "screenshot": shot_name,
        "advice_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:12],
        "advice_lines": len(text.splitlines()),
    }
    try:
        os.makedirs(SNAPSHOT_DIR, exist_ok=True)
        snap_path = os.path.join(SNAPSHOT_DIR, f"{stamp}_lv{level if level is not None else 'unknown'}.json")
        with open(snap_path, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=2)
        with open(LATEST_PATH, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=2)
        prune_snapshots()
    except Exception as e:
        print(f"snapshot: save failed: {e!r}", file=sys.stderr)
    return snap


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-screenshot", action="store_true",
                        help="skip the POV screenshot (manual / headless runs)")
    args = parser.parse_args()

    state = extract_state()
    level = to_int(state.get("LEVEL"))
    area_level = to_int(state.get("AREA_LEVEL"))
    act = to_int(state.get("ACT"))
    zone = state.get("ZONE") or ""

    level_is_area = False
    eff_level = level
    if eff_level is None and area_level is not None:
        eff_level = area_level
        level_is_area = True

    if eff_level is None and not zone:
        print("update_advice_local: no usable level/zone; keeping previous advice.txt")
        return 0

    lines = render_advice(eff_level, zone, act, area_level, level_is_area)
    if len(lines) > 42:
        lines = lines[:42]
    text = "\n".join(lines) + "\n"
    text = apply_translations(text, load_translations())

    with open(LOCAL_ADVICE, "w", encoding="utf-8") as f:
        f.write(text)

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write(
            f"level={level} area_level={area_level} act={act} "
            f"zone={zone} stage={stage_for(eff_level, act)} "
            f"level_is_area={level_is_area}\n"
        )
    snap = save_snapshot(level, area_level, act, zone,
                         stage_for(eff_level, act), text,
                         take_shot=not args.no_screenshot)
    print(
        f"update_advice_local: level={level} (area {area_level}) act={act} "
        f"zone={zone} stage={stage_for(eff_level, act)} lines={len(lines)} "
        f"snapshot_stage_changed={snap.get('stage_changed')} "
        f"screenshot={snap.get('screenshot')}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
