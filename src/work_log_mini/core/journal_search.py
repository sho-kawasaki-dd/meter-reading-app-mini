from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from work_log_mini.core.errors import WorkLogError

_MAX_RAW_QUERY_LENGTH = 500
_MAX_NORMALIZED_QUERY_LENGTH = 100
_MAX_QUERY_TERMS = 5
_EXCERPT_CONTEXT = 20
_HALFWIDTH_VOICED_MARKS = {"\uff9e", "\uff9f"}


@dataclass(frozen=True, slots=True)
class SearchTextMatch:
    source_index: int
    excerpt: str
    highlight_ranges: tuple[tuple[int, int], ...]


def normalize_search_text(text: str) -> str:
    """検索語と本文を同一の Unicode 正規化規則で正規化する。"""
    normalized, _ = _normalize_with_spans(text)
    return normalized


def parse_search_terms(query: str) -> tuple[str, ...]:
    """検索語を正規化・分割し、入力上限を検証する。"""
    if len(query) > _MAX_RAW_QUERY_LENGTH:
        raise WorkLogError("検索語は正規化前 500 文字以内で入力してください。")

    normalized = " ".join(normalize_search_text(query).split())
    if len(normalized) > _MAX_NORMALIZED_QUERY_LENGTH:
        raise WorkLogError("正規化後の検索語は 100 文字以内で入力してください。")

    terms = normalized.split(" ")
    if len(terms) > _MAX_QUERY_TERMS:
        raise WorkLogError("検索語は 5 語以内で入力してください。")
    return tuple(dict.fromkeys(term for term in terms if term))


def match_search_texts(
    texts: Sequence[str], terms: Sequence[str]
) -> tuple[SearchTextMatch, ...] | None:
    """複数本文を AND 照合し、該当本文ごとの抜粋と強調範囲を返す。"""
    unique_terms = tuple(dict.fromkeys(term for term in terms if term))
    if not unique_terms:
        return ()

    normalized_texts = [_normalize_with_spans(text) for text in texts]
    matches_by_source: list[list[tuple[int, int]]] = []
    found_terms: set[str] = set()

    for normalized, _ in normalized_texts:
        source_matches: list[tuple[int, int]] = []
        for term in unique_terms:
            term_matches = _find_occurrences(normalized, term)
            if term_matches:
                found_terms.add(term)
                source_matches.extend(term_matches)
        matches_by_source.append(source_matches)

    if len(found_terms) != len(unique_terms):
        return None

    result: list[SearchTextMatch] = []
    for source_index, source_matches in enumerate(matches_by_source):
        if not source_matches:
            continue
        normalized, origin_spans = normalized_texts[source_index]
        excerpt, highlights = _make_excerpt(texts[source_index], origin_spans, source_matches)
        result.append(SearchTextMatch(source_index, excerpt, highlights))
    return tuple(result)


def _normalize_with_spans(text: str) -> tuple[str, list[tuple[int, int]]]:
    normalized_chars: list[str] = []
    origin_spans: list[tuple[int, int]] = []
    index = 0

    while index < len(text):
        start = index
        char = text[index]
        if char == "\r" and index + 1 < len(text) and text[index + 1] == "\n":
            index += 2
            normalized_chars.append(" ")
            origin_spans.append((start, index))
            continue
        if char in "\r\n\t":
            index += 1
            normalized_chars.append(" ")
            origin_spans.append((start, index))
            continue

        index += 1
        while index < len(text) and _is_combining_mark(text[index]):
            index += 1

        cluster = text[start:index]
        folded = unicodedata.normalize("NFKC", cluster).casefold()
        folded = "".join(_katakana_to_hiragana(char) for char in folded)
        normalized_chars.extend(folded)
        origin_spans.extend([(start, index)] * len(folded))

    return "".join(normalized_chars), origin_spans


def _is_combining_mark(char: str) -> bool:
    return unicodedata.category(char).startswith("M") or char in _HALFWIDTH_VOICED_MARKS


def _katakana_to_hiragana(char: str) -> str:
    codepoint = ord(char)
    if 0x30A1 <= codepoint <= 0x30F6:
        return chr(codepoint - 0x60)
    return char


def _find_occurrences(text: str, term: str) -> list[tuple[int, int]]:
    occurrences: list[tuple[int, int]] = []
    start = 0
    while (index := text.find(term, start)) >= 0:
        occurrences.append((index, index + len(term)))
        start = index + 1
    return occurrences


def _make_excerpt(
    original: str,
    origin_spans: list[tuple[int, int]],
    normalized_matches: list[tuple[int, int]],
) -> tuple[str, tuple[tuple[int, int], ...]]:
    earliest_start, earliest_end = min(normalized_matches)
    match_start = origin_spans[earliest_start][0]
    match_end = origin_spans[earliest_end - 1][1]
    excerpt_start = max(0, match_start - _EXCERPT_CONTEXT)
    excerpt_end = min(len(original), match_end + _EXCERPT_CONTEXT)

    cluster_spans = list(dict.fromkeys(origin_spans))
    for start, end in cluster_spans:
        if start < excerpt_start < end:
            excerpt_start = start
        if start < excerpt_end < end:
            excerpt_end = end

    display_chars: list[str] = []
    display_origins: list[tuple[int, int] | None] = []
    if excerpt_start:
        display_chars.append("…")
        display_origins.append(None)

    index = excerpt_start
    while index < excerpt_end:
        if original[index] in "\r\n\t":
            end = index + 1
            while end < excerpt_end and original[end] in "\r\n\t":
                end += 1
            display_chars.append(" ")
            display_origins.append((index, end))
            index = end
        else:
            display_chars.append(original[index])
            display_origins.append((index, index + 1))
            index += 1

    if excerpt_end < len(original):
        display_chars.append("…")
        display_origins.append(None)

    highlight_origins = [
        (
            min(origin_spans[position][0] for position in range(start, end)),
            max(origin_spans[position][1] for position in range(start, end)),
        )
        for start, end in normalized_matches
    ]
    display_ranges: list[tuple[int, int]] = []
    for display_index, origin in enumerate(display_origins):
        if origin is None or not any(
            origin[0] < match_end and match_start < origin[1]
            for match_start, match_end in highlight_origins
        ):
            continue
        if display_ranges and display_ranges[-1][1] == display_index:
            display_ranges[-1] = (display_ranges[-1][0], display_index + 1)
        else:
            display_ranges.append((display_index, display_index + 1))

    return "".join(display_chars), tuple(display_ranges)
