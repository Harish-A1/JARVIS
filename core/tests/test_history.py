from jarvis_core.history import History, estimate_tokens


def test_estimate_is_roughly_chars_over_3_5():
    assert estimate_tokens("") == 4
    assert estimate_tokens("x" * 70) == 24


def test_max_turns():
    h = History(token_budget=10_000, max_turns=3)
    for i in range(5):
        h.add(f"q{i}", f"a{i}")
    assert [m["content"] for m in h.messages()] == ["q2", "a2", "q3", "a3", "q4", "a4"]


def test_token_budget_drops_oldest_pairs():
    h = History(token_budget=200, max_turns=100)
    for i in range(10):
        h.add(f"question {i} " + "x" * 100, f"answer {i} " + "y" * 100)
    assert h.tokens() <= 200
    assert h.messages()[-1]["content"].startswith("answer 9")
    assert len(h) < 10


def test_latest_pair_kept_even_if_over_budget():
    h = History(token_budget=10, max_turns=5)
    h.add("short", "ok")
    h.add("x" * 500, "y" * 500)
    assert len(h) == 1 and h.messages()[0]["content"] == "x" * 500


def test_clear():
    h = History()
    h.add("a", "b")
    h.clear()
    assert h.messages() == []
