"""Payload templates are literal, bounded data substitutions, never code."""

from copy import deepcopy
import json
import logging
from pathlib import Path, PureWindowsPath

import pytest

from hookbox import templating
from hookbox.templating import (
    TemplateError, contains_template, render_text, render_value,
    validate_template_syntax,
)


@pytest.mark.parametrize("template,expected", [
    ("plain text", "plain text"),
    ("{{ payload.vm.name }}", "Привет 🙂"),
    ("prefix-{{payload.vm.name}}-suffix", "prefix-Привет 🙂-suffix"),
    ('{{ payload["vm"]["name"] }}', "Привет 🙂"),
    ("{{ payload.items[0]['a-b'] }}", "first"),
    ('{{ payload["a|b"] }}', "pipe"),
    ('{{ payload["a}b"] }}', "brace"),
    ("{{ payload.имя }}", "Русский ключ"),
    ("{{ payload.zero }}", "0"),
    ("{{ payload.false }}", "false"),
    ("{{ payload.true }}", "true"),
    ("{{ payload.number }}", "1.25"),
    ("{{ payload.empty }}", ""),
    ("{{ payload.null }}", ""),
])
def test_paths_and_scalar_values(template, expected):
    payload = {"vm": {"name": "Привет 🙂"}, "items": [{"a-b": "first"}], "a|b": "pipe", "a}b": "brace",
               "имя": "Русский ключ", "zero": 0, "false": False, "true": True, "number": 1.25, "empty": "", "null": None}
    validate_template_syntax(template)
    assert render_text(template, payload) == expected


def test_literal_expressions_escape_delimiters_without_breaking_windows_paths():
    assert render_text("{{ '{{' }} payload.name {{ '}}' }}", {}) == "{{ payload.name }}"
    assert render_text(r"C:\Scripts\{{ payload.file }}", {"file": "task.py"}) == r"C:\Scripts\task.py"
    assert render_text("ordinary }} closing braces", {}) == "ordinary }} closing braces"
    assert render_text("{{ '}} | {{' }}", {}) == "}} | {{"


@pytest.mark.parametrize("value,expected", [(0, "0"), (False, "false"), ("", ""), (None, "fallback"), ("value", "value")])
def test_default_replaces_null_but_preserves_false_zero_and_empty(value, expected):
    assert render_text("{{ payload.value | default('fallback') }}", {"value": value}) == expected


@pytest.mark.parametrize("literal,expected", [("'fallback'", "fallback"), ('"Привет"', "Привет"), ("0", "0"), ("false", "false"), ("true", "true"), ("null", ""), ("-1.5", "-1.5")])
def test_default_handles_missing_values_and_safe_scalar_literals(literal, expected, caplog):
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("{{ payload.missing | default(" + literal + ") }}", {}) == expected
    assert not caplog.records


def test_null_interpolation_warns_but_explicit_default_or_json_conversion_does_not(caplog):
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("prefix{{ payload.value }}suffix", {"value": None}, field_path="action.env[0]") == "prefixsuffix"
    assert len(caplog.records) == 1
    assert "template_null" in caplog.text and "action.env[0]" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("{{ payload.value | default('fallback') }}", {"value": None}) == "fallback"
        assert render_text("{{ payload.value | default(null) }}", {"value": None}) == ""
        assert render_text("{{ payload.value | tojson }}", {"value": None}) == "null"
    assert not caplog.records


def test_json_and_url_filters_preserve_data_and_allow_composition():
    payload = {"object": {"text": 'Привет "value"', "numbers": [1, None, False]}, "name": "a b/雪?&"}
    result = render_text("{{ payload.object | tojson }}", payload)
    assert json.loads(result) == payload["object"]
    assert "Привет" in result
    assert render_text("{{ payload.name | urlencode }}", payload) == "a%20b%2F%E9%9B%AA%3F%26"
    assert render_text("{{ payload.missing | default('a b') | urlencode }}", {}) == "a%20b"
    assert render_text("{{ payload.null | tojson }}", {"null": None}) == "null"
    assert render_text("{{ payload.n | string }}", {"n": 123}) == "123"


def test_bracket_string_escapes_and_quoted_default_are_data_only():
    assert render_text(r'''{{ payload['a\'b'] }}''', {"a'b": "single quote"}) == "single quote"
    assert render_text(r'''{{ payload["a\"b"] }}''', {'a"b': "double quote"}) == "double quote"
    assert render_text(r"{{ payload.x | default('\uD83D\uDE42') }}", {}) == "🙂"
    assert render_text(r"{{ payload.x | default('a\nb') }}", {}) == "a\nb"


