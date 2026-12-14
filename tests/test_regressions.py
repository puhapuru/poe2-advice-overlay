import json

from atomic_write import write_bytes, write_json, write_text
from pob_fetch import extract_json_value, extract_level
from process_lock import process_lock
from poe2_advice_overlay import combo_pressed, pressed_inputs
from update_advice_local import STAGES, level_pattern, stage_for
from build_update import filter_zip_member_matches, is_same_filter


def test_extract_json_value_handles_trailing_whitespace():
    assert extract_json_value('{"figures":   ', "figures") == (None, -1)


def test_extract_json_value_parses_object_after_whitespace():
    value, end = extract_json_value('{"figures":  {"Life": 123}}', "figures")
    assert value == {"Life": 123}
    assert end > 0


def test_extract_level_before_and_after_ascendancy():
    assert extract_level('{"ascendClassName":"$undefined","level":21}') == 21
    assert extract_level('{"ascendClassName":"Witchhunter","level":22}') == 22


def test_atomic_writers_replace_complete_files(tmp_path):
    text_path = tmp_path / "advice.txt"
    json_path = tmp_path / "status.json"
    bytes_path = tmp_path / "filter.filter"

    write_text(text_path, "new advice\n")
    write_json(json_path, {"ok": True})
    write_bytes(bytes_path, b"filter-data")

    assert text_path.read_text(encoding="utf-8") == "new advice\n"
    assert json.loads(json_path.read_text(encoding="utf-8")) == {"ok": True}
    assert bytes_path.read_bytes() == b"filter-data"


def test_process_lock_rejects_second_owner(tmp_path):
    lock_path = tmp_path / "refresh.lock"
    with process_lock(str(lock_path)) as first:
        assert first is True
        with process_lock(str(lock_path)) as second:
            assert second is False
    assert not lock_path.exists()


def test_lt_plus_start_combo_is_detected():
    assert combo_pressed(["LT", 0x0010], buttons=0x0010, lt=200, rt=0)
    assert not combo_pressed(["LT", 0x0010], buttons=0x0010, lt=100, rt=0)



def test_character_level_pattern_matches_only_selected_character():
    pattern = level_pattern("MyHero")
    assert pattern.search("2026/12/14 01:00:00 : MyHero님이 22레벨이 되었습니다").group(1) == "22"
    assert pattern.search("2026/12/14 01:00:00 : MyHero (헌트리스)님이 23레벨이 되었습니다").group(1) == "23"
    assert pattern.search("2026/12/14 01:00:00 : PartyAlt님이 90레벨이 되었습니다") is None


def test_unconfigured_character_keeps_legacy_level_pattern():
    assert level_pattern("").search("PartyAlt님이 90레벨이 되었습니다").group(1) == "90"


def test_stage_fallback_uses_known_area_and_avoids_guessing():
    assert stage_for(22, 1) == "transition"
    assert stage_for(22, None, "G3_TheMaw") == "minion"
    assert stage_for(22, None, "EndgameMap") == "unknown"


def test_filter_matching_does_not_confuse_strictness_levels():
    assert is_same_filter("NeverSink-PoE2-STRICT.filter", "2-STRICT")
    assert not is_same_filter("NeverSink-PoE2-SEMI-STRICT.filter", "2-STRICT")
    assert is_same_filter("NeverSink's filter 2 - 2-SEMI-STRICT.filter", "2-SEMI-STRICT")
    assert not is_same_filter("NeverSink's filter 2 - 2-VERY-STRICT.filter", "2-SEMI-STRICT")


def test_filter_zip_member_matches_exact_style_and_trailing_space():
    assert filter_zip_member_matches(
        "release/NeverSink's filter 2 - 2-SEMI-STRICT.filter", "2-SEMI-STRICT"
    )
    assert filter_zip_member_matches(
        "release/(STYLE) Cobalt/NeverSink's filter 2 - 2-SEMI-STRICT (cobalt) .filter",
        "2-SEMI-STRICT", "Cobalt"
    )
    assert not filter_zip_member_matches(
        "release/(STYLE) Cobalt/NeverSink's filter 2 - 2-STRICT (cobalt).filter",
        "2-SEMI-STRICT", "Cobalt"
    )


def test_pressed_inputs_includes_analog_triggers():
    assert pressed_inputs(0x0010, 200, 0) == ["LT", 0x0010]
    assert pressed_inputs(0, 0, 0) == []


def test_filter_zip_member_matches_style_case_insensitive():
    assert filter_zip_member_matches(
        "release/(STYLE) Cobalt/NeverSink's filter 2 - 2-SEMI-STRICT (cobalt).filter",
        "2-SEMI-STRICT",
        "cobalt",
    )
    assert filter_zip_member_matches(
        "release/(STYLE) Cobalt/NeverSink's filter 2 - 2-SEMI-STRICT (cobalt).filter",
        "2-SEMI-STRICT",
        "COBALT",
    )


