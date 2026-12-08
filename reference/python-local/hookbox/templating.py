"""Bounded, data-only text templates with safe, tolerant runtime rendering.

The expression language can only index JSON payload data and apply a small
set of text filters. It never evaluates Python, accesses object attributes or
renders substituted text for a second time.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import math
from pathlib import PurePath
import re
from typing import Any, Iterator
from urllib.parse import quote


logger = logging.getLogger("hookbox.templates")
MAX_OUTPUT_BYTES = 1_048_576
_MAX_EXPRESSION_LENGTH = 4096
_MAX_EXPRESSIONS = 512
_MAX_PATH_DEPTH = 64
_MAX_FILTERS = 16
_MAX_NODES = 10_000
_MAX_DEPTH = 64
_MAX_WARNINGS = 32
_MISSING = object()
_OPENING = re.compile(r"\{(?:\{|%|#)")
_IDENTIFIER = re.compile(r"[^\W\d]\w*", re.UNICODE)
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_LOCATION = re.compile(r"^[A-Za-z0-9_.\[\]-]{0,256}$")


class TemplateError(ValueError):
    """A safe error code and message, containing no template or payload data."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _syntax() -> TemplateError:
    return TemplateError("template_syntax", "Invalid or unsupported template expression.")


def _limit() -> TemplateError:
    return TemplateError("template_limit", "Template rendering exceeded its resource limit.")


def _utf8_size(value: str, limit: int = MAX_OUTPUT_BYTES) -> int:
    # Every character needs at least one UTF-8 byte; avoid first allocating an
    # unbounded encoded copy of a supplied value.
    if len(value) > limit:
        raise _limit()
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        raise TemplateError("template_value", "Template value is not valid Unicode.") from None
    if size > limit:
        raise _limit()
    return size


def _text(value: str | PurePath) -> str:
    if isinstance(value, PurePath):
        return str(value)
    if type(value) is not str:
        raise TemplateError("template_value", "Expected template text.")
    return value


def contains_template(value: object) -> bool:
    """Recognize supported placeholders and unsupported template-tag attempts."""
    return isinstance(value, (str, PurePath)) and _OPENING.search(str(value)) is not None


def _expression_end(source: str, start: int) -> int | None:
    quote_char = None
    escaped = False
    first_close = None
    index = start
    # Quoted delimiters matter only while an expression can still fit within
    # its syntax limit. Re-scanning the remaining source for every malformed
    # quoted placeholder would otherwise make recovery quadratic.
    scan_end = min(len(source) - 1, start + _MAX_EXPRESSION_LENGTH + 1)
    while index < scan_end:
        char = source[index]
        if source.startswith("}}", index) and first_close is None:
            first_close = index
        if quote_char is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote_char:
                quote_char = None
        elif char in {"'", '"'}:
            quote_char = char
        elif source.startswith("}}", index):
            return index
        index += 1
    # A longer expression cannot be valid. Recover using an already observed
    # delimiter or a C-level search, without interpreting the rest character by
    # character. The caller marks the overlong fragment invalid.
    if first_close is not None:
        return first_close
    remaining_close = source.find("}}", index)
    return remaining_close if remaining_close != -1 else None


def _segments(source: str) -> Iterator[tuple[str, str]]:
    cursor = 0
    expressions = 0
    while (match := _OPENING.search(source, cursor)) is not None:
        if match.start() > cursor:
            yield "literal", source[cursor:match.start()]
        expressions += 1
        if expressions > _MAX_EXPRESSIONS:
            raise _limit()
        opening = match.group()
        start = match.end()
        end = _expression_end(source, start) if opening == "{{" else source.find("%}" if opening == "{%" else "#}", start)
        if end is None or end == -1:
            yield "invalid", ""
            return
        if opening != "{{" or end - start > _MAX_EXPRESSION_LENGTH:
            yield "invalid", ""
        else:
            yield "expression", source[start:end]
        cursor = end + 2
    if cursor < len(source):
        yield "literal", source[cursor:]