def test_missing_and_bad_expressions_become_empty_without_revealing_values(caplog):
    payload = {"ok": "safe", "private": "private-payload-secret"}
    source = "A{{ payload.missing }}B{{ payload['private-template-secret']() }}C{{ payload.ok }}D"
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text(source, payload, field_path="action.settings[0]") == "ABCsafeD"
    assert len(caplog.records) == 2
    assert "template_missing" in caplog.text and "template_syntax" in caplog.text
    assert "action.settings[0]" in caplog.text
    assert "private-template-secret" not in caplog.text and "private-payload-secret" not in caplog.text


@pytest.mark.parametrize("expression", [
    "__import__('os').getcwd()", "payload.x()", "payload.items()", "payload['x']()",
    "payload.x + 1", "payload.x or 'fallback'", "payload.x * 1000000000", "payload[1:3]",
    "payload[-1]", "payload[True]", "payload[01]", "payload[1.5]", "env.SECRET", "globals()",
    "payload | unknown", "payload.x | default(payload.y)", "payload.x | default()",
    "payload.x | urlencode('argument')", "payload.x | tojson()", "payload.x |", "",
    "payload['unclosed]", "payload.x | default('unterminated)", "payload[x]",
])
def test_unsupported_expressions_never_execute_and_render_empty(expression, caplog):
    source = "before{{ " + expression + " }}after"
    with pytest.raises(TemplateError):
        validate_template_syntax(source)
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text(source, {"x": "private", "y": "other"}) == "beforeafter"
    assert len(caplog.records) == 1
    assert expression not in caplog.text or expression == ""


def test_json_keys_named_like_python_attributes_remain_plain_data(caplog):
    payload = {"__class__": {"__name__": "literal"}, "items": ["real data"]}
    assert render_text("{{ payload.__class__.__name__ }}", payload) == "literal"
    assert render_text("{{ payload.items[0] }}", payload) == "real data"
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("{{ payload.__class__.__mro__ }}", payload) == ""
    assert "template_missing" in caplog.text


def test_arbitrary_objects_and_subclasses_do_not_gain_attribute_or_method_access(caplog):
    class Trap:
        def __str__(self):
            pytest.fail("object string conversion executed")
        @property
        def secret(self):
            pytest.fail("object attribute accessed")
    class DictTrap(dict):
        def get(self, *args):
            pytest.fail("custom dictionary method called")
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("{{ payload.secret }}", Trap()) == ""
        assert render_text("{{ payload.secret }}", DictTrap(secret="private")) == ""
        assert render_text("{{ payload.value }}", {"value": Trap()}) == ""
        assert render_text("{{ payload.value | tojson }}", {"value": Trap()}) == ""


def test_substitution_never_reinterprets_payload_or_default_text(caplog):
    source = "{{ payload.value }}"
    supplied = "{{ payload.secret }} {% bad %} ; $(whoami) & |"
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text(source, {"value": supplied, "secret": "must not appear"}) == supplied
        assert render_text("{{ payload.missing | default('{{ payload.secret }}') }}", {}) == "{{ payload.secret }}"
    assert not caplog.records


def test_broken_opening_keeps_literal_prefix_and_unsupported_tags_are_not_run(caplog):
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("prefix {{ payload.missing", {}) == "prefix "
        assert render_text("a{% if payload.x %}b{% endif %}c", {}) == "abc"
        assert render_text("a{# unsupported comment #}b", {}) == "ab"
    assert len(caplog.records) == 4


@pytest.mark.parametrize("value", ["{{ payload.x }}", "{% unsupported %}", "{# unsupported #}", Path("{{ payload.x }}")])
def test_marker_detection_matches_runtime_attempts(value):
    assert contains_template(value)
    assert not contains_template("ordinary text")
    assert not contains_template(None)


def test_recursive_value_render_copies_data_preserves_types_and_fixed_keys():
    source = {"{{ payload.key }}": ["{{ payload.n }}", 123, True, None], "path": Path("scripts/{{ payload.file }}.py")}
    before = deepcopy(source)
    result = render_value(source, {"key": "dynamic", "n": 1, "file": "task"})
    assert source == before
    assert result == {"{{ payload.key }}": ["1", 123, True, None], "path": Path("scripts/task.py")}
    assert result is not source and result["{{ payload.key }}"] is not source["{{ payload.key }}"]
    assert render_value(PureWindowsPath(r"C:\Scripts\{{ payload.file }}.py"), {"file": "task"}) == PureWindowsPath(r"C:\Scripts\task.py")


def test_empty_rendered_path_is_empty_text_and_never_current_directory():
    assert render_value(Path("{{ payload.missing }}"), {}) == ""


