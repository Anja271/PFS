#!/usr/bin/env python3
"""Verify an editorially completed, source-accounted audio-aligned full track."""

from __future__ import annotations

from pathlib import Path

from validate_reviewed_livecap import digest, load, require
from validate_subtitle_package import parse_vtt, validate_chapters


def validate(work: Path, video_id: str, candidate: Path) -> str:
    state = load(work / "translation-progress.json")
    require(state.get("youtubeId") == video_id, "audio review belongs to another video")
    audit = state.get("finalEditorialAudit", {})
    complete = (
        state.get("status") == "review-complete"
        and all(audit.get(key) is True for key in (
            "complete", "songAuditComplete", "wordplayAuditComplete", "speakerAuditComplete"
        ))
        and audit.get("unresolvedMaterialQuestions") == []
    )
    audio = state["audioAlignment"]
    require(type(audio.get("version")) is int and audio["version"] == 1, "unsupported audio alignment schema")
    require(digest(candidate) == audio.get("candidateSha256"), "audio candidate changed after review")
    release_review = audio.get("sampledRelease")
    if not complete:
        require(audit.get("unresolvedMaterialQuestions", []) == [],
                "known material editorial questions block a sampled release")
        require(isinstance(release_review, dict)
                and release_review.get("approvedCandidateSha256") == audio["candidateSha256"]
                and release_review.get("reviewSha256") == digest(work / "review.md")
                and release_review.get("acceptedByUser") is True
                and bool(release_review.get("sampledCueStartsMs"))
                and isinstance(release_review.get("acceptedUncertainOnsets"), dict),
                "audio-aligned editorial review is incomplete")
    uncertainties = release_review["acceptedUncertainOnsets"] if not complete else {}
    original = work / "source-cues.json"
    require(digest(original) == audio.get("youtubeSourceSha256"), "YouTube source changed after review")
    metadata = load(work / "metadata.json")
    duration = metadata.get("durationSeconds")
    require(metadata.get("youtubeId") == video_id and type(duration) is int and duration > 0,
            "invalid prepared video identity or duration")
    duration_ms = duration * 1000

    # YouTube rows use their immutable seconds as IDs. LiveCAP jobs can
    # instead account for the original paired millisecond rows.
    if "pairedSourceSha256" in audio:
        paired = work / "paired-source.json"
        require(digest(paired) == audio["pairedSourceSha256"], "paired source changed after review")
        rows = [(row["seg"], row["startMs"]) for row in load(paired)]
    else:
        seconds = [row["startSeconds"] for row in load(original)]
        require(all(type(s) is int and s >= 0 for s in seconds), "invalid YouTube source timestamp")
        rows = [(str(s), s * 1000) for s in seconds]
    starts = dict(rows)
    require(rows and len(starts) == len(rows) and all(
        isinstance(key, str) and key and type(start) is int for key, start in rows
    ), "invalid or duplicate source IDs")
    for pass_number in (1, 2) if complete else (1,):
        ranges = sorted((item["first"], item["lastExclusive"])
                        for item in state["reviewedRanges"] if item["pass"] == pass_number)
        next_index = 0
        for first, last in ranges:
            require(type(first) is int and type(last) is int and first == next_index
                    and first < last <= len(rows), f"invalid context pass {pass_number} range")
            next_index = last
        require(next_index == len(rows), f"context pass {pass_number} incomplete")

    evidence = audio["evidenceFiles"]
    require(isinstance(evidence, dict) and evidence, "no audio evidence files")
    for name, checksum in evidence.items():
        path = work / name
        resolved = path.resolve()
        require(not Path(name).is_absolute() and ".." not in Path(name).parts
                and resolved.is_relative_to(work.resolve()) and path.is_file()
                and resolved not in {candidate.resolve(), original.resolve(),
                                    (work / "translation-progress.json").resolve()},
                f"invalid local evidence path: {name}")
        require(digest(path) == checksum, f"audio evidence changed: {name}")

    omissions = audio["omissions"]
    exceptions = audio.get("readabilityExceptions", {})
    for key, values in (("omissions", omissions), ("readability exceptions", exceptions)):
        require(isinstance(values, dict) and all(
            isinstance(reason, str) and reason.strip() for reason in values.values()
        ), f"{key} must have nonempty review reasons")

    cues = parse_vtt(candidate)
    composed = state["cues"]
    require(cues and len(cues) == len(composed), "candidate and audio review cue counts differ")
    accounted, used_evidence, flagged, uncertain = set(), set(), set(), set()
    previous_end = -1
    for number, (cue, entry) in enumerate(zip(cues, composed, strict=True), 1):
        start, end, subtitle = cue["start"], cue["end"], cue["text"]
        require(cue == dict(start=entry["startMs"], end=entry["endMs"], text=entry["translation"]),
                f"cue {number}: candidate differs from the audio review")
        require(previous_end < start < end <= duration_ms, f"cue {number}: overlap, order or video bounds")
        previous_end = end
        ids = entry["sourceIds"]
        require(isinstance(ids, list) and all(i in starts for i in ids),
                f"cue {number}: unknown source ID")
        accounted.update(ids)
        if "audioEvidence" in entry:
            witness = entry["audioEvidence"]
            clip = witness["file"]
            speech_start = witness["speechStartMs"]
            # A small editorial lead or delay is permissible; the supplied
            # anchor is a reviewed audio timestamp, not a forced alignment.
            require(clip in evidence and type(speech_start) is int
                    and 0 <= speech_start < duration_ms and -200 <= start - speech_start <= 1000,
                    f"cue {number}: invalid audio onset evidence")
            used_evidence.add(clip)
        elif "sourceTimingAdjustment" in entry:
            adjustment = entry["sourceTimingAdjustment"]
            original_id = adjustment["sourceId"]
            why = adjustment["reason"]
            # Preserve documented layout nudges without calling them audio
            # evidence or allowing arbitrary unanchored timings.
            require(original_id in ids and -100 <= start - starts[original_id] <= 360
                    and isinstance(why, str) and why.strip(),
                    f"cue {number}: invalid source timing adjustment")
        elif not any(starts[i] == start for i in ids):
            reason = uncertainties.get(str(start))
            require(isinstance(reason, str) and reason.strip(),
                    f"cue {number}: shifted or supplemental onset has no audio evidence")
            uncertain.add(str(start))
        if end - start < 1000 or len(" ".join(subtitle.split())) * 1000 > 26 * (end - start):
            flagged.add(str(start))
        require(max(map(len, subtitle.splitlines())) <= 60, f"cue {number}: overlong line")
    require(used_evidence == set(evidence), "unused audio evidence files")
    require(accounted.isdisjoint(omissions) and accounted | set(omissions) == set(starts),
            "source rows must be represented or explicitly omitted, but not both")
    require(flagged == set(exceptions), "readability exceptions must match all and only flagged cues")
    require(uncertain == set(uncertainties), "accepted timing uncertainties must match all and only unverified onsets")
    if not complete:
        require(set(release_review["sampledCueStartsMs"]) <= {cue["start"] for cue in cues},
                "sampled release references an unknown cue")
    chapters = validate_chapters(work / "chapters.json", cues)
    return (f"PASS audio-aligned: {len(cues)} cues, {len(chapters)} chapters, "
            f"{len(rows)} source rows accounted for, {len(flagged)} documented readability exceptions. "
            + (f"Sampled editorial release; {len(uncertain)} approximate onsets accepted, not audio-verified."
               if not complete else "Audio and language judgments remain editorial."))