def _split_filters(expression: str) -> list[str]:
    result = []
    start = 0
    quote_char = None
    escaped = False
    brackets = []
    for index, char in enumerate(expression):
        if quote_char is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote_char:
                quote_char = None
        elif char in {"'", '"'}:
            quote_char = char
        elif char in "[(":
            brackets.append(char)
        elif char in "])":
            if not brackets or brackets.pop() != ("[" if char == "]" else "("):
                raise _syntax()
        elif char == "|" and not brackets:
            result.append(expression[start:index].strip())
            start = index + 1
    if quote_char is not None or brackets:
        raise _syntax()
    result.append(expression[start:].strip())
    if any(not part for part in result) or len(result) - 1 > _MAX_FILTERS:
        raise _syntax()
    return result


class _Parser:
    def __init__(self, source: str):
        self.source = source
        self.position = 0

    def space(self) -> None:
        while self.position < len(self.source) and self.source[self.position].isspace():
            self.position += 1

    def take(self, value: str) -> bool:
        self.space()
        if self.source.startswith(value, self.position):
            self.position += len(value)
            return True
        return False

    def identifier(self) -> str:
        self.space()
        match = _IDENTIFIER.match(self.source, self.position)
        if match is None:
            raise _syntax()
        self.position = match.end()
        return match.group()

    def end(self) -> None:
        self.space()
        if self.position != len(self.source):
            raise _syntax()

    def string(self) -> str:
        self.space()
        if self.position >= len(self.source) or self.source[self.position] not in {"'", '"'}:
            raise _syntax()
        delimiter = self.source[self.position]
        self.position += 1
        result = []
        escapes = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "\\": "\\", "/": "/", "'": "'", '"': '"'}
        while self.position < len(self.source):
            char = self.source[self.position]
            self.position += 1
            if char == delimiter:
                value = "".join(result)
                _utf8_size(value)
                return value
            if char != "\\":
                result.append(char)
                continue
            if self.position == len(self.source):
                raise _syntax()
            escaped = self.source[self.position]
            self.position += 1
            if escaped == "u":
                code = self.source[self.position:self.position + 4]
                if len(code) != 4 or not re.fullmatch(r"[0-9A-Fa-f]{4}", code):
                    raise _syntax()
                point = int(code, 16)
                self.position += 4
                if 0xD800 <= point <= 0xDBFF and self.source.startswith("\\u", self.position):
                    low = self.source[self.position + 2:self.position + 6]
                    if re.fullmatch(r"[0-9A-Fa-f]{4}", low or "") and 0xDC00 <= int(low, 16) <= 0xDFFF:
                        point = 0x10000 + ((point - 0xD800) << 10) + int(low, 16) - 0xDC00
                        self.position += 6
                result.append(chr(point))
            else:
                # Unknown escapes remain literal; they never invoke Python's
                # parser or emit warnings that could reveal quoted secrets.
                result.append(escapes.get(escaped, "\\" + escaped))
        raise _syntax()

    def literal(self) -> Any:
        self.space()
        if self.position < len(self.source) and self.source[self.position] in {"'", '"'}:
            return self.string()
        tail = self.source[self.position:]
        for token, value in (("null", None), ("None", None), ("true", True), ("True", True), ("false", False), ("False", False)):
            if tail.startswith(token) and (len(tail) == len(token) or not (tail[len(token)].isalnum() or tail[len(token)] == "_")):
                self.position += len(token)
                return value
        match = _NUMBER.match(self.source, self.position)
        if match is None:
            raise _syntax()
        self.position = match.end()
        try:
            value = json.loads(match.group())
        except ValueError:
            raise _syntax() from None
        if type(value) is float and not math.isfinite(value):
            raise _syntax()
        return value


@dataclass(frozen=True)
class _Expression:
    path: tuple[str | int, ...] | None
    literal: Any
    filters: tuple[tuple[str, Any], ...]