def test_freeform_map_keys_can_render_and_collision_never_overwrites(caplog):
    source = {"env": {"{{ payload.key }}": "{{ payload.value }}"}, "body": {"fixed": 42}}
    assert render_value(source, {"key": "VALUE", "value": "text"}, render_keys=True) == {"env": {"VALUE": "text"}, "body": {"fixed": 42}}
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        result = render_value({"headers": {"{{ payload.key }}": "first", "same": "second"}, "other": "kept"}, {"key": "same"}, render_keys=True)
    assert result == {"headers": "", "other": "kept"}
    assert "template_key_collision" in caplog.text


def test_render_byte_budget_is_shared_and_counts_unicode_bytes(caplog):
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_value(["{{ payload.x }}", "{{ payload.x }}"], {"x": "x" * 40}, max_output_bytes=60) == ["x" * 40, ""]
        assert render_text("{{ payload.x }}", {"x": "🙂" * 20}, max_output_bytes=60) == ""
    assert "template_limit" in caplog.text


@pytest.mark.parametrize("filter_name,value", [("tojson", {"x": "a" * 200}), ("urlencode", "/" * 30), ("string", "a" * 200)])
def test_filters_respect_output_budget(filter_name, value, caplog):
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("{{ payload.value | " + filter_name + " }}", {"value": value}, max_output_bytes=80) == ""
    assert "template_limit" in caplog.text


def test_huge_template_expression_count_and_nested_values_are_bounded(caplog):
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("{{ payload.x }}" * 513, {"x": ""}) == ""
        assert render_value([0] * 10_001, {}) == ""
        nested = "leaf"
        for _ in range(70):
            nested = [nested]
        result = render_value(nested, {})
    for _ in range(65):
        result = result[0]
    assert result == ""
    assert "template_limit" in caplog.text


def test_malformed_quoted_placeholder_recovery_does_not_scan_the_remaining_source(monkeypatch):
    class TrackedText(str):
        reads = 0
        def __getitem__(self, key):
            if type(key) is int:
                self.reads += 1
            return super().__getitem__(key)
    monkeypatch.setattr(templating, "_MAX_EXPRESSION_LENGTH", 64)
    source = TrackedText("payload['unterminated }}" + "x" * 100_000)
    assert templating._expression_end(source, 0) == source.find("}}")
    assert source.reads <= 65
    # The bound applies independently to many malformed placeholders as well.
    sources = [TrackedText(source) for _ in range(128)]
    assert all(templating._expression_end(item, 0) == item.find("}}") for item in sources)
    assert sum(item.reads for item in sources) <= 128 * 65


def test_overlong_expression_recovery_preserves_suffix_and_later_placeholders(monkeypatch, caplog):
    monkeypatch.setattr(templating, "_MAX_EXPRESSION_LENGTH", 32)
    source = "prefix{{ payload['" + "x" * 1000 + "'] }}suffix {{ payload.good }}"
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text(source, {"good": "kept"}) == "prefixsuffix kept"
    assert len(caplog.records) == 1 and "template_syntax" in caplog.text


def test_cycles_and_invalid_unicode_are_empty_and_logs_are_safe(caplog):
    cycle = []
    cycle.append(cycle)
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_value(cycle, {}) == [""]
        assert render_text("{{ payload.bad }}", {"bad": "\ud800"}) == ""
        assert render_text("{{ payload.value | tojson }}", {"value": cycle}) == ""
        assert render_text("{{ payload.no }}", {}, field_path='private["secret"]') == ""
    assert "secret" not in caplog.text and "\ud800" not in caplog.text


def test_warning_count_is_bounded_without_exposing_expression_text(caplog):
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("{{ payload.private_secret }}" * 100, {}) == ""
    assert len(caplog.records) == 33
    assert "template_warning_limit" in caplog.text
    assert "private_secret" not in caplog.text


def test_nonfinite_json_and_objects_need_explicit_valid_conversion(caplog):
    with caplog.at_level(logging.WARNING, logger="hookbox.templates"):
        assert render_text("{{ payload.object }}", {"object": {"private": "value"}}) == ""
        assert render_text("{{ payload.number }}", {"number": float("inf")}) == ""
        assert render_text("{{ payload.number | tojson }}", {"number": float("nan")}) == ""
    assert "private" not in caplog.text


def test_strict_validator_reports_only_safe_error_details():
    with pytest.raises(TemplateError) as error:
        validate_template_syntax("{{ payload['private-template-secret']() }}")
    assert error.value.code == "template_syntax"
    assert "private-template-secret" not in str(error.value)
    with pytest.raises(TemplateError):
        validate_template_syntax("{{ payload.x | unknown }}")
