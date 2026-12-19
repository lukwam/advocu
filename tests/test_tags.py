"""Tests for Advocu tag vocabularies, normalization and lookup."""

import pytest

from advocu.tags import TAGS_ALL
from advocu.tags import TAGS_DRAFT
from advocu.tags import check_tags
from advocu.tags import normalize_tag
from advocu.tags import search_tags
from advocu.tags import suggest_tags
from advocu.tags import validate_tags


def test_tag_counts_and_trailing_space_entries():
    assert len(TAGS_DRAFT) == 86
    assert len(set(TAGS_DRAFT)) == 86
    assert len(TAGS_ALL) == 331
    assert len(set(TAGS_ALL)) == 331
    assert "Cloud - BigQuery " in TAGS_DRAFT
    assert "Cloud - Conversational Data Analytics " in TAGS_DRAFT
    assert "Cloud - BigQuery" in TAGS_ALL


def test_normalize_tag_handles_trailing_spaces_and_case():
    assert normalize_tag("Cloud - BigQuery", for_draft=True) == ("Cloud - BigQuery ", True)
    assert normalize_tag("cloud - bigquery", for_draft=True) == ("Cloud - BigQuery ", True)
    assert normalize_tag("Cloud - BigQuery ", for_draft=False) == ("Cloud - BigQuery", True)
    assert normalize_tag("Unknown Tag", for_draft=True) == ("Unknown Tag", False)


def test_validate_tags_warns_by_default_and_raises_when_strict():
    with pytest.warns(UserWarning, match="Unknown Advocu draft tag"):
        out = validate_tags(["AI", "Cloud - BigQuery", "Brand New Tag"], for_draft=True, strict=False)
    assert out == ["AI", "Cloud - BigQuery ", "Brand New Tag"]

    with pytest.raises(ValueError, match="Unknown Advocu draft tag"):
        validate_tags(["Brand New Tag"], for_draft=True, strict=True)

    assert validate_tags(["Kubernetes"], for_draft=False, strict=True) == ["Kubernetes"]


def test_search_tags():
    draft_bq = search_tags("bigquery", scope="draft")
    assert draft_bq == ["Cloud - BigQuery "]

    all_bq = search_tags("bigquery", scope="all")
    assert "Cloud - BigQuery" in all_bq
    assert "ML Products - BigQuery ML" in all_bq

    assert len(search_tags(scope="draft")) == 86
    assert len(search_tags(scope="all")) == 331

    with pytest.raises(ValueError, match="Unknown tag scope"):
        search_tags("ai", scope="invalid")


def test_suggest_tags_and_pure_check_tags_suggestions():
    assert "AI - Gemini" in suggest_tags("AI - Gemni", for_draft=True)
    assert "Cloud - BigQuery " in suggest_tags("Cloud - BigQuerry", for_draft=True)
    assert suggest_tags("   ", for_draft=True) == []

    # check_tags is pure (no warning emission) and embeds close-match suggestions in warnings/errors
    normalized, warning_list = check_tags(["AI - Gemni", "Cloud - BigQuery"], for_draft=True, strict=False)
    assert normalized == ["AI - Gemni", "Cloud - BigQuery "]
    assert len(warning_list) == 1
    assert "did you mean" in warning_list[0]
    assert "'AI - Gemini'" in warning_list[0]

    with pytest.raises(ValueError, match=r"did you mean.*'AI - Gemini'"):
        check_tags(["AI - Gemni"], for_draft=True, strict=True)
