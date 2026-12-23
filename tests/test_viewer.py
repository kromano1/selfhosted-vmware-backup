"""What the file viewer makes of a file. Everything in a backup is untrusted."""

import pytest

from vmbackup import viewer as v


@pytest.mark.parametrize(
    ("data", "text"),
    [
        (b"plain\r\nlines", "plain\r\nlines"),
        ("Gr\u00fc\u00dfe \u4f60\u597d".encode(), "Gr\u00fc\u00dfe \u4f60\u597d"),
        (b"\xef\xbb\xbfmarked", "marked"),
        ("\ufeffWindows log".encode("utf-16-le"), "Windows log"),
        ("Windows log without a mark".encode("utf-16-le"), "Windows log without a mark"),
        ("caf\u00e9 cr\u00e8me".encode("cp1252"), "caf\u00e9 cr\u00e8me"),
        ("cut \u4f60".encode()[:-1], "cut "),
        (b"", ""),
    ],
)
def test_text(data, text):
    d = v.describe(data, len(data), False)
    assert d["kind"] == "text" and d["text"] == text


def test_the_end_of_a_file_may_start_inside_a_character():
    data = "\u4f60\u597d end".encode()[1:]
    d = v.describe(data, 500, True)
    assert d["text"] == "\u597d end" and d["shown"] == len(data) and d["size"] == 500


def test_programs_are_shown_as_raw_bytes():
    d = v.describe(b"MZ\x90\0\x03\0<b>" + bytes(range(256)) * 40, 99999, False)
    assert d["kind"] == "binary" and d["text"].startswith("00000000  4d 5a 90 00 03 00 3c 62 3e") and "MZ....<b>" in d["text"]
    assert len(d["text"].splitlines()) == 256


def test_only_plain_pictures_count_as_pictures():
    assert v.image_type(b"\x89PNG\r\n\x1a\n1234") == "image/png" and v.image_type(b"RIFF1234WEBPVP8 ") == "image/webp"
    assert v.image_type(b"BM\x36\x10\0\0\0\0\0\0\x36\0\0\0") == "image/bmp" and v.image_type(b"BMW owners list") == ""
    for text in (b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>", b"<html><script>alert(1)</script>"):
        assert v.image_type(text) == "" and v.describe(text, len(text), False)["kind"] == "text"
    assert v.describe(b"\x89PNG\r\n\x1a\n1234", v.IMAGE_LIMIT + 1, False)["kind"] == "large-image"
