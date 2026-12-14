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
  1. PoB background refresh — the updater never fetches the network
     itself. On every toggle it spawns pob_fetch.py in the background
     (pythonw, detached, non-blocking) when the cached PoB snapshot is
     older than 1 minute. pob_fetch.py reads the user's PoB KR share
     link from pob_config.json (local only, set separately with
     set_pob.py), downloads that share page, and rewrites
     pob_snapshot.json + personal_checklist.json by fixed rules.
     The toggle itself always shows the cached checklist, so advice
     never waits on the network and costs zero tokens.
  2. Deterministic upgrade — the stage is recomputed from the log
     every time; when the level/act crosses a stage boundary the
     advice switches stage automatically. No agent is involved per
     toggle.
  3. Personal checklist — generated from the PoB snapshot by
     pob_fetch.py (gear/resists). Skill presence from the snapshot is
     used only to drop already-done gem todos (e.g. the Short Fuse
     swap) from [지금 할 일]; a PoB link is a snapshot of the last
     export, not a live view, so it can only remove nags it proves
     done, never add new ones. A hand-written personal_checklist.json also
     works: it is simply overwritten on the next PoB fetch. The public
     repo ships only personal_checklist.example.json.

If the level/zone cannot be determined, it leaves advice.txt unchanged.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

# Script directory = overlay directory. No hard-coded user path, so the
# project works for anyone who clones it.
OVERLAY_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_ADVICE = os.path.join(OVERLAY_DIR, "advice.txt")
STATE_FILE = os.path.join(OVERLAY_DIR, "updater_state.txt")
TRANSLATION_PATH = os.path.join(OVERLAY_DIR, "translation_table.json")
PERSONAL_PATH = os.path.join(OVERLAY_DIR, "personal_checklist.json")
POB_FETCH_PATH = os.path.join(OVERLAY_DIR, "pob_fetch.py")
POB_CONFIG_PATH = os.path.join(OVERLAY_DIR, "pob_config.json")
POB_SNAPSHOT_PATH = os.path.join(OVERLAY_DIR, "pob_snapshot.json")
BUILD_STATUS_PATH = os.path.join(OVERLAY_DIR, "build_status.json")
BUILD_CONFIG_PATH = os.path.join(OVERLAY_DIR, "build_config.json")
CHARACTER_CONFIG_PATH = os.path.join(OVERLAY_DIR, "character_config.json")

# PoE2 Kakao log. Override with the POE2_LOG_PATH environment variable.
LOG_PATH = os.environ.get(
    "POE2_LOG_PATH", r"C:\Daum Games\Path of Exile2\logs\KakaoClient.txt"
)

KST = timezone(timedelta(hours=9))
POB_CACHE_TTL_MIN = 1


