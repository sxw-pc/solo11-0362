"""Boundaries shared by direct callers, CLI commands, and replay."""

import json
import re


class Rejected(Exception):
    def __init__(self, code, **details):
        super().__init__(code)
        self.result = {"status": "rejected", "code": code, **details}


def need(condition, code, **details):
    if not condition:
        raise Rejected(code, **details)


def fields(value, required, optional=()):
    need(isinstance(value, dict), "expected_object")
    missing = sorted(set(required) - value.keys())
    unknown = sorted(value.keys() - set(required) - set(optional))
    need(not missing and not unknown, "invalid_fields", missing=missing, unknown=unknown)
    return value


def identifier(value, field="id"):
    need(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value),
         "invalid_identifier", field=field)
    return value


def text(value, field="text", limit=256):
    need(isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value,
         "invalid_text", field=field)
    return value


def number(value, field, low=0, high=2**53 - 1):
    need(type(value) is int and low <= value <= high, "invalid_integer", field=field)
    return value


def boolean(value, field):
    need(type(value) is bool, "invalid_boolean", field=field)
    return value


def choices(value, allowed, field):
    need(isinstance(value, str) and value in allowed, "invalid_choice", field=field)
    return value


def sequence(value, field, low=0, high=128):
    need(isinstance(value, list) and low <= len(value) <= high, "invalid_list", field=field)
    return value


def unique(values, field):
    need(len(values) == len(set(values)), "duplicate_value", field=field)
    return values


def _pairs(items):
    value = {}
    for key, child in items:
        need(key not in value, "duplicate_json_key", field=key)
        value[key] = child
    return value


def _bad_constant(token):
    raise Rejected("invalid_json_constant", token=token)


def loads(raw):
    need(isinstance(raw, str) and len(raw) <= 262_144, "json_size_limit")
    try:
        value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_bad_constant)
    except (ValueError, OverflowError, RecursionError) as error:
        raise Rejected("invalid_json") from error
    _bounded(value)
    return value


def _bounded(value, depth=0):
    need(depth <= 24, "json_depth_limit")
    if isinstance(value, dict):
        need(len(value) <= 1024, "json_object_limit")
        for key, child in value.items():
            need(isinstance(key, str) and len(key) <= 256, "invalid_json_key")
            _bounded(child, depth + 1)
    elif isinstance(value, list):
        need(len(value) <= 1024, "json_array_limit")
        for child in value:
            _bounded(child, depth + 1)
    elif isinstance(value, str):
        need(len(value) <= 16384, "json_string_limit")
        need(not any(0xD800 <= ord(ch) <= 0xDFFF for ch in value), "invalid_unicode")
    else:
        need(value is None or type(value) in (int, bool), "invalid_json_scalar")
        if type(value) is int:
            need(abs(value) < 2**63, "json_integer_limit")


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
