import json

from atomic_write import write_bytes, write_json, write_text
from pob_fetch import extract_json_value, extract_level
from process_lock import process_lock
from poe2_advice_overlay import combo_pressed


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