def refresh_pob_background():
    """Refresh the PoB snapshot at toggle time when the cache is stale.

    Runs pob_fetch.py and waits up to 10 seconds so this toggle already
    shows fresh PoB data. The overlay panel is already visible with the
    previous advice and swaps in the new text when the updater finishes,
    so the wait never blocks the toggle itself. On timeout the fetch
    keeps running in the background for the next toggle. Never raises.
    """
    try:
        if not (os.path.exists(POB_FETCH_PATH) and os.path.exists(POB_CONFIG_PATH)):
            return
        try:
            with open(POB_SNAPSHOT_PATH, "r", encoding="utf-8") as f:
                snap = json.load(f)
            fetched = datetime.strptime(
                snap.get("fetched_at_kst", ""), "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=KST)
            if (datetime.now(KST) - fetched) < timedelta(minutes=POB_CACHE_TTL_MIN):
                return
        except Exception:
            pass  # no usable cache -> fetch in background
        kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000  # NO_WINDOW
        proc = subprocess.Popen(
            [sys.executable, POB_FETCH_PATH, "--force"], **kwargs
        )
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass  # fetch continues; next toggle picks it up
    except Exception:
        pass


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
        # Gear/resist checks stay relevant through the minion
        # transition, so the checklist shows in late/transition/minion.
        if stage not in ("late", "transition", "minion"):
            return []
        if isinstance(data, list):
            return list(data)
        if isinstance(data, dict):
            lines = data.get(stage) or data.get("late", [])
            return list(lines) if isinstance(lines, list) else []
    except Exception:
        pass
    return []


def _spawn_detached(path):
    """Start a helper script in the background; never block, never raise."""
    try:
        kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = 0x00000008 | 0x08000000  # DETACHED + NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([sys.executable, path], **kwargs)
    except Exception:
        pass


BUILD_UPDATE_PATH = os.path.join(OVERLAY_DIR, "build_update.py")


def refresh_build_background():
    """Spawn build_update.py when its 6h cache is stale (no-op otherwise)."""
    try:
        if not os.path.exists(BUILD_UPDATE_PATH):
            return
        try:
            with open(BUILD_STATUS_PATH, "r", encoding="utf-8") as f:
                snap = json.load(f)
            checked = datetime.strptime(
                snap.get("checked_at_kst", ""), "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=KST)
            if (datetime.now(KST) - checked) < timedelta(hours=6):
                return
        except Exception:
            pass
        _spawn_detached(BUILD_UPDATE_PATH)
    except Exception:
        pass


def load_build_status():
    try:
        with open(BUILD_STATUS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def build_alert_lines():
    """Alerts only when something needs attention; [] when all is fine."""
    st = load_build_status()
    if not st:
        return []
    lines = []
    if st.get("build_changed"):
        lines.append(
            f"[알림] 빌드가 {st.get('build_name')}로 바뀜 — 단계 조언은 아직 Minion Army 기준"
        )
    if st.get("maxroll_updated"):
        lines.append(
            f"[알림] Maxroll 가이드 업데이트됨 ({st.get('maxroll_baseline_date')} → "
            f"{st.get('maxroll_profile_date')}) — .build 다시 내려받기 필요"
        )
    if st.get("filter_updated"):
        lines.append(
            f"[알림] 루트 필터 {st.get('filter_installed_tag')}로 업데이트됨 — 게임에서 필터 확인"
        )
    return lines


def load_character_name():
    """Return the locally configured character name, or an empty string."""
    try:
        with open(CHARACTER_CONFIG_PATH, "r", encoding="utf-8") as f:
            value = json.load(f).get("character_name", "")
        return value.strip() if isinstance(value, str) else ""
    except (OSError, ValueError, TypeError):
        return ""


def level_pattern(name):
    """Match only the configured character's level-up message."""
    if not name:
        return re.compile(r"님이 (\d+)레벨이 되었습니다")
    return re.compile(
        r"(?:^|[\s:\]])" + re.escape(name)
        + r"(?:\s*\([^)]*\))?\s*님이 (\d+)레벨이 되었습니다"
    )

def extract_state():
    """Read the local game log and extract level/zone/act."""
    state = {}
    try:
        # Read a bounded tail instead of loading the entire multi-session log.
        with open(LOG_PATH, "rb") as f:
            f.seek(0, os.SEEK_END)
            end = f.tell()
            start = max(0, end - 4 * 1024 * 1024)
            f.seek(start)
            raw = f.read()
        content = raw.decode("utf-8", errors="ignore")
        if start:
            newline = content.find("\n")
            content = content[newline + 1:] if newline >= 0 else ""
    except Exception as e:
        print(f"extract: cannot read log: {e}", file=sys.stderr)
        return {}
    lines = content.splitlines()

    lvl = None
    name = load_character_name()
    pattern = level_pattern(name)
    for line in reversed(lines):
        m = pattern.search(line)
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
    # A new character may not have emitted a level-up line yet. Infer level 1
    # only when the log also identifies a very early area.
    if name and not lvl and alvl and int(alvl) <= 3:
        state["LEVEL"] = "1"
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


def stage_for(level, act, area_code=""):
    """Map level/act to a stage; avoid guessing minion when act parsing fails.

    Minion transition starts at level 20: the Maxroll planner's
    Campaign Minions profile and the Crossbow Respec passive variant
    both have minLevel 20 (checked 2026-12-14). The .build profile
    name still says Lv22, but the content starts at 20.
    """
    if level is None:
        return "unknown"
    if level <= 1:
        return "start"
    if level <= 7:
        return "early"
    if level <= 12:
        return "mid"
    if level <= 19:
        return "late"
    if act in (1, 2):
        return "transition"
    if act is not None and act >= 3:
        return "minion"
    # Interludes/endgame may not expose a numeric act. Use an explicit
    # campaign area prefix when available; otherwise retain generic advice.
    match = re.match(r"^G(\d+)_", area_code or "")
    if match:
        return "transition" if int(match.group(1)) <= 2 else "minion"
    return "unknown"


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
            "- [일반] Explosive Grenade Lv20: Elemental Armament (보조젬 Lv1) + Magnified Area (보조젬 Lv1)",
            "- [일반] Flash Grenade Lv20: Lightning Attunement (보조젬 Lv1) + Elemental Armament (보조젬 Lv1)",
            "- [일반] Crossbow Shot Lv19까지만: Multishot I (보조젬 Lv1)",
            "- [일반] Permafrost Bolts Lv20: 보조 젬 없음 (그대로 사용)",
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
            "- [일반] Explosive Grenade Lv20: Elemental Armament (보조젬 Lv1) + Magnified Area (보조젬 Lv1)",
            "- [일반] Flash Grenade Lv20: Lightning Attunement (보조젬 Lv1) + Elemental Armament (보조젬 Lv1)",
            "- [일반] Gas Grenade Lv20: Corrosion (보조젬 Lv1) + Armour Explosion (보조젬 Lv1)",
            "- [정신력] War Banner Lv19까지만: Prolonged Duration I (보조젬 Lv1)",
            "- [일반] Crossbow Shot Lv19까지만: Multishot I (보조젬 Lv1) + Lightning Attunement (보조젬 Lv1)",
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
            "- [일반] Explosive Grenade Lv20: Elemental Armament (보조젬 Lv1) + Short Fuse I (보조젬 Lv1)",
            "- [일반] Flash Grenade Lv20: Lightning Attunement (보조젬 Lv1) + Elemental Armament (보조젬 Lv1)",
            "- [일반] Gas Grenade Lv20: Corrosion (보조젬 Lv1) + Armour Explosion (보조젬 Lv1)",
            "- [정신력] War Banner Lv19까지만: Prolonged Duration I (보조젬 Lv1)",
        ],
        [
            "- 패시브: 작은 노드로 채우기",
            "  (Projectile Damage / Evasion / Dexterity)",
        ],
        [
            "- 다음: Trial of the Sekhemas 클리어 → 첫 승급",
            "- 20레벨 미니언 전환 준비: 골드 ~5,000 모으기",
        ],
    ),
    "transition": (
        [
            "- Trial of the Sekhemas 클리어 → Wild Protector 승급",
            "- 패시브 리스펙 (~5,000 골드) → 미니언 전환",
            "- 스킬: Skeletal Warriors, Skeletal Snipers, Pain Offering",
        ],
        [
            "- [정신력] Wild Protector Lv20: Minion Splash I (보조젬 Lv1) + Lightning Attunement (보조젬 Lv1)",
            "- [정신력·아이템] Skeletal Warriors Lv19까지만: Last Gasp (보조젬 Lv1)",
            "- [정신력] Skeletal Snipers Lv20: Last Gasp (보조젬 Lv1)",
            "- [일반] Pain Offering Lv20: Meat Shield I (보조젬 Lv1) + Danse Macabre (보조젬 Lv2)",
            "- [정신력] Ravenous Swarm Lv19까지만: Corrosion (보조젬 Lv1) + Brutality II (보조젬 Lv2)",
            "- [일반] Freezing Mark Lv20: Mark for Death I (보조젬 Lv1)",
        ],
        [
            "- 미니언 노터블: Bond of the Cat → Bond of the Wolf → Bond of the Ape",
            "- Trusted Kinship 키스톤 필수",
            "- 속성 노드: 지능 선택 (미니언 젬 요구). 힘은 전쟁 깃발 13만",
        ],
        [
            "- ExileCompass 빌드를 Campaign Minions로 교체 (파일명 Lv22, 20레벨부터)",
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
            "- [정신력] Wild Protector Lv20: Minion Splash I (보조젬 Lv1) + Lightning Attunement (보조젬 Lv1)",
            "- [정신력·아이템] Skeletal Warriors Lv19까지만: Last Gasp (보조젬 Lv1)",
            "- [정신력] Skeletal Snipers Lv20: Last Gasp (보조젬 Lv1)",
            "- [일반] Pain Offering Lv20: Meat Shield I (보조젬 Lv1) + Danse Macabre (보조젬 Lv2)",
            "- [정신력] Ravenous Swarm Lv19까지만: Corrosion (보조젬 Lv1) + Brutality II (보조젬 Lv2)",
        ],
        [
            "- 미니언 노터블: Bond of the Cat → Bond of the Wolf → Bond of the Ape",
            "- Trusted Kinship 키스톤 필수",
            "- 속성 노드: 지능 선택 (미니언 젬 요구). 힘은 전쟁 깃발 13만",
        ],
        [
            "- 장비: Rattling Sceptre / Enfolding Dawn (+100 Spirit)",
            "- 다음: 3장 진행, 36레벨 Soul Mantle",
        ],
    ),
    "unknown": (
        [
            "- 현재 캐릭터 레벨/지역 자동 판별에 실패했습니다",
            "- set_character.py로 캐릭터/계정 설정을 확인하세요",
        ],
        [
            "- 자동 판별 전까지 빌드 전용 스킬 추천을 생략합니다",
            "- set_pob.py로 PoB 빌드 링크 설정을 확인하세요",
        ],
        ["- 패시브: 현재 적용 중인 PoB 빌드의 다음 노드를 확인하세요"],
        ["- 다음: 캐릭터 정보 갱신 후 오버레이를 다시 새로고침하세요"],
    ),
}