def _parse_expression(source: str) -> _Expression:
    parts = _split_filters(source)
    parser = _Parser(parts[0])
    parser.space()
    path = None
    literal = None
    if parser.source.startswith("payload", parser.position) and (len(parser.source) == parser.position + 7 or not (parser.source[parser.position + 7].isalnum() or parser.source[parser.position + 7] == "_")):
        parser.position += 7
        path_parts = []
        while True:
            if parser.take("."):
                path_parts.append(parser.identifier())
            elif parser.take("["):
                parser.space()
                if parser.position < len(parser.source) and parser.source[parser.position] in {"'", '"'}:
                    key = parser.string()
                else:
                    match = re.match(r"(?:0|[1-9][0-9]*)", parser.source[parser.position:])
                    if match is None or len(match.group()) > 9:
                        raise _syntax()
                    key = int(match.group())
                    parser.position += len(match.group())
                if not parser.take("]"):
                    raise _syntax()
                path_parts.append(key)
            else:
                break
            if len(path_parts) > _MAX_PATH_DEPTH:
                raise _limit()
        path = tuple(path_parts)
    else:
        literal = parser.literal()
    parser.end()
    filters = []
    for part in parts[1:]:
        parser = _Parser(part)
        name = parser.identifier()
        argument = None
        if name == "default":
            if not parser.take("("):
                raise _syntax()
            argument = parser.literal()
            if not parser.take(")"):
                raise _syntax()
        elif name not in {"tojson", "urlencode", "string"}:
            raise _syntax()
        parser.end()
        filters.append((name, argument))
    return _Expression(path, literal, tuple(filters))


def validate_template_syntax(value: str | PurePath) -> None:
    """Strict optional validation; runtime rendering itself remains tolerant."""
    source = _text(value)
    _utf8_size(source)
    for kind, content in _segments(source):
        if kind == "invalid":
            raise _syntax()
        if kind == "expression":
            _parse_expression(content)


def _scalar(value: Any, *, allow_null: bool = False) -> str:
    if value is _MISSING:
        raise TemplateError("template_missing", "Template payload value is missing.")
    if value is None:
        if allow_null:
            return ""
        raise TemplateError("template_null", "Template payload value is null.")
    if type(value) is str:
        return value
    if type(value) in {bool, int, float}:
        try:
            return json.dumps(value, allow_nan=False, separators=(",", ":"))
        except (ValueError, OverflowError):
            pass
    raise TemplateError("template_value", "Template value requires an explicit supported conversion.")


def _to_json(value: Any, limit: int) -> str:
    if value is _MISSING:
        raise TemplateError("template_missing", "Template payload value is missing.")
    nodes = 0
    text_bytes = 0
    active = set()

    def check(item: Any, depth: int) -> None:
        nonlocal nodes, text_bytes
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH:
            raise _limit()
        if type(item) is str:
            text_bytes += _utf8_size(item, limit)
            if text_bytes > limit:
                raise _limit()
        elif type(item) is float:
            if not math.isfinite(item):
                raise TemplateError("template_value", "Template value is not finite JSON.")
        elif item is None or type(item) in {bool, int}:
            return
        elif type(item) in {dict, list}:
            if id(item) in active:
                raise TemplateError("template_value", "Template value is not finite JSON.")
            active.add(id(item))
            try:
                if type(item) is dict:
                    for key, child in item.items():
                        if type(key) is not str:
                            raise TemplateError("template_value", "Template value is not JSON data.")
                        check(key, depth + 1)
                        check(child, depth + 1)
                else:
                    for child in item:
                        check(child, depth + 1)
            finally:
                active.remove(id(item))
        else:
            raise TemplateError("template_value", "Template value is not JSON data.")

    check(value, 0)
    chunks = []
    used = 0
    try:
        for chunk in json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":")).iterencode(value):
            used += _utf8_size(chunk, limit)
            if used > limit:
                raise _limit()
            chunks.append(chunk)
    except TemplateError:
        raise
    except (ValueError, OverflowError, RecursionError):
        raise TemplateError("template_value", "Template value is not JSON data.") from None
    return "".join(chunks)


def _evaluate(expression: _Expression, payload: Any, limit: int) -> str:
    value = expression.literal if expression.path is None else payload
    null_defaulted = False
    if expression.path is not None:
        for key in expression.path:
            if type(value) is dict and type(key) is str:
                value = value.get(key, _MISSING)
            elif type(value) is list and type(key) is int and key < len(value):
                value = value[key]
            else:
                value = _MISSING
            if value is _MISSING:
                break
    for name, argument in expression.filters:
        if name == "default":
            if value is _MISSING or value is None:
                value = argument
                null_defaulted = argument is None
        elif name == "tojson":
            value = _to_json(value, limit)
        elif name == "string":
            value = _scalar(value, allow_null=null_defaulted)
        elif name == "urlencode":
            raw = _scalar(value, allow_null=null_defaulted)
            _utf8_size(raw, limit)
            encoded = raw.encode("utf-8")
            safe = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~"
            if sum(1 if byte in safe else 3 for byte in encoded) > limit:
                raise _limit()
            value = quote(raw, safe="")
    result = _scalar(value, allow_null=null_defaulted)
    _utf8_size(result, limit)
    return result


