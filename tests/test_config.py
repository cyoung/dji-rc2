from rc2_explorer import config


def test_roundtrip_and_lookup(tmp_path):
    path = tmp_path / "rc2.json"
    assert config.load(path) == {"missions": {}}

    data = config.set_label(config.load(path), "AAA-UUID", "Slot 1")
    config.save(data, path)

    again = config.load(path)
    assert config.label_of(again, "AAA-UUID") == "Slot 1"
    assert config.uuid_for_label(again, "slot 1") == "AAA-UUID"
    assert config.uuid_for_label(again, "nope") is None
    assert path.read_text().startswith("{")


def test_duplicate_label_is_rejected(tmp_path):
    data = {"missions": {"A": "Slot 1", "B": "slot 1"}}
    try:
        config.uuid_for_label(data, "Slot 1")
    except ValueError as e:
        assert "Several" in str(e)
    else:
        raise AssertionError("expected ValueError")
