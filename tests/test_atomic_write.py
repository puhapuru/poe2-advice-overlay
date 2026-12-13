import json

from atomic_write import write_json, write_text

def test_write_text_replaces_existing_file(tmp_path):
    target = tmp_path / "advice.txt"
    target.write_text("old", encoding="utf-8")
    write_text(str(target), "새 조언")
    assert target.read_text(encoding="utf-8") == "새 조언"
    assert list(tmp_path.glob(".tmp-*")) == []

def test_write_json_is_utf8_and_valid(tmp_path):
    target = tmp_path / "config.json"
    write_json(str(target), {"빌드": "universal", "enabled": False})
    assert json.loads(target.read_text(encoding="utf-8")) == {"빌드": "universal", "enabled": False}