class _Budget:
    def __init__(self, limit: int):
        self.limit = min(limit, MAX_OUTPUT_BYTES)
        self.input_bytes = 0
        self.output_bytes = 0
        self.nodes = 0
        self.warnings = 0

    def warning(self, code: str, location: str) -> None:
        if self.warnings <= _MAX_WARNINGS:
            safe_location = location if _LOCATION.fullmatch(location) else "field"
            safe_code = "template_warning_limit" if self.warnings == _MAX_WARNINGS else code
            logger.warning("template warning code=%s field=%s", safe_code, safe_location or "field")
        self.warnings += 1

    def input(self, source: str) -> None:
        self.input_bytes += _utf8_size(source, self.limit)
        if self.input_bytes > self.limit:
            raise _limit()

    def output(self, source: str) -> None:
        self.output_bytes += _utf8_size(source, self.limit)
        if self.output_bytes > self.limit:
            raise _limit()


def _render(source: str, payload: Any, budget: _Budget, location: str) -> str:
    try:
        budget.input(source)
        result = []
        for kind, content in _segments(source):
            if kind == "literal":
                rendered = content
            else:
                try:
                    if kind == "invalid":
                        raise _syntax()
                    rendered = _evaluate(_parse_expression(content), payload, budget.limit)
                except TemplateError as error:
                    if error.code == "template_limit":
                        raise
                    budget.warning(error.code, location)
                    rendered = ""
            budget.output(rendered)
            result.append(rendered)
        return "".join(result)
    except TemplateError as error:
        budget.warning(error.code, location)
        return ""


def render_text(value: str, payload: Any, *, max_output_bytes: int = MAX_OUTPUT_BYTES,
                field_path: str = "") -> str:
    """Render once; each erroneous placeholder becomes empty with a safe warning."""
    if type(max_output_bytes) is not int or max_output_bytes < 0:
        raise ValueError("Expected a nonnegative rendering byte limit")
    budget = _Budget(max_output_bytes)
    try:
        source = _text(value)
    except TemplateError as error:
        budget.warning(error.code, field_path)
        return ""
    return _render(source, payload, budget, field_path)


def render_value(value: Any, payload: Any, *, max_output_bytes: int = MAX_OUTPUT_BYTES,
                 field_path: str = "", render_keys: bool = False) -> Any:
    """Render a copied value tree using one shared byte/work/warning budget.

    Dictionary keys are fixed by default. Callers may opt in for free-form maps
    such as headers, environment variables and JSON bodies. Colliding rendered
    keys replace the affected map with an empty string instead of overwriting.
    """
    if type(max_output_bytes) is not int or max_output_bytes < 0:
        raise ValueError("Expected a nonnegative rendering byte limit")
    budget = _Budget(max_output_bytes)
    active = set()

    def walk(item: Any, depth: int, location: str) -> Any:
        budget.nodes += 1
        if budget.nodes > _MAX_NODES:
            raise _limit()
        if depth > _MAX_DEPTH:
            budget.warning("template_limit", location)
            return ""
        if type(item) is str:
            return _render(item, payload, budget, location)
        if isinstance(item, PurePath):
            rendered = _render(str(item), payload, budget, location)
            return type(item)(rendered) if rendered else ""
        if item is None or type(item) in {bool, int, float}:
            return item
        if type(item) not in {dict, list}:
            budget.warning("template_value", location)
            return ""
        if id(item) in active:
            budget.warning("template_value", location)
            return ""
        active.add(id(item))
        try:
            if type(item) is list:
                return [walk(child, depth + 1, f"{location}[{index}]") for index, child in enumerate(item)]
            result = {}
            for index, (key, child) in enumerate(item.items()):
                child_location = f"{location}[{index}]"
                rendered_key = _render(key, payload, budget, child_location) if render_keys and type(key) is str else key
                if rendered_key in result:
                    budget.warning("template_key_collision", location)
                    return ""
                result[rendered_key] = walk(child, depth + 1, child_location)
            return result
        finally:
            active.remove(id(item))

    try:
        return walk(value, 0, field_path)
    except TemplateError as error:
        budget.warning(error.code, field_path)
        return ""