def load_pob_skills():
    """PoB snapshot skills as {name_en: set(supports_en)}; {} if absent."""
    try:
        with open(POB_SNAPSHOT_PATH, "r", encoding="utf-8") as f:
            snap = json.load(f)
        skills = {}
        for s in snap.get("skills", []):
            name = s.get("name_en")
            if name:
                # PoB uses singular names (Skeletal Sniper) while the
                # guide table uses plurals; store both forms.
                skills[name] = set(s.get("supports_en") or [])
                if name.endswith("s"):
                    skills.setdefault(name[:-1], skills[name])
                else:
                    skills.setdefault(name + "s", skills[name])
        return skills
    except Exception:
        return {}


def filter_done_todos(now_lines, skills=None):
    """Drop gem todos the PoB snapshot proves are already done.

    The stage table is a static target setup; without this, a finished
    swap (e.g. Magnified Area -> Short Fuse I) keeps nagging forever.
    Only removes lines; unknown/absent snapshot keeps everything.
    """
    if skills is None:
        skills = load_pob_skills()
    if not skills:
        return list(now_lines)

    def done(line):
        if "동결의 징표 추가" in line:
            return "Freezing Mark" in skills
        if "보조 젬 교체" in line and "Short Fuse" in line:
            return "Short Fuse I" in skills.get("Explosive Grenade", set())
        if "Prolonged Duration I 추가" in line:
            return "Prolonged Duration I" in skills.get("War Banner", set())
        if "Wild Protector 승급" in line:
            return "Wild Protector" in skills
        if "Gas Grenade + War Banner 추가" in line:
            return "Gas Grenade" in skills and "War Banner" in skills
        return False

    return [line for line in now_lines if not done(line)]



