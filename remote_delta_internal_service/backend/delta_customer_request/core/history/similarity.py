"""Chinese-friendly deterministic similarity scoring.

The Delta workflow uses this module for both historical repair search and
parts-name matching.  The scoring intentionally stays deterministic, but it
must distinguish a precise multi-part fault description from a broad short
keyword such as ``漏油``.  Otherwise a generic same-vehicle history row can
pollute downstream issue analysis and material selection.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import re
from typing import Any


def normalize_text(value: Any) -> str:
    """Normalize free-form text for matching."""

    return re.sub(r"[\s\-_/，。,:：()（）~～]+", "", str(value or "")).lower()


def normalize_token_text(value: Any) -> str:
    """Normalize model and material tokens conservatively."""

    return re.sub(r"[^0-9a-zA-Z一-龥]+", "", str(value or "")).lower()


def extract_fault_text(value: Any) -> str:
    """Extract the user-entered fault detail from a host-composed description.

    The FastAPI host preserves customer, location, and problem-type context in
    one display description.  Historical repair matching should compare only
    the actual fault detail after ``问题描述：`` when that label is present;
    otherwise short exact histories can be diluted by unrelated metadata.
    """

    text = str(value or "").strip()
    match = re.search(r"问题描述[:：]\s*(.*?)(?:[;；]\s*(?:报修地点|提交客户|问题类型)[:：]|$)", text)
    if match:
        return match.group(1).strip()
    return text


def char_ngram_jaccard(left: str, right: str, n: int = 2) -> float:
    """Return a small Chinese-friendly n-gram Jaccard score."""

    if not left or not right:
        return 0.0
    if len(left) < n or len(right) < n:
        return 1.0 if left == right else 0.0
    left_set = {left[idx : idx + n] for idx in range(len(left) - n + 1)}
    right_set = {right[idx : idx + n] for idx in range(len(right) - n + 1)}
    union = left_set | right_set
    return len(left_set & right_set) / len(union) if union else 0.0


def similarity_score(left_value: Any, right_value: Any) -> float:
    """Score semantic-ish similarity for short Chinese maintenance text.

    Exact and near-exact descriptions should score highly.  Containment is only
    treated as strong evidence when the shorter side covers a meaningful share
    of the longer side; a two-character keyword contained in a full fault
    sentence is deliberately capped as weak evidence.
    """

    left = normalize_text(extract_fault_text(left_value))
    right = normalize_text(extract_fault_text(right_value))
    if not left or not right:
        return 0.0
    score = max(SequenceMatcher(None, left, right).ratio(), char_ngram_jaccard(left, right))
    if left in right or right in left:
        shorter_len = min(len(left), len(right))
        longer_len = max(len(left), len(right))
        coverage = shorter_len / longer_len if longer_len else 0.0
        if coverage >= 0.7:
            containment_score = 0.92
        elif shorter_len <= 2:
            containment_score = 0.30 + 0.35 * coverage
        else:
            containment_score = 0.55 + 0.35 * coverage
        score = max(score, containment_score)
    return round(score, 4)
