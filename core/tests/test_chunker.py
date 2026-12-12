from jarvis_core.chunker import SentenceChunker


def run(chunks, **kw):
    c = SentenceChunker(**kw)
    out = []
    for ch in chunks:
        out += c.feed(ch)
    return out, c.flush()


def test_splits_streamed_sentences():
    text = "Hello there, sir. The weather is fine today! Shall I continue? Yes"
    out, rest = run(list(text))  # char-by-char streaming
    assert out == ["Hello there, sir.", "The weather is fine today!", "Shall I continue?"]
    assert rest == ["Yes"]


def test_needs_whitespace_after_period():
    out, rest = run(["Version 3.5 is out", " now."])
    assert out == []
    assert rest == ["Version 3.5 is out now."]


def test_short_sentences_are_merged():
    out, _ = run(["Hi. Okay. This one is long enough. "])
    assert out == ["Hi. Okay. This one is long enough."]


def test_abbreviations_do_not_split():
    out, _ = run(["I met Dr. Watson at the station. Then we left. "])
    assert out == ["I met Dr. Watson at the station.", "Then we left."]


def test_newlines_split():
    out, rest = run(["First line of text\nSecond line of text"])
    assert out == ["First line of text"]
    assert rest == ["Second line of text"]


def test_run_on_text_is_broken_at_clause_or_space():
    text = "word, " * 50  # 300 chars, no sentence end
    out, rest = run([text], max_chars=100)
    assert out and all(len(s) <= 100 for s in out)
    assert " ".join(out + rest).replace(" ", "") == text.replace(" ", "")


def test_flush_empty():
    assert SentenceChunker().flush() == []


def test_speakable_strips_markdown_and_emoji():
    from jarvis_core.chunker import speakable

    assert speakable("**Bold** and `code` 🚀 here.") == "Bold and code here."
    assert speakable("1. First item") == "First item"
    assert speakable("- bullet point") == "bullet point"
    assert speakable("See [the docs](https://x.test/a) or https://y.test/b now.") == "See the docs or a link now."
    assert speakable("## ") == ""
    assert speakable("It costs 3.5 dollars.") == "It costs 3.5 dollars."


def test_first_chunk_can_be_short_and_split_at_a_clause():
    out, rest = run(list("Hello. I am JARVIS, a personal assistant running locally, at your service. Done here."),
                    first_min_chars=4, first_soft_chars=24)
    assert out[0] == "Hello."
    # the second chunk is no longer "first": normal sentence rules apply
    assert out[1] == "I am JARVIS, a personal assistant running locally, at your service."


def test_first_chunk_clause_split_when_no_sentence_end_yet():
    c = SentenceChunker(first_min_chars=4, first_soft_chars=24)
    assert c.feed("I can help you with writing") == []
    assert c.feed(", coding, or analysing text") == ["I can help you with writing,"]
    assert c.feed(" right now. More text") == ["coding, or analysing text right now."]


def test_default_chunker_unchanged_without_first_options():
    out, _ = run(["Hello. I am JARVIS, a personal assistant running locally. "])
    assert out == ["Hello. I am JARVIS, a personal assistant running locally."]
