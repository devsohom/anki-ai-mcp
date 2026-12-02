"""Anki intelligence, study-planning, auditing, and review tools.

All operations run on Anki's main thread through the existing Tool registry.
Heuristic tools label their outputs as estimates and never silently mutate notes.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from html import unescape
from typing import Annotated, Any, Literal
import math
import random
import re

from pydantic import Field

from ....tool_decorator import Tool
from ....handler_wrappers import HandlerError, get_col
from ._render_helpers import render_question


_MAX_ANALYSIS_CARDS = 5000
_MAX_MUTATION_NOTES = 100
_STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "by", "for", "from",
    "how", "in", "into", "is", "it", "of", "on", "or", "that", "the", "their",
    "this", "to", "what", "when", "which", "with", "why",
}


def _clean_html(value: str) -> str:
    """Convert note HTML to compact plain text for matching and diagnostics."""
    value = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", value or "")
    value = re.sub(r"(?s)<!--.*?-->", " ", value)
    value = re.sub(r"(?s)<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", unescape(value)).strip()


def _tokens(value: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]+", _clean_html(value).lower())
        if token not in _STOP_WORDS and len(token) > 1
    }


def _similarity(query: str, candidate: str) -> float:
    """Deterministic lexical similarity; deliberately not described as semantic AI."""
    q = _tokens(query)
    c = _tokens(candidate)
    if not q or not c:
        return 0.0
    q_text = _clean_html(query).lower()
    c_text = _clean_html(candidate).lower()
    if q_text and q_text in c_text:
        return 1.0
    jaccard = len(q & c) / max(1, len(q | c))
    coverage = len(q & c) / max(1, len(q))
    sequence = SequenceMatcher(None, " ".join(sorted(q)), " ".join(sorted(c))).ratio()
    return round(max(jaccard, coverage * 0.75, sequence * 0.55), 4)


def _deck_query(col: Any, deck: str) -> str:
    if not deck or col.decks.by_name(deck) is None:
        raise HandlerError(
            f"Deck '{deck}' not found",
            hint="Use list_decks to retrieve valid deck names.",
            code="not_found",
            deck_name=deck,
        )
    from anki.collection import SearchNode
    return col.build_search_string(SearchNode(deck=deck))


def _card_ids(col: Any, deck: str, limit: int = _MAX_ANALYSIS_CARDS) -> list[int]:
    query = _deck_query(col, deck) if deck else ""
    ids = list(col.find_cards(query))
    if len(ids) > limit:
        return ids[:limit]
    return ids


def _note_ids(col: Any, deck: str, limit: int = _MAX_ANALYSIS_CARDS) -> list[int]:
    query = _deck_query(col, deck) if deck else ""
    return list(col.find_notes(query))[:limit]


def _note_plain_text(note: Any) -> str:
    return " ".join(_clean_html(value) for value in note.fields if value)


def _media_references(text: str) -> set[str]:
    refs = set(re.findall(r"""(?i)(?:src|href)\s*=\s*["']([^"']+)["']""", text or ""))
    refs.update(re.findall(r"\[sound:([^\]]+)\]", text or "", flags=re.I))
    result: set[str] = set()
    for ref in refs:
        ref = unescape(ref).strip()
        if not ref or ref.startswith(("http://", "https://", "data:", "blob:")):
            continue
        result.add(ref.replace("\\", "/").rsplit("/", 1)[-1])
    return result


def _fetch_card_rows(col: Any, card_ids: list[int]) -> list[tuple]:
    """Read scheduling rows in bounded chunks to avoid SQLite bind-variable limits."""
    rows: list[tuple] = []
    for start in range(0, len(card_ids), 500):
        chunk = card_ids[start:start + 500]
        if not chunk:
            continue
        placeholders = ",".join("?" for _ in chunk)
        rows.extend(col.db.all(
            f"SELECT c.id, c.nid, c.queue, c.type, c.due, c.ivl, c.reps, c.lapses, n.tags "
            f"FROM cards c JOIN notes n ON n.id=c.nid WHERE c.id IN ({placeholders})",
            *chunk,
        ))
    return rows


def _recent_review_eases(col: Any, card_ids: list[int], since_ms: int) -> list[int]:
    eases: list[int] = []
    for start in range(0, len(card_ids), 500):
        chunk = card_ids[start:start + 500]
        if not chunk:
            continue
        placeholders = ",".join("?" for _ in chunk)
        eases.extend(row[0] for row in col.db.all(
            f"SELECT ease FROM revlog WHERE cid IN ({placeholders}) AND id >= ?",
            *chunk, since_ms,
        ))
    return eases


@Tool(
    "card_history",
    "Retrieve the chronological review history for one card, including rating, interval, "
    "previous interval, review time and review type. Useful for understanding repeated lapses.",
    title="Card Review History",
)
def card_history(
    card_id: Annotated[int, Field(description="Anki card ID")],
    limit: Annotated[int, Field(description="Maximum review events to return (1-200)")] = 50,
) -> dict[str, Any]:
    if card_id <= 0 or not 1 <= limit <= 200:
        raise HandlerError("card_id must be positive and limit must be between 1 and 200", code="validation_error")
    col = get_col()
    try:
        card = col.get_card(card_id)
    except Exception:
        raise HandlerError(f"Card {card_id} was not found", code="not_found")
    rows = col.db.all(
        "SELECT id, ease, ivl, lastIvl, factor, time, type FROM revlog "
        "WHERE cid=? ORDER BY id DESC LIMIT ?",
        card_id, limit,
    )
    ease_names = {1: "again", 2: "hard", 3: "good", 4: "easy"}
    type_names = {0: "learning", 1: "review", 2: "relearning", 3: "filtered", 4: "manual"}
    history = []
    for rid, ease, ivl, last_ivl, factor, duration_ms, review_type in rows:
        history.append({
            "reviewed_at": datetime.fromtimestamp(rid / 1000, timezone.utc).isoformat(),
            "rating": ease_names.get(ease, f"unknown({ease})"),
            "ease": ease,
            "interval_days": ivl,
            "previous_interval_days": last_ivl,
            "ease_factor": factor / 1000 if factor else None,
            "answer_time_ms": duration_ms,
            "review_type": type_names.get(review_type, f"unknown({review_type})"),
        })
    return {
        "card_id": card_id,
        "note_id": card.nid,
        "current_interval_days": card.ivl,
        "current_lapses": card.lapses,
        "review_count_returned": len(history),
        "history_newest_first": history,
    }


@Tool(
    "card_similarity_search",
    "Find notes with wording similar to a supplied question or phrase. Uses a transparent "
    "local lexical-overlap heuristic, not an embedding model. Useful for duplicate discovery.",
    title="Card Similarity Search",
)
def card_similarity_search(
    query: Annotated[str, Field(description="Question or phrase to search for")],
    deck: Annotated[str, Field(description="Optional deck name; empty searches the collection")] = "",
    limit: Annotated[int, Field(description="Maximum notes to inspect (1-5000)")] = 2000,
    min_score: Annotated[float, Field(description="Minimum similarity score from 0 to 1")] = 0.25,
    results: Annotated[int, Field(description="Maximum matches to return (1-50)")] = 10,
) -> dict[str, Any]:
    if not query.strip() or not 1 <= limit <= _MAX_ANALYSIS_CARDS or not 1 <= results <= 50 or not 0 <= min_score <= 1:
        raise HandlerError("Invalid query, limit, results or min_score", code="validation_error")
    col = get_col()
    ids = _note_ids(col, deck, limit)
    matches = []
    for nid in ids:
        try:
            note = col.get_note(nid)
        except Exception:
            continue
        text = _note_plain_text(note)
        score = _similarity(query, text)
        if score >= min_score:
            matches.append({"note_id": nid, "model": note.note_type()["name"], "first_field": _clean_html(note.fields[0])[:240] if note.fields else "", "score": score})
    matches.sort(key=lambda item: (-item["score"], item["note_id"]))
    return {
        "query": query,
        "deck": deck or "all decks",
        "method": "lexical overlap + containment + token-sequence heuristic",
        "notes_inspected": len(ids),
        "matches": matches[:results],
        "has_more_matches": len(matches) > results,
        "warning": "Scores are similarity hints, not proof that two notes test the same knowledge.",
    }


@Tool(
    "specification_coverage",
    "Compare user-supplied specification points against note text and return the strongest "
    "candidate cards for each point. This is a lexical coverage audit, not a guarantee of syllabus coverage.",
    title="Specification Coverage Audit",
)
def specification_coverage(
    deck: Annotated[str, Field(description="Deck to audit")],
    specification_points: Annotated[list[str], Field(description="Specification statements to check; provide the exact wording")],
    min_score: Annotated[float, Field(description="Minimum candidate score from 0 to 1")] = 0.2,
    candidates_per_point: Annotated[int, Field(description="Candidates to return per point (1-5)")] = 3,
    max_notes: Annotated[int, Field(description="Maximum notes to inspect (1-5000)")] = 3000,
) -> dict[str, Any]:
    if not specification_points or len(specification_points) > 250:
        raise HandlerError("Provide between 1 and 250 specification points", code="validation_error")
    if not 0 <= min_score <= 1 or not 1 <= candidates_per_point <= 5 or not 1 <= max_notes <= _MAX_ANALYSIS_CARDS:
        raise HandlerError("Invalid score, candidate count or max_notes", code="validation_error")
    col = get_col()
    note_ids = _note_ids(col, deck, max_notes)
    corpus = []
    for nid in note_ids:
        try:
            note = col.get_note(nid)
        except Exception:
            continue
        corpus.append((nid, note.note_type()["name"], _clean_html(note.fields[0]) if note.fields else "", _note_plain_text(note)))
    coverage = []
    for point in specification_points:
        ranked = []
        for nid, model, first_field, content in corpus:
            score = _similarity(point, content)
            if score >= min_score:
                ranked.append({"note_id": nid, "model": model, "first_field": first_field[:220], "score": score})
        ranked.sort(key=lambda item: (-item["score"], item["note_id"]))
        coverage.append({
            "specification_point": point,
            "status": "candidate_found" if ranked else "no_lexical_match",
            "best_candidates": ranked[:candidates_per_point],
        })
    matched = sum(1 for item in coverage if item["status"] == "candidate_found")
    return {
        "deck": deck,
        "notes_inspected": len(corpus),
        "points_checked": len(coverage),
        "points_with_candidates": matched,
        "candidate_coverage_percent": round(100 * matched / len(coverage), 1),
        "coverage": coverage,
        "warning": "A lexical match does not prove a card fully teaches or tests the specification point. Manually review candidates and gaps.",
    }


@Tool(
    "card_quality_check",
    "Audit a deck for likely card-quality problems: blank fields, unusually long fields, "
    "duplicate prompts and missing media references. Read-only; returns examples for manual review.",
    title="Card Quality Checker",
)
def card_quality_check(
    deck: Annotated[str, Field(description="Deck to audit")],
    max_notes: Annotated[int, Field(description="Maximum notes to inspect (1-5000)")] = 3000,
    long_front_chars: Annotated[int, Field(description="Flag first fields longer than this")] = 700,
    long_field_chars: Annotated[int, Field(description="Flag any field longer than this")] = 1600,
) -> dict[str, Any]:
    if not 1 <= max_notes <= _MAX_ANALYSIS_CARDS or long_front_chars < 1 or long_field_chars < 1:
        raise HandlerError("Invalid limits", code="validation_error")
    col = get_col()
    ids = _note_ids(col, deck, max_notes)
    first_fields: dict[str, list[int]] = defaultdict(list)
    issues: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    for nid in ids:
        try:
            note = col.get_note(nid)
        except Exception:
            continue
        fields = list(note.fields)
        texts = [_clean_html(value) for value in fields]
        first = texts[0] if texts else ""
        normalized = re.sub(r"[^a-z0-9]+", " ", first.lower()).strip()
        if normalized:
            first_fields[normalized].append(nid)
        if not any(value.strip() for value in texts):
            counts["all_fields_blank"] += 1
            issues.append({"note_id": nid, "issue": "all_fields_blank"})
        elif not first:
            counts["first_field_blank"] += 1
            issues.append({"note_id": nid, "issue": "first_field_blank"})
        if first and len(first) > long_front_chars:
            counts["long_first_field"] += 1
            issues.append({"note_id": nid, "issue": "long_first_field", "characters": len(first)})
        for index, value in enumerate(texts):
            if len(value) > long_field_chars:
                counts["long_field"] += 1
                issues.append({"note_id": nid, "issue": "long_field", "field_index": index, "characters": len(value)})
            if not value and index > 0 and len(fields) > 1:
                counts["blank_non_front_field"] += 1
                issues.append({"note_id": nid, "issue": "blank_non_front_field", "field_index": index})
    duplicate_groups = [
        {"note_ids": note_ids, "first_field": key[:220], "count": len(note_ids)}
        for key, note_ids in first_fields.items() if len(note_ids) > 1
    ]
    duplicate_groups.sort(key=lambda item: (-item["count"], item["first_field"]))
    return {
        "deck": deck,
        "notes_inspected": len(ids),
        "issue_counts": dict(counts),
        "duplicate_prompt_groups": duplicate_groups[:100],
        "issues_sample": issues[:200],
        "issues_truncated": len(issues) > 200,
        "note": "These are heuristic warnings. Image-only, cloze and multi-field cards may intentionally look unusual.",
    }


@Tool(
    "deck_health_check",
    "Run a broad read-only deck audit covering note/card counts, queue states, duplicate first fields, "
    "empty notes, missing media references and notes without tags.",
    title="Deck Health Check",
)
def deck_health_check(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    max_notes: Annotated[int, Field(description="Maximum notes to inspect (1-5000)")] = 3000,
) -> dict[str, Any]:
    if not 1 <= max_notes <= _MAX_ANALYSIS_CARDS:
        raise HandlerError("max_notes must be between 1 and 5000", code="validation_error")
    col = get_col()
    card_ids = _card_ids(col, deck, _MAX_ANALYSIS_CARDS)
    note_ids = _note_ids(col, deck, max_notes)
    rows = _fetch_card_rows(col, card_ids[:_MAX_ANALYSIS_CARDS])
    queue_names = {-3: "manually_buried", -2: "sibling_buried", -1: "suspended", 0: "new", 1: "learning", 2: "review", 3: "day_learning", 4: "preview"}
    queue_counts = Counter(queue_names.get(row[2], f"unknown_{row[2]}") for row in rows)
    first_fields: dict[str, list[int]] = defaultdict(list)
    referenced: set[str] = set()
    empty_notes = 0
    untagged = 0
    inspected = 0
    for nid in note_ids:
        try:
            note = col.get_note(nid)
        except Exception:
            continue
        inspected += 1
        content = _note_plain_text(note)
        if not content:
            empty_notes += 1
        if not note.tags:
            untagged += 1
        first = _clean_html(note.fields[0]) if note.fields else ""
        key = re.sub(r"[^a-z0-9]+", " ", first.lower()).strip()
        if key:
            first_fields[key].append(nid)
        for value in note.fields:
            referenced.update(_media_references(value))
    media_dir = col.media.dir()
    missing_media = sorted(name for name in referenced if not __import__("os").path.isfile(__import__("os").path.join(media_dir, name)))
    duplicates = [
        {"first_field": key[:180], "note_ids": values, "count": len(values)}
        for key, values in first_fields.items() if len(values) > 1
    ]
    duplicates.sort(key=lambda item: (-item["count"], item["first_field"]))
    return {
        "deck": deck,
        "card_count": len(card_ids),
        "note_count": len(note_ids),
        "notes_inspected": inspected,
        "queue_counts": dict(queue_counts),
        "empty_notes": empty_notes,
        "untagged_notes": untagged,
        "duplicate_first_field_groups": duplicates[:50],
        "missing_media_count": len(missing_media),
        "missing_media_sample": missing_media[:100],
        "note": "Counts are based on the local collection and include child decks. The inspection limit applies to note-level checks.",
    }


@Tool(
    "revision_analytics",
    "Generate a revision-intelligence report for a deck: queue breakdown, due workload, recent "
    "review accuracy, lapse rate and weakest tags. Weakness rankings are based on review-log evidence.",
    title="Revision Intelligence",
)
def revision_analytics(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    review_window_days: Annotated[int, Field(description="Recent review window (7-180 days)")] = 30,
    max_cards: Annotated[int, Field(description="Maximum cards to analyse (1-5000)")] = 4000,
) -> dict[str, Any]:
    if not 7 <= review_window_days <= 180 or not 1 <= max_cards <= _MAX_ANALYSIS_CARDS:
        raise HandlerError("Invalid review window or max_cards", code="validation_error")
    col = get_col()
    card_ids = _card_ids(col, deck, max_cards)
    rows = _fetch_card_rows(col, card_ids)
    today = col.sched.today
    day_cutoff = col.sched.day_cutoff
    queue_names = {-3: "manually_buried", -2: "sibling_buried", -1: "suspended", 0: "new", 1: "learning", 2: "review", 3: "day_learning", 4: "preview"}
    queues: Counter[str] = Counter()
    due_today = overdue = lapses = reps = 0
    topic: dict[str, dict[str, int]] = defaultdict(lambda: {"cards": 0, "lapses": 0, "reps": 0, "due": 0})
    for cid, nid, queue, ctype, due, ivl, card_reps, card_lapses, raw_tags in rows:
        queues[queue_names.get(queue, f"unknown_{queue}")] += 1
        reps += card_reps
        lapses += card_lapses
        is_due = (queue in (2, 3) and due <= today) or (queue == 1 and due <= day_cutoff)
        is_overdue = queue == 2 and due < today
        due_today += int(is_due)
        overdue += int(is_overdue)
        tags = (raw_tags or "").split() or ["untagged"]
        for tag in tags:
            topic[tag]["cards"] += 1
            topic[tag]["lapses"] += card_lapses
            topic[tag]["reps"] += card_reps
            topic[tag]["due"] += int(is_due)
    since_ms = int((datetime.now(timezone.utc) - timedelta(days=review_window_days)).timestamp() * 1000)
    eases = _recent_review_eases(col, card_ids, since_ms)
    answered = len(eases)
    successful = sum(1 for ease in eases if ease >= 3)
    weak_tags = []
    for tag, values in topic.items():
        if values["cards"] >= 3:
            weak_tags.append({
                "tag": tag,
                **values,
                "lapses_per_card": round(values["lapses"] / values["cards"], 2),
                "success_rate_recent_reviews": None,
            })
    weak_tags.sort(key=lambda item: (-item["lapses_per_card"], -item["due"], item["tag"]))
    return {
        "deck": deck,
        "cards_analysed": len(rows),
        "queue_counts": dict(queues),
        "due_today": due_today,
        "overdue_review_cards": overdue,
        "total_review_reps_recorded": reps,
        "total_lapses_recorded": lapses,
        "recent_review_window_days": review_window_days,
        "recent_reviews": answered,
        "recent_success_rate": round(successful / answered, 4) if answered else None,
        "weakest_tags_by_lapses": weak_tags[:30],
        "limitations": [
            "Tag rankings count card-level lapse totals and can count a note in multiple tags.",
            "Recent success rate counts Again as unsuccessful and Hard/Good/Easy as successful.",
            "This is a revision-priority report, not a prediction of exam grades.",
        ],
    }


@Tool(
    "review_forecast",
    "Forecast due review and learning cards by day for the next 1-90 days, separating new cards "
    "from scheduled reviews. Uses the local Anki scheduler and current due dates.",
    title="Review Forecast",
)
def review_forecast(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    days: Annotated[int, Field(description="Forecast horizon (1-90 days)")] = 30,
) -> dict[str, Any]:
    if not 1 <= days <= 90:
        raise HandlerError("days must be between 1 and 90", code="validation_error")
    col = get_col()
    ids = _card_ids(col, deck, _MAX_ANALYSIS_CARDS)
    rows = _fetch_card_rows(col, ids)
    today_num = col.sched.today
    cutoff = col.sched.day_cutoff
    counts = [0] * days
    new_cards = 0
    ignored = 0
    for _cid, _nid, queue, _ctype, due, _ivl, _reps, _lapses, _tags in rows:
        offset = None
        if queue in (2, 3):
            offset = max(0, int(due - today_num))
        elif queue == 1:
            offset = 0 if due <= cutoff else 1
        elif queue == 0:
            new_cards += 1
        else:
            ignored += 1
        if offset is not None and offset < days:
            counts[offset] += 1
    forecast = [
        {"date": (date.today() + timedelta(days=i)).isoformat(), "scheduled_reviews": count}
        for i, count in enumerate(counts)
    ]
    return {
        "deck": deck,
        "horizon_days": days,
        "scheduled_reviews": sum(counts),
        "new_cards_not_in_review_total": new_cards,
        "suspended_or_buried_or_preview_cards_excluded": ignored,
        "daily_forecast": forecast,
        "note": "Forecast excludes future learning steps not yet scheduled and does not assume new-card introductions.",
    }


@Tool(
    "revision_planner",
    "Create a practical Anki workload plan through an exam date, estimating daily review targets "
    "and new-card pacing from the current local collection.",
    title="Revision Planner",
)
def revision_planner(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    exam_date: Annotated[str, Field(description="Exam date in YYYY-MM-DD format")],
    daily_minutes: Annotated[int, Field(description="Available study minutes per day")] = 90,
    seconds_per_review: Annotated[int, Field(description="Estimated seconds per review card")] = 12,
    seconds_per_new_card: Annotated[int, Field(description="Estimated seconds per new card")] = 35,
) -> dict[str, Any]:
    try:
        target = date.fromisoformat(exam_date)
    except ValueError:
        raise HandlerError("exam_date must use YYYY-MM-DD format", code="validation_error")
    days_left = (target - date.today()).days
    if days_left <= 0 or daily_minutes < 1 or seconds_per_review < 1 or seconds_per_new_card < 1:
        raise HandlerError("Exam date must be in the future and all study-time values must be positive", code="validation_error")
    col = get_col()
    ids = _card_ids(col, deck, _MAX_ANALYSIS_CARDS)
    rows = _fetch_card_rows(col, ids)
    today = col.sched.today
    cutoff = col.sched.day_cutoff
    due_through_exam = sum(1 for r in rows if (r[2] in (2, 3) and r[4] <= today + days_left) or r[2] == 1)
    new_count = sum(1 for r in rows if r[2] == 0)
    daily_review_target = math.ceil(due_through_exam / days_left)
    daily_new_target = math.ceil(new_count / days_left)
    estimated_daily_seconds = daily_review_target * seconds_per_review + daily_new_target * seconds_per_new_card
    capacity_reviews = daily_minutes * 60 // seconds_per_review
    return {
        "deck": deck,
        "exam_date": target.isoformat(),
        "days_remaining": days_left,
        "scheduled_review_or_learning_cards_through_exam": due_through_exam,
        "new_cards_remaining": new_count,
        "suggested_reviews_per_day_minimum": daily_review_target,
        "suggested_new_cards_per_day": daily_new_target,
        "estimated_daily_minutes_for_these_targets": round(estimated_daily_seconds / 60, 1),
        "estimated_review_capacity_per_day": capacity_reviews,
        "available_daily_minutes": daily_minutes,
        "feasible_under_time_assumptions": estimated_daily_seconds <= daily_minutes * 60,
        "assumptions": {
            "seconds_per_review": seconds_per_review,
            "seconds_per_new_card": seconds_per_new_card,
            "new review cards created by these new cards are not fully modelled",
        },
        "warning": "Planning estimate only. Actual reviews depend on Anki scheduling, forgetting and daily performance.",
    }


@Tool(
    "exam_readiness_predictor",
    "Produce a transparent study-readiness indicator from recent review success, outstanding "
    "due cards and lapse history. It is not a grade prediction or guarantee of exam performance.",
    title="Exam Readiness Indicator",
)
def exam_readiness_predictor(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    review_window_days: Annotated[int, Field(description="Review window (7-180 days)")] = 30,
    max_cards: Annotated[int, Field(description="Maximum cards to analyse (1-5000)")] = 4000,
) -> dict[str, Any]:
    if not 7 <= review_window_days <= 180 or not 1 <= max_cards <= _MAX_ANALYSIS_CARDS:
        raise HandlerError("Invalid review window or max_cards", code="validation_error")
    col = get_col()
    ids = _card_ids(col, deck, max_cards)
    rows = _fetch_card_rows(col, ids)
    now = datetime.now(timezone.utc)
    since_ms = int((now - timedelta(days=review_window_days)).timestamp() * 1000)
    eases = _recent_review_eases(col, ids, since_ms)
    success = sum(1 for ease in eases if ease >= 3)
    success_rate = success / len(eases) if eases else None
    due = sum(1 for r in rows if (r[2] in (2, 3) and r[4] <= col.sched.today) or (r[2] == 1 and r[4] <= col.sched.day_cutoff))
    lapses = sum(r[7] for r in rows)
    reps = sum(r[6] for r in rows)
    lapse_rate = lapses / max(1, reps)
    due_rate = due / max(1, len(rows))
    if success_rate is None:
        score = None
        band = "insufficient_review_data"
    else:
        score = round(100 * (0.55 * success_rate + 0.25 * (1 - due_rate) + 0.20 * (1 - min(1, lapse_rate))), 1)
        band = "strong" if score >= 80 else "developing" if score >= 60 else "needs_attention"
    return {
        "deck": deck,
        "indicator_score": score,
        "band": band,
        "recent_review_success_rate": round(success_rate, 4) if success_rate is not None else None,
        "due_card_rate": round(due_rate, 4),
        "lapses_per_review": round(lapse_rate, 4),
        "reviews_in_window": len(eases),
        "cards_analysed": len(rows),
        "components": {"review_success_weight": 0.55, "not_due_weight": 0.25, "lapse_component_weight": 0.20},
        "warning": "This locally-defined indicator is a prioritisation aid, not a validated exam-grade model. It cannot assess written application, practical skills or specification gaps.",
    }


@Tool(
    "exam_mode_generate",
    "Generate a question-only practice paper from a deck or Anki search query. Questions are "
    "rendered with Anki templates and cloze answers hidden; answers are deliberately omitted.",
    title="Generate Exam Mode",
)
def exam_mode_generate(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    limit: Annotated[int, Field(description="Number of questions (1-100)")] = 20,
    selection: Annotated[Literal["due", "new", "all", "lapsed"], Field(description="Select due, new, all, or previously-lapsed cards")] = "due",
    seed: Annotated[int, Field(description="Random seed for reproducible question selection")] = 0,
) -> dict[str, Any]:
    if not 1 <= limit <= 100:
        raise HandlerError("limit must be between 1 and 100", code="validation_error")
    col = get_col()
    base = _deck_query(col, deck)
    extra = {"due": "is:due", "new": "is:new", "all": "", "lapsed": "prop:lapses>0"}[selection]
    query = f"{base} {extra}".strip()
    ids = list(col.find_cards(query))
    rng = random.Random(seed if seed else None)
    rng.shuffle(ids)
    selected = ids[:limit]
    questions = []
    seen_notes: set[int] = set()
    for cid in selected:
        try:
            card = col.get_card(cid)
            if card.nid in seen_notes:
                continue
            seen_notes.add(card.nid)
            questions.append({"question_number": len(questions) + 1, "card_id": cid, "note_id": card.nid, "question_html": render_question(card)})
        except Exception:
            continue
    return {
        "deck": deck,
        "selection": selection,
        "questions_returned": len(questions),
        "matching_cards": len(ids),
        "questions": questions,
        "answer_policy": "Answers intentionally omitted. Retrieve individual answers with notes_info after attempting the paper.",
    }


@Tool(
    "auto_tag_cards",
    "Preview or apply user-defined keyword-to-tag rules across a deck. It only uses the supplied "
    "rules; dry_run defaults to True and no tags are added until explicitly disabled.",
    title="Auto-Tag Cards",
    write=True,
    destructive_hint=False,
)
def auto_tag_cards(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    rules: Annotated[dict[str, list[str]], Field(description="Mapping of tag names to keywords; e.g. {'organic': ['alkene', 'nucleophile']}")],
    dry_run: Annotated[bool, Field(description="Preview proposed tags without modifying notes")] = True,
    max_notes: Annotated[int, Field(description="Maximum notes to inspect (1-5000)")] = 3000,
) -> dict[str, Any]:
    if not rules or not 1 <= max_notes <= _MAX_ANALYSIS_CARDS:
        raise HandlerError("Provide keyword rules and max_notes between 1 and 5000", code="validation_error")
    for tag, keywords in rules.items():
        if not tag.strip() or re.search(r"\s", tag) or not keywords:
            raise HandlerError(f"Invalid tag rule: {tag!r}. Tags must be non-empty and contain no spaces; keywords cannot be empty.", code="validation_error")
    col = get_col()
    note_ids = _note_ids(col, deck, max_notes)
    proposals: dict[str, list[int]] = defaultdict(list)
    for nid in note_ids:
        try:
            note = col.get_note(nid)
        except Exception:
            continue
        text = _note_plain_text(note).lower()
        existing = {tag.lower() for tag in note.tags}
        for tag, keywords in rules.items():
            if tag.lower() not in existing and any(keyword.strip().lower() in text for keyword in keywords if keyword.strip()):
                proposals[tag].append(nid)
    if not dry_run:
        for tag, ids in proposals.items():
            col.tags.bulk_add(ids, tag)
    return {
        "deck": deck,
        "dry_run": dry_run,
        "notes_inspected": len(note_ids),
        "proposed_tags": {tag: {"count": len(ids), "note_ids_sample": ids[:50]} for tag, ids in proposals.items()},
        "notes_would_be_tagged": len({nid for ids in proposals.values() for nid in ids}),
        "notes_tagged": len({nid for ids in proposals.values() for nid in ids}) if not dry_run else 0,
    }


@Tool(
    "bulk_card_reformat",
    "Apply an exact text replacement to one field across selected notes. Dry-run by default; "
    "only notes containing the old text exactly once are eligible. Skips ambiguous or unmatched notes.",
    title="Bulk Card Reformat",
    write=True,
)
def bulk_card_reformat(
    note_ids: Annotated[list[int], Field(description="Note IDs to inspect or edit (maximum 100)")],
    field_name: Annotated[str, Field(description="Exact field name to modify")],
    old_text: Annotated[str, Field(description="Text that must occur exactly once in each eligible field")],
    new_text: Annotated[str, Field(description="Replacement text")],
    dry_run: Annotated[bool, Field(description="Preview changes without writing; default True")] = True,
) -> dict[str, Any]:
    if not note_ids or len(note_ids) > _MAX_MUTATION_NOTES or not field_name or not old_text:
        raise HandlerError("Provide 1-100 note IDs, a field name and non-empty old_text", code="validation_error")
    col = get_col()
    eligible = []
    skipped = []
    for nid in note_ids:
        try:
            note = col.get_note(nid)
        except Exception:
            skipped.append({"note_id": nid, "reason": "not_found"})
            continue
        if field_name not in note.keys():
            skipped.append({"note_id": nid, "reason": "field_not_found"})
            continue
        current = note[field_name]
        count = current.count(old_text)
        if count != 1:
            skipped.append({"note_id": nid, "reason": "match_count_not_one", "matches": count})
            continue
        eligible.append((nid, note, current.replace(old_text, new_text, 1)))
    if not dry_run:
        for nid, note, updated in eligible:
            note[field_name] = updated
            col.update_note(note)
    return {
        "dry_run": dry_run,
        "eligible_count": len(eligible),
        "updated_count": 0 if dry_run else len(eligible),
        "eligible_note_ids": [item[0] for item in eligible],
        "skipped": skipped,
        "field_name": field_name,
        "message": "Preview only; set dry_run=False to apply the exact replacements." if dry_run else "Eligible fields updated.",
    }


@Tool(
    "smart_filtered_deck",
    "Create a filtered deck focused on due, new, lapsed or leech cards within a source deck. "
    "The generated search query is shown in the result before further changes.",
    title="Smart Filtered Deck",
    write=True,
)
def smart_filtered_deck(
    name: Annotated[str, Field(description="Name for the filtered deck")],
    source_deck: Annotated[str, Field(description="Source deck to draw cards from")],
    focus: Annotated[Literal["due", "new", "lapsed", "leech"], Field(description="Choose cards due, new, lapsed or tagged leech")] = "due",
    limit: Annotated[int, Field(description="Maximum cards to pull (1-5000)")] = 100,
    reschedule: Annotated[bool, Field(description="Whether reviewing in the filtered deck changes scheduling")] = True,
) -> dict[str, Any]:
    if not name.strip() or not 1 <= limit <= _MAX_ANALYSIS_CARDS:
        raise HandlerError("A deck name and limit between 1 and 5000 are required", code="validation_error")
    col = get_col()
    base = _deck_query(col, source_deck)
    filter_query = {"due": "is:due", "new": "is:new", "lapsed": "prop:lapses>0", "leech": "tag:leech"}[focus]
    search = f"{base} {filter_query}".strip()
    from .filtered_deck.models import SearchTermParam
    from .filtered_deck.actions.create_or_update import create_or_update_impl
    result = create_or_update_impl(
        deck_id=0,
        name=name,
        search_terms=[SearchTermParam(search=search, limit=limit, order="due" if focus == "due" else "lapses" if focus == "lapsed" else "random")],
        reschedule=reschedule,
        allow_empty=False,
    )
    result["focus"] = focus
    result["source_deck"] = source_deck
    return result


@Tool(
    "weak_card_detection",
    "Rank individual cards that have repeatedly lapsed or have weak recent review outcomes. "
    "Returns note prompts and scheduling evidence so the user can prioritise targeted revision.",
    title="Weak Card Detection",
)
def weak_card_detection(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    minimum_lapses: Annotated[int, Field(description="Minimum lifetime lapses to include (1-20)")] = 2,
    limit: Annotated[int, Field(description="Maximum weak cards to return (1-100)")] = 30,
) -> dict[str, Any]:
    if not 1 <= minimum_lapses <= 20 or not 1 <= limit <= 100:
        raise HandlerError("minimum_lapses must be 1-20 and limit must be 1-100", code="validation_error")
    col = get_col()
    ids = _card_ids(col, deck, _MAX_ANALYSIS_CARDS)
    rows = _fetch_card_rows(col, ids)
    weak = [row for row in rows if row[7] >= minimum_lapses]
    weak.sort(key=lambda row: (-row[7], -row[6], row[0]))
    result = []
    for row in weak[:limit]:
        cid, nid, queue, _ctype, _due, interval, reps, lapses, tags = row
        try:
            note = col.get_note(nid)
            prompt = _clean_html(note.fields[0]) if note.fields else ""
        except Exception:
            prompt = ""
        result.append({
            "card_id": cid,
            "note_id": nid,
            "prompt": prompt[:240],
            "lapses": lapses,
            "reviews": reps,
            "lapse_rate": round(lapses / max(1, reps), 3),
            "interval_days": interval,
            "queue": {-1: "suspended", -2: "sibling_buried", -3: "buried", 0: "new", 1: "learning", 2: "review", 3: "day_learning"}.get(queue, str(queue)),
            "tags": (tags or "").split(),
        })
    return {
        "deck": deck,
        "cards_analysed": len(rows),
        "weak_cards_found": len(weak),
        "minimum_lapses": minimum_lapses,
        "weak_cards": result,
        "note": "Lifetime lapse counts are a prioritisation signal, not proof that the underlying topic is poorly understood.",
    }


@Tool(
    "duplicate_note_detection",
    "Find exact duplicate first-field prompts within a deck. HTML is stripped and whitespace/case "
    "are normalised before grouping. Read-only; no notes are merged or deleted.",
    title="Duplicate Note Detection",
)
def duplicate_note_detection(
    deck: Annotated[str, Field(description="Deck name, including subdecks")],
    max_notes: Annotated[int, Field(description="Maximum notes to inspect (1-10000)")] = 5000,
) -> dict[str, Any]:
    if not 1 <= max_notes <= 10000:
        raise HandlerError("max_notes must be between 1 and 10000", code="validation_error")
    col = get_col()
    ids = _note_ids(col, deck, max_notes)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for nid in ids:
        try:
            note = col.get_note(nid)
        except Exception:
            continue
        first = _clean_html(note.fields[0]) if note.fields else ""
        key = re.sub(r"\\s+", " ", first.lower()).strip()
        if key:
            groups[key].append({
                "note_id": nid,
                "model": note.note_type()["name"],
                "first_field": first[:220],
            })
    duplicates = [items for items in groups.values() if len(items) > 1]
    duplicates.sort(key=lambda items: (-len(items), items[0]["first_field"].lower()))
    return {
        "deck": deck,
        "notes_inspected": len(ids),
        "duplicate_groups": len(duplicates),
        "duplicate_notes": sum(len(items) for items in duplicates),
        "groups": duplicates[:200],
        "has_more_groups": len(duplicates) > 200,
        "warning": "Matching first fields are only candidate duplicates. Compare answers, media, tags and review histories before deciding whether to merge or delete.",
    }


@Tool(
    "exam_mode_answer_key",
    "Reveal rendered answers for card IDs from a completed exam-mode session. Use only after "
    "the user has attempted the questions; this tool is deliberately separate from question generation.",
    title="Exam Mode Answer Key",
)
def exam_mode_answer_key(
    card_ids: Annotated[list[int], Field(description="Card IDs returned by exam_mode_generate (1-100)")],
) -> dict[str, Any]:
    if not card_ids or len(card_ids) > 100:
        raise HandlerError("Provide between 1 and 100 card IDs", code="validation_error")
    col = get_col()
    from ._render_helpers import render_answer
    answers = []
    missing = []
    for cid in dict.fromkeys(card_ids):
        try:
            card = col.get_card(cid)
            answers.append({"card_id": cid, "note_id": card.nid, "answer_html": render_answer(card)})
        except Exception:
            missing.append(cid)
    return {
        "answers": answers,
        "returned": len(answers),
        "not_found": missing,
        "note": "Answers are rendered from the current note type template and may include mark schemes or media.",
    }
