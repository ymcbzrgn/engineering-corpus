"""Query forms: lexical tools also get the query as keywords, made by one fixed rule from the query alone, so
no competitor's query is tuned by hand and nothing looks at the answers."""

import pytest

from engineering_corpus.bench.forms import MAX_TERMS, keywords


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("sign a value with HMAC and verify the signature", "HMAC verify signature"),
        ("DocumentConverter base class with accepts and convert methods", "DocumentConverter accepts convert"),
        ("QueryStatus enum", "QueryStatus enum"),
        ("SymphonyElixir.Workspace module", "SymphonyElixir.Workspace"),
        ("reject a signed value whose timestamp is older than max_age", "reject timestamp max_age"),
        ("retry retry Retry", "retry"),
        ("run your own croc relay server", "croc relay server"),
    ],
)
def test_keywords_keep_identifiers_then_the_longest_words_in_query_order(query: str, expected: str) -> None:
    assert keywords(query) == expected
    assert len(keywords(query).split()) <= MAX_TERMS


def test_a_query_of_stopwords_only_goes_out_as_written() -> None:
    assert keywords("how to do it") == "how to do it"
