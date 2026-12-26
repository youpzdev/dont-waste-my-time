def test_torn_blocked_line_is_skipped_with_a_warning(box):
    box.run("draft", "w", "ATests")
    (box.state() / "blocked.jsonl").write_text('["lock", 1.0', encoding="utf-8")
    code, out = box.run("draft", "w", "BTests")
    assert code == 0 and "line 1 is broken" in out, f"got {code}:\n{out}"


def test_torn_journal_line_does_not_eat_the_next_one(box):
    box.run("draft", "w", "ATests")
    with (box.state() / "journal.jsonl").open("a", encoding="utf-8") as stream:
        stream.write('{"who": ')
    box.run("draft", "w", "BTests")
    code, out = box.run("stats")
    assert code == 0 and "2 request(s)" in out and "broken" in out, out


def test_broken_cache_is_set_aside(box):
    box.run("draft", "w", "ATests")
    (box.state() / "cache.json").write_text("", encoding="utf-8")
    code, out = box.run("draft", "w", "BTests")
    assert code == 0 and "moved to" in out and (box.state() / "cache.json.broken").exists(), f"got {code}:\n{out}"