# Guide skill/support setup per stage, checked against the PoB snapshot
# so the overlay shows what is still missing vs the guide.
EXPECTED_SKILLS = {
    "late": {
        "Crossbow Shot": ["Multishot I", "Lightning Attunement"],
        "Explosive Grenade": ["Elemental Armament I", "Short Fuse I"],
        "Flash Grenade": ["Lightning Attunement", "Elemental Armament I"],
        "Gas Grenade": ["Corrosion", "Armour Explosion"],
        "War Banner": ["Prolonged Duration I"],
        "Freezing Mark": [],
    },
    "transition": {
        "Wild Protector": ["Minion Splash I", "Lightning Attunement"],
        "Skeletal Snipers": ["Last Gasp"],
        "Pain Offering": ["Meat Shield I", "Danse Macabre"],
        "Ravenous Swarm": ["Corrosion", "Brutality II"],
        "Freezing Mark": ["Mark for Death I"],
    },
}
EXPECTED_SKILLS["minion"] = EXPECTED_SKILLS["transition"]


def guide_gap_lines(stage, skills=None):
    """What the PoB snapshot is missing vs the guide setup for this stage.

    Empty list when the stage has no expected setup or no snapshot.
    """
    expected = EXPECTED_SKILLS.get(stage)
    if not expected:
        return []
    if skills is None:
        skills = load_pob_skills()
    if not skills:
        return []
    lines = ["[가이드 대비 부족한 것 (PoB 기준)]"]
    missing = []
    for skill, supports in expected.items():
        if skill not in skills:
            missing.append("- 없음: %s" % skill)
            continue
        for sup in supports:
            if sup not in skills[skill]:
                missing.append("- %s: 보조젬 %s 없음" % (skill, sup))
    if missing:
        lines.extend(missing[:8])
        # Tier-2 supports need an Uncut Support Gem Lv2; say where to get one
        # instead of leaving the player to guess (checked 2026-12-14).
        if any("Danse Macabre" in m or "Brutality II" in m for m in missing):
            lines.append(
                "- 보조젬 Lv2 수급: 자르카 퀘스트 보상(상아 도둑/일곱 갈래 물의 도시/돌의 왕관)"
                " · 지역 레벨 16+ 드랍 · 후드를 쓴 자 교환"
            )
    else:
        lines.append("- 가이드 세팅 완료")
    return lines



