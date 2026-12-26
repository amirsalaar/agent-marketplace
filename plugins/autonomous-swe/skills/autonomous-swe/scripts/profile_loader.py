#!/usr/bin/env python3
"""Minimal zero-dependency loader for repo-profile.yaml (uses PyYAML if installed)."""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        return val[1:-1]
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?[0-9]+", val):
        return int(val)
    if re.fullmatch(r"-?[0-9]+\.[0-9]+", val):
        return float(val)
    if val == "[]":
        return []
    if val == "{}":
        return {}
    return val


def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def _simple_yaml_load(text: str) -> Any:
    """Parse indentation-based YAML subset used by repo-profile.yaml."""
    raw_lines: list[tuple[int, str]] = []
    for line in text.splitlines():
        cleaned = _strip_comment(line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        raw_lines.append((indent, cleaned.lstrip(" ")))

    def parse_block(index: int, base_indent: int) -> tuple[Any, int]:
        if index >= len(raw_lines):
            return {}, index
        is_list = raw_lines[index][1].startswith("- ") or raw_lines[index][1] == "-"
        if is_list:
            items: list[Any] = []
            while index < len(raw_lines):
                indent, content = raw_lines[index]
                if indent < base_indent or indent > base_indent:
                    break
                if not (content.startswith("- ") or content == "-"):
                    break
                rest = content[2:].strip() if content.startswith("- ") else ""
                index += 1
                if not rest:
                    if index < len(raw_lines) and raw_lines[index][0] > indent:
                        child, index = parse_block(index, raw_lines[index][0])
                        items.append(child)
                    else:
                        items.append(None)
                elif ":" in rest and not (rest.startswith('"') or rest.startswith("'")):
                    k, v = rest.split(":", 1)
                    item_dict: dict[str, Any] = {}
                    v_str = v.strip()
                    if v_str:
                        item_dict[k.strip()] = _parse_scalar(v_str)
                    elif index < len(raw_lines) and raw_lines[index][0] > indent + 2:
                        child, index = parse_block(index, raw_lines[index][0])
                        item_dict[k.strip()] = child
                    else:
                        item_dict[k.strip()] = None
                    if index < len(raw_lines) and raw_lines[index][0] > indent:
                        sibling_indent = raw_lines[index][0]
                        extra, index = parse_block(index, sibling_indent)
                        if isinstance(extra, dict):
                            item_dict.update(extra)
                    items.append(item_dict)
                else:
                    items.append(_parse_scalar(rest))
            return items, index

        mapping: dict[str, Any] = {}
        while index < len(raw_lines):
            indent, content = raw_lines[index]
            if indent < base_indent or indent > base_indent or content.startswith("- "):
                break
            if ":" not in content:
                raise ValueError(f"Malformed YAML line: {content!r}")
            k, v = content.split(":", 1)
            key = k.strip()
            val_str = v.strip()
            index += 1
            if val_str:
                mapping[key] = _parse_scalar(val_str)
            elif index < len(raw_lines) and raw_lines[index][0] > indent:
                child, index = parse_block(index, raw_lines[index][0])
                mapping[key] = child
            else:
                mapping[key] = None
        return mapping, index

    if not raw_lines:
        return {}
    result, _ = parse_block(0, raw_lines[0][0])
    return result


def load_profile(profile_path: str | Path) -> dict[str, Any]:
    path = Path(profile_path)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        try:
            import yaml  # type: ignore

            data = yaml.safe_load(text)
        except ImportError:
            data = _simple_yaml_load(text)
    if not isinstance(data, dict):
        raise ValueError(f"Profile at {path} must deserialize to an object/dict")
    return data


def match_glob(path_str: str, pattern: str) -> bool:
    """Match POSIX repo-relative file paths against glob patterns including **."""
    norm_path = path_str.lstrip("./")
    norm_pat = pattern.lstrip("./")
    regex_parts: list[str] = ["^"]
    i = 0
    n = len(norm_pat)
    while i < n:
        if norm_pat[i : i + 3] == "**/":
            regex_parts.append("(?:.*/)?")
            i += 3
        elif norm_pat[i : i + 2] == "**":
            regex_parts.append(".*")
            i += 2
        elif norm_pat[i] == "*":
            regex_parts.append("[^/]*")
            i += 1
        elif norm_pat[i] == "?":
            regex_parts.append("[^/]")
            i += 1
        else:
            regex_parts.append(re.escape(norm_pat[i]))
            i += 1
    regex_parts.append("$")
    if re.match("".join(regex_parts), norm_path):
        return True
    return fnmatch.fnmatch(norm_path, norm_pat)


def scopes_overlap(scope_a: str, scope_b: str) -> bool:
    """Conservative overlap check between two file paths or glob scopes."""
    a = scope_a.lstrip("./")
    b = scope_b.lstrip("./")
    if a == b:
        return True
    if match_glob(a, b) or match_glob(b, a):
        return True
    a_prefix = re.split(r"[*?\[\]]", a, maxsplit=1)[0]
    b_prefix = re.split(r"[*?\[\]]", b, maxsplit=1)[0]
    if a_prefix != a and b.startswith(a_prefix):
        return True
    if b_prefix != b and a.startswith(b_prefix):
        return True
    return False
