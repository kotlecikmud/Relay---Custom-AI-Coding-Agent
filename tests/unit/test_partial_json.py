import json

from backend.providers.partial_json import string_fields


def test_fields_grow_monotonically_and_end_equal_to_json_loads():
    full = json.dumps({"filepath": "src/a.py", "n": 5, "search_block": "def f():\n    return \"x\"\t# é 😀\n",
                       "flag": True, "replace_block": "new\\path"})
    last = ""
    for k in range(len(full) + 1):
        fields, _ = string_fields(full[:k])
        cur = fields.get("search_block", "")
        assert cur.startswith(last)
        last = cur
    fields, done = string_fields(full)
    real = json.loads(full)
    assert fields == {k: v for k, v in real.items() if isinstance(v, str)}
    assert done == {"filepath", "search_block", "replace_block"}


def test_unfinished_value_and_garbage():
    fields, done = string_fields('{"filepath": "src/a.py", "search_block": "def f():\\n    ret')
    assert fields == {"filepath": "src/a.py", "search_block": "def f():\n    ret"} and done == {"filepath"}
    assert string_fields("garbage") == ({}, set())
    assert string_fields('{"a":"x\\u00')[0] == {"a": "x"}