GEAR_PRIORITY = {
    "late": [
        "- 석궁: 물리/번개 추가 피해 > 공격 속도",
        "- 방어구: 생명력 + 저항 (화/냉/번 균형)",
        "- 신발 이동 속도, 목걸이·반지 생명력/저항",
    ],
    "transition": [
        "- 1순위 +미니언 스킬 레벨: 셉터/투구/목걸이",
        "- 2순위 정신력: 흉갑/목걸이/셉터 (미니언 수 결정)",
        "- 3순위 생명력 + 저항, 신발 이동 속도",
        "- 지능 요구 충족 확인 (젬 레벨업 막히면 지능 부족)",
    ],
}
GEAR_PRIORITY["minion"] = GEAR_PRIORITY["transition"] + [
    "- 매핑: 에너지 보호막+회피, 저항 캡 우선",
]


def render_advice(level, zone, act, area_level, level_is_area, area_code=""):
    """Build the advice text (list of lines, kept under 50)."""
    stage = stage_for(level, act, area_code)
    now_lines, gems_lines, passive_lines, next_lines = STAGES[stage]
    now_lines = filter_done_todos(list(now_lines))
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
    alerts = build_alert_lines()
    if not load_character_name():
        alerts.append("[알림] 캐릭터 이름 미설정 — python set_character.py 실행 필요")
    if alerts:
        lines.append("")
        lines.extend(alerts)
    lines.append("")
    lines.append("[지금 할 일]")
    lines.extend(now_lines)
    lines.append("")
    lines.append("[보조 젬 — 스킬 레벨은 최종 목표, 보조젬은 티어]")
    lines.extend(gems_lines)
    gaps = guide_gap_lines(stage)
    if gaps:
        lines.append("")
        lines.extend(gaps)
    personal = load_personal_checklist(stage)
    if personal:
        lines.append("")
        lines.extend(personal)
    gear = GEAR_PRIORITY.get(stage)
    if gear:
        lines.append("")
        lines.append("[장비 스탯 우선순위]")
        lines.extend(gear)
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
        lines.append("- 골드 ~5,000: 20레벨 리스펙용")
    else:
        lines.append("- 골드: 리스펙/장비 업그레이드용으로 모으기")
    if act == 1:
        lines.append("")
        lines.append("[Act 1 보상]")
        lines.append("- Crowbell +2 / Una's Lute +2")
        lines.append("- King in the Mists +30 Spirit")
        lines.append("- Candlemass 생명력 +20 / Beira 냉기 저항 +10%")
    if act == 2:
        lines.append("")
        lines.append("[Act 2 보상]")
        lines.append("- Clan Relics: 부적 슬롯 +1 추천 (또는 부적 충전 획득 30%)")
        lines.append("- 잃어버린 도시 황금 상자: 미가공 정신력 젬")
    if act == 3:
        lines.append("")
        lines.append("[Act 3 보상]")
        lines.append("- Venom Draught: 기절 역치 25% 증가")
        lines.append("- Ignagduk: 정신력 +30 / 미가공 정신력 젬 10레벨")
    if act is not None and act >= 4:
        lines.append("")
        lines.append("[Act 4 보상]")
        lines.append("- Goddess of Justice: 플라스크 생명력 회복 30% 증가")
        lines.append("- Karui Lesson: 방어구·회피·에너지 보호막 30% 증가")
        lines.append("- Tattoo of Tasalio: 지능 +5 추천 (미니언 젬 요구)")
        lines.append("- Tattoo of Tawhoa 민첩 +5 / Ngamahu 힘 +5")
    if stage in ("late", "transition"):
        lines.append("")
        lines.append("[20레벨 미니언 전환]")
        lines.append("- Trial of the Sekhemas → Wild Protector 승급")
        lines.append("- 패시브 리스펙 → 미니언 전환")
        lines.append("- ExileCompass 빌드를 Campaign Minions로 교체 (파일명 Lv22, 20레벨부터)")
    return lines


