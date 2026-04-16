from __future__ import annotations

import pytest

from mindgarden_nightshift.errors import SchemaValidationError
from mindgarden_nightshift.sdk import _extract_json


def test_extract_json_bare_object() -> None:
    assert _extract_json('{"a": 1}') == {"a": 1}


def test_extract_json_fenced() -> None:
    text = "Here you go:\n```json\n[{\"x\": 2}]\n```\nThanks!"
    assert _extract_json(text) == [{"x": 2}]


def test_extract_json_prefixed_prose() -> None:
    text = "Sure — {\"a\": [1, 2]}"
    assert _extract_json(text) == {"a": [1, 2]}


def test_extract_json_invalid_raises() -> None:
    with pytest.raises(SchemaValidationError):
        _extract_json("nope not json at all")
