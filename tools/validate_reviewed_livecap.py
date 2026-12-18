#!/usr/bin/env python3
"""Validate source-accounted Livecap regrouping without changing YouTube sources.

Unlike the legacy one-cue-per-YouTube-second route, this opt-in route checks
the exact reviewed composition against its original millisecond source ledger.
It never guesses that a missing row is intentionally omitted.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from validate_subtitle_package import parse_vtt, validate_chapters


def load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate(work: Path, video_id: str) -> str:
    state = load(work / "translation-progress.json")
    require(state.get("youtubeId") == video_id, "review belongs to another video")
    require(state.get("workflow") == "livecap-korean-led-full-review", "wrong review workflow")
    require(state.get("status") == "review-complete", "editorial review is incomplete")
    review = state.get("finalEditorialAudit", {})
    require(review.get("complete") is True, "final editorial audit is incomplete")
    require(review.get("unresolvedMaterialQuestions") == [], "material questions remain")
    require(review.get("retimingAuthorized") is True, "regrouping needs explicit user authority")
    source_path = Path(state["pairedSourcePath"])
    require(digest(source_path) == review.get("pairedSourceSha256"), "paired source changed")
    require(digest(work / "source-cues.json") == review.get("youtubeSourceSha256"),
            "immutable YouTube source changed")
    rows = load(source_path)
    require(len(rows) == state["livecapSourceRows"], "source row count changed")
    ids = [row["seg"] for row in rows]
    require(len(set(ids)) == len(ids), "duplicate source IDs")
    for pass_number in (1, 2):
        covered = {i for item in state["reviewedRanges"] if item["pass"] == pass_number
                   for i in range(item["first"], item["lastExclusive"])}
        require(covered == set(range(len(rows))), f"context pass {pass_number} incomplete")
    ledger = state["sourceTranslationLedger"]
    require(len(ledger) == len(rows), "source ledger incomplete")
    for i, (original, translated) in enumerate(zip(rows, ledger)):
        require(translated["sourceIndex"] == i and translated["sourceId"] == original["seg"],
                "ledger source identity/order mismatch")
        require(all(translated[k] == original[k] for k in ("startMs", "endMs")),
                f"original timing changed: {original['seg']}")
        require(translated["suppressed"] == (not bool(translated["translation"])),
                "suppression flag contradicts translation")
    cues = parse_vtt(work / "candidate.vtt")
    composed = state["cues"]
    require(len(cues) == len(composed) and cues, "candidate/ledger cue count mismatch")
    available = set(ids) | {f"supplement-{i}" for i in range(len(state.get("supplementalCues", [])))}
    accounted = set()
    anchors = {row["startMs"] for row in rows}
    for source_id, pieces in state.get("editorialSplits", {}).items():
        row = rows[ids.index(source_id)]
        require(pieces and pieces[0][0] == row["startMs"], "split lost original onset")
        require([p[0] for p in pieces] == sorted(set(p[0] for p in pieces)), "unordered split")
        require(all(row["startMs"] <= p[0] < row["endMs"] for p in pieces), "split outside source")
        anchors.update(p[0] for p in pieces)
    for supplement in state.get("supplementalCues", []):
        anchors.add(supplement[0] if isinstance(supplement, list) else supplement["startMs"])
    for number, (cue, item) in enumerate(zip(cues, composed), 1):
        require(cue == dict(start=item["startMs"], end=item["endMs"], text=item["translation"]),
                f"cue {number}: VTT differs from reviewed composition")
        require(cue["start"] in anchors, f"cue {number}: onset has no source anchor")
        require(item["sourceIds"] and set(item["sourceIds"]) <= available,
                f"cue {number}: unknown provenance")
        accounted.update(item["sourceIds"])
        duration = (cue["end"] - cue["start"]) / 1000
        require(duration >= 1, f"cue {number}: under one second")
        require(len(re.sub(r"\s+", " ", cue["text"])) / duration <= 26,
                f"cue {number}: exceeds reviewed reading-speed ceiling")
        require(max(map(len, cue["text"].splitlines())) <= 60, f"cue {number}: overlong line")
        if number > 1:
            require(cues[number - 2]["end"] < cue["start"], f"cue {number}: overlap/order error")
    for item in ledger:
        if item["suppressed"]:
            require(item["sourceId"] not in accounted, "suppressed source appears in candidate")
        elif item.get("compositionDisposition") == "overlapping-generic-acknowledgment-condensed":
            require(item["sourceId"] not in accounted, "condensed source also appears")
        else:
            require(item["sourceId"] in accounted, f"silently lost source: {item['sourceId']}")
    supplements = {i for i in available if i.startswith("supplement-")}
    require(supplements <= accounted, "supplemental cue silently lost")
    audit = state["compositionAudit"]
    require(audit["pendingReadabilityFlags"] == [] and audit["unusedCardEditStarts"] == [],
            "composition still has unresolved edits or readability flags")
    require(review.get("songAuditComplete") and review.get("wordplayAuditComplete")
            and review.get("speakerAuditComplete"), "missing song/wordplay/speaker audit")
    chapters = validate_chapters(work / "chapters.json", cues)
    return (f"PASS: {len(cues)} reviewed regrouped cues; {len(rows)} original Livecap rows "
            f"accounted for; two context passes; source-anchored onsets; no overlaps; "
            f">=1s and <=26 characters/s; UTF-8/terminology; {len(chapters)} chapters. "
            "Song, wordplay and speaker checks are documented editorial audits, not audio proof.")