def main():
    state = extract_state()
    level = to_int(state.get("LEVEL"))
    area_level = to_int(state.get("AREA_LEVEL"))
    act = to_int(state.get("ACT"))
    zone = state.get("ZONE") or ""
    area_code = state.get("AREA_CODE") or ""

    level_is_area = False
    eff_level = level
    if eff_level is None and area_level is not None:
        eff_level = area_level
        level_is_area = True

    if eff_level is None and not zone:
        print("update_advice_local: no usable level/zone; keeping previous advice.txt")
        return 0

    lines = render_advice(eff_level, zone, act, area_level, level_is_area, area_code)
    if len(lines) > 50:
        lines = lines[:50]
    text = "\n".join(lines) + "\n"
    text = apply_translations(text, load_translations())

    from atomic_write import write_text
    write_text(LOCAL_ADVICE, text)

    state_text = (
        f"level={level} area_level={area_level} act={act} "
        f"zone={zone} stage={stage_for(eff_level, act, area_code)} "
        f"level_is_area={level_is_area}\n"
    )
    write_text(STATE_FILE, state_text)
    refresh_pob_background()
    refresh_build_background()
    print(
        f"update_advice_local: level={level} (area {area_level}) act={act} "
        f"zone={zone} stage={stage_for(eff_level, act, area_code)} lines={len(lines)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
