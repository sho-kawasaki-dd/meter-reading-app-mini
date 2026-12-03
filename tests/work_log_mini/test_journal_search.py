from __future__ import annotations

import pytest

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.journal_search import (
    match_search_texts,
    normalize_search_text,
    parse_search_terms,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ＡＢＣ１２３", "abc123"),
        ("ｶﾞｯｺｳｰ", "がっこうー"),
        ("ガッコウー", "がっこうー"),
        ("カ\u3099", "が"),
        ("ｰ", "ー"),
        ("\uff9e", "\u3099"),
        ("\uff9f", "\u309a"),
        ("\u3099\uff9e\uff9f", "\u3099\u3099\u309a"),
    ],
)
def test_normalize_search_text_applies_nfkc_casefold_and_kana_mapping(
    text: str, expected: str
) -> None:
    assert normalize_search_text(text) == expected


def test_parse_search_terms_normalizes_and_splits_full_width_and_ascii_spaces() -> None:
    assert parse_search_terms("  ＫＡＮＡ　１２３\t") == ("kana", "123")


def test_parse_search_terms_returns_empty_for_whitespace_only_input() -> None:
    assert parse_search_terms(" \u3000\t\r\n") == ()


def test_parse_search_terms_accepts_inclusive_length_and_term_limits() -> None:
    assert parse_search_terms(" " * 499 + "a") == ("a",)
    assert parse_search_terms("a" * 100) == ("a" * 100,)
    assert parse_search_terms("a b c d e") == ("a", "b", "c", "d", "e")


def test_parse_search_terms_deduplicates_after_counting_duplicate_terms() -> None:
    assert parse_search_terms("漏水 漏水") == ("漏水",)
    with pytest.raises(WorkLogError, match="5 語以内"):
        parse_search_terms("漏水 漏水 漏水 漏水 漏水 漏水")


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("x" * 501, "正規化前 500 文字以内"),
        ("ß" * 51, "正規化後の検索語は 100 文字以内"),
    ],
)
def test_parse_search_terms_enforces_raw_and_normalized_length_limits(
    query: str, message: str
) -> None:
    with pytest.raises(WorkLogError, match=message):
        parse_search_terms(query)


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("ß", "s"),
        ("㍻", "平"),
        ("℃", "c"),
        ("ｶﾞ", "が"),
        ("か\u3099", "が"),
    ],
)
def test_partial_normalized_expansion_highlights_the_whole_original_cluster(
    text: str, query: str
) -> None:
    matches = match_search_texts([text], parse_search_terms(query))

    assert matches is not None
    assert len(matches) == 1
    assert matches[0].excerpt == text
    assert matches[0].highlight_ranges == ((0, len(text)),)


def test_match_search_texts_requires_every_term_across_all_sources() -> None:
    terms = parse_search_terms("漏水 点検")

    matches = match_search_texts(["漏水"], terms)
    assert matches is None

    matches = match_search_texts(["漏水の記録", "定期点検"], terms)
    assert matches is not None
    assert [match.source_index for match in matches] == [0, 1]


def test_match_search_texts_uses_earliest_text_position_not_query_order() -> None:
    matches = match_search_texts(["xx second xx first ending"], parse_search_terms("first second"))

    assert matches is not None
    assert matches[0].highlight_ranges == ((3, 9), (13, 18))
    assert matches[0].excerpt == "xx second xx first ending"


def test_newlines_do_not_join_single_word_but_can_separate_and_terms() -> None:
    assert match_search_texts(["漏\n水"], parse_search_terms("漏水")) is None
    matches = match_search_texts(["漏\n水"], parse_search_terms("漏 水"))
    assert matches is not None
    assert matches[0].excerpt == "漏 水"
    assert matches[0].highlight_ranges == ((0, 1), (2, 3))


def test_excerpt_folds_whitespace_and_highlights_final_display_positions() -> None:
    text = "x" * 30 + "漏\r\n水\t点検" + "y" * 30

    matches = match_search_texts([text], parse_search_terms("漏 水"))

    assert matches is not None
    assert matches[0].excerpt == "…" + "x" * 20 + "漏 水 点検" + "y" * 14 + "…"
    assert matches[0].highlight_ranges == ((21, 22), (23, 24))


@pytest.mark.parametrize("query", ["ab cd", "abc bcd"])
def test_overlapping_and_adjacent_highlight_ranges_are_merged(query: str) -> None:
    matches = match_search_texts(["abcd"], parse_search_terms(query))

    assert matches is not None
    assert matches[0].highlight_ranges == ((0, 4),)


def test_numeric_and_time_values_are_matched_as_plain_text() -> None:
    matches = match_search_texts(["使用量 1.250、時刻 07:30"], parse_search_terms("1.250 07:30"))

    assert matches is not None
    assert matches[0].excerpt == "使用量 1.250、時刻 07:30"