def test_unknown_stage_avoids_act1_guide():
    assert "unknown" in STAGES
    unknown_text = json.dumps(STAGES["unknown"], ensure_ascii=False)
    assert "Act 1" not in unknown_text
    assert "초반" not in unknown_text


def test_pob_url_validation_and_extraction():
    from poe2_advice_overlay import extract_pob_url, pob_url_ok
    assert pob_url_ok("https://pob.co.kr/poe2/b/AbC123_-x")
    assert pob_url_ok("https://pob.co.kr/poe2/b/AbC123/")
    assert not pob_url_ok("https://pob.co.kr/poe2/b/")
    assert not pob_url_ok("http://pob.co.kr/poe2/b/AbC123")
    assert not pob_url_ok("https://example.com/poe2/b/AbC123")
    assert not pob_url_ok("")
    assert extract_pob_url("링크: https://pob.co.kr/poe2/b/XyZ9 입니다") == \
        "https://pob.co.kr/poe2/b/XyZ9"
    assert extract_pob_url("no link here") == ""
    assert extract_pob_url("") == ""


def test_done_gem_todos_filtered_by_pob_skills():
    from update_advice_local import filter_done_todos
    todos = [
        "- 동결의 징표 추가 (보스용)",
        "- Explosive Grenade 보조 젬 교체: Magnified Area → Short Fuse I",
        "- 전쟁 깃발 켜짐: Prolonged Duration I 추가",
        "- 저항 우선: 생명력/원소 저항 붙은 장비로 교체",
    ]
    skills = {
        "Explosive Grenade": {"Elemental Armament I", "Short Fuse I"},
        "War Banner": set(),
    }
    out = filter_done_todos(todos, skills)
    assert not any("보조 젬 교체" in l for l in out)      # swap proven done
    assert any("동결의 징표" in l for l in out)            # still missing
    assert any("Prolonged Duration" in l for l in out)    # still missing
    assert any("저항 우선" in l for l in out)              # non-gem kept
    assert filter_done_todos(todos, {}) == todos          # no snapshot: keep all


def test_minion_transition_starts_at_20():
    from update_advice_local import stage_for
    assert stage_for(19, 2) == "late"
    assert stage_for(20, 2) == "transition"
    assert stage_for(21, 2) == "transition"
    assert stage_for(20, 3) == "minion"


def test_guide_gap_lines():
    from update_advice_local import guide_gap_lines
    skills = {
        "Wild Protector": {"Minion Splash I"},
        "Pain Offering": {"Meat Shield I", "Danse Macabre"},
    }
    out = guide_gap_lines("transition", skills)
    assert any("Lightning Attunement" in l for l in out)
    assert any("없음: Skeletal Snipers" in l for l in out)
    full = {
        "Wild Protector": {"Minion Splash I", "Lightning Attunement"},
        "Skeletal Snipers": {"Last Gasp"},
        "Pain Offering": {"Meat Shield I", "Danse Macabre"},
        "Ravenous Swarm": {"Corrosion", "Brutality II"},
        "Freezing Mark": {"Mark for Death I"},
    }
    # Missing tier-2 support -> procurement hint for Uncut Support Gem Lv2
    no_danse = dict(full)
    no_danse["Pain Offering"] = {"Meat Shield I"}
    assert any("보조젬 Lv2 수급" in l for l in guide_gap_lines("transition", no_danse))
    assert guide_gap_lines("transition", full)[-1] == "- 가이드 세팅 완료"
    assert guide_gap_lines("transition", {}) == []
    assert guide_gap_lines("early", full) == []


def test_pob_code_decode():
    import base64, zlib
    from pob_fetch import decode_pob_code
    xml = """<PathOfBuilding><Build level="23">
      <PlayerStat stat="Life" value="500"/>
      <PlayerStat stat="FireResist" value="-15"/>
    </Build>
    <Skills><Skill>
      <Gem nameSpec="Wild Protector" level="7"/>
      <Gem nameSpec="Minion Splash I" level="1"/>
    </Skill></Skills>
    <Items>
      <Item id="1">Rarity: MAGIC
Crimson Amulet
Item Level: 4
+10 to maximum Life</Item>
      <Slot name="Amulet" itemId="1"/>
    </Items>
    <Tree><Spec nodes="1,2,3"/></Tree>
    </PathOfBuilding>"""
    code = base64.urlsafe_b64encode(zlib.compress(xml.encode())).decode()
    build = decode_pob_code(code)
    assert build["level"] == 23
    assert build["figures"]["FireResist"] == -15
    assert build["skills"][0]["gems"][0]["name"]["en"] == "Wild Protector"
    assert build["skills"][0]["gems"][1]["support"] is True
    assert build["items"][0]["type"] == "Amulet"
    assert build["tree_allocated"] == 3
