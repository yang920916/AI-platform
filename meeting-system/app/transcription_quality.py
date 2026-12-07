"""Conservative post-processing for common Whisper hallucination patterns.

This module intentionally does not try to decide whether a real spoken sentence is
relevant to a meeting.  It only removes signals that are strong enough to indicate
an ASR failure: known subtitle-credit boilerplate, very low-confidence speech, and
dense runs of verbatim repetition.
"""

from __future__ import annotations

import re


_KNOWN_HALLUCINATION_PATTERNS = (
    re.compile(r"(?:中文)?字幕(?:由|：|:)?(?:志願者|志愿者|組|组|提供|製作|制作|翻譯|翻译)"),
    re.compile(r"(?:字幕|翻譯|翻译).{0,20}amara\s*\.\s*org", re.IGNORECASE),
    re.compile(r"amara\s*\.\s*org.{0,20}(?:字幕|社群|社区)", re.IGNORECASE),
)


def _comparison_text(text: str) -> str:
    """Normalize punctuation/spacing without changing the text shown to users."""
    return re.sub(r"[\W_]+", "", str(text or ""), flags=re.UNICODE).casefold()


def _optional_float(segment: dict, key: str) -> float | None:
    try:
        value = segment.get(key)
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _has_known_hallucination_text(text: str) -> bool:
    compact = re.sub(r"\s+", "", str(text or ""))
    return any(pattern.search(compact) for pattern in _KNOWN_HALLUCINATION_PATTERNS)


def _is_low_confidence_non_speech(segment: dict) -> bool:
    """Use model diagnostics only when a backend actually supplied them.

    Both conditions must be poor before a segment is removed.  This is deliberately
    stricter than looking at either value alone so quiet but genuine speakers are not
    discarded merely because one score is marginal.
    """
    no_speech_prob = _optional_float(segment, "no_speech_prob")
    avg_logprob = _optional_float(segment, "avg_logprob")
    if no_speech_prob is not None and avg_logprob is not None:
        if no_speech_prob >= 0.80 and avg_logprob <= -0.80:
            return True

    compression_ratio = _optional_float(segment, "compression_ratio")
    if compression_ratio is not None and avg_logprob is not None:
        if compression_ratio >= 3.0 and avg_logprob <= -0.80:
            return True
    return False


def _segment_start(segment: dict) -> float:
    return _optional_float(segment, "start") or 0.0


def _segment_end(segment: dict) -> float:
    return _optional_float(segment, "end") or _segment_start(segment)


def _repetition_groups(segments: list[dict], eligible_indices: list[int]) -> list[list[int]]:
    """Return consecutive verbatim repetitions separated by no more than 3 seconds."""
    groups: list[list[int]] = []
    current: list[int] = []
    previous_index: int | None = None
    previous_key = ""

    for index in eligible_indices:
        key = _comparison_text(segments[index].get("text", ""))
        is_consecutive = previous_index is not None and index == previous_index + 1
        is_nearby = (
            previous_index is not None
            and _segment_start(segments[index]) <= _segment_end(segments[previous_index]) + 3.0
        )
        if current and is_consecutive and is_nearby and key == previous_key:
            current.append(index)
        else:
            if len(current) > 1:
                groups.append(current)
            current = [index]
        previous_index = index
        previous_key = key

    if len(current) > 1:
        groups.append(current)
    return groups


def filter_transcription_hallucinations(segments: list[dict]) -> tuple[list[dict], dict]:
    """Remove high-confidence hallucinations and return a small audit report.

    Isolated duplicate speech is collapsed to its first occurrence.  When at least
    three suspicious repetition groups occur close together, the entire span between
    them is treated as a hallucination burst.  That catches Whisper loops containing
    a mixture of repeated boilerplate and one-off connective sentences while avoiding
    semantic guesses about an otherwise normal meeting discussion.
    """
    prepared = [dict(segment) for segment in (segments or []) if str(segment.get("text", "")).strip()]
    direct_removals: set[int] = set()
    reasons = {"known_artifact": 0, "low_confidence": 0, "repetition": 0, "burst": 0}

    for index, segment in enumerate(prepared):
        text = str(segment.get("text", "")).strip()
        segment["text"] = text
        if _has_known_hallucination_text(text):
            direct_removals.add(index)
            reasons["known_artifact"] += 1
        elif _is_low_confidence_non_speech(segment):
            direct_removals.add(index)
            reasons["low_confidence"] += 1

    eligible = [index for index in range(len(prepared)) if index not in direct_removals]
    groups = _repetition_groups(prepared, eligible)
    suspicious_groups = [
        group
        for group in groups
        if len(_comparison_text(prepared[group[0]].get("text", ""))) >= 6 or len(group) >= 4
    ]

    # Partition nearby suspicious groups into bursts.  Three separate exact-repeat
    # groups inside a short passage are a much stronger signal than a speaker simply
    # repeating one point for emphasis.
    burst_clusters: list[list[list[int]]] = []
    for group in suspicious_groups:
        if not burst_clusters:
            burst_clusters.append([group])
            continue
        previous_group = burst_clusters[-1][-1]
        gap = _segment_start(prepared[group[0]]) - _segment_end(prepared[previous_group[-1]])
        if gap <= 90.0:
            burst_clusters[-1].append(group)
        else:
            burst_clusters.append([group])

    burst_indices: set[int] = set()
    burst_group_ids: set[int] = set()
    for cluster in burst_clusters:
        if len(cluster) < 3:
            continue
        first = cluster[0][0]
        last = cluster[-1][-1]
        if _segment_end(prepared[last]) - _segment_start(prepared[first]) > 300.0:
            continue
        burst_indices.update(range(first, last + 1))
        burst_group_ids.update(id(group) for group in cluster)

    direct_removals.update(burst_indices)
    reasons["burst"] = len(burst_indices)

    # Six or more identical one/two-word segments in a row are another strong loop
    # signature even if no other repetition group appears nearby (for example the
    # familiar "好／好／好…" tail emitted over background noise).
    severe_short_loop_indices = {
        index
        for group in groups
        if len(group) >= 6
        for index in group
    }
    new_severe_indices = severe_short_loop_indices - direct_removals
    direct_removals.update(severe_short_loop_indices)
    reasons["burst"] += len(new_severe_indices)

    # Outside a burst, retain the first instance and remove only duplicated copies.
    duplicate_removals: set[int] = set()
    for group in groups:
        if id(group) in burst_group_ids or len(group) >= 6:
            continue
        duplicate_removals.update(group[1:])
    duplicate_removals.difference_update(direct_removals)
    reasons["repetition"] = len(duplicate_removals)

    removed_indices = direct_removals | duplicate_removals
    filtered = [segment for index, segment in enumerate(prepared) if index not in removed_indices]
    report = {
        "input_count": len(prepared),
        "output_count": len(filtered),
        "removed_count": len(removed_indices),
        "reasons": reasons,
    }
    return filtered, report
