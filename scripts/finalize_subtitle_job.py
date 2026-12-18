#!/usr/bin/env python3
"""Run every local gate and seal a subtitle job for later publication approval."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
WORK_ROOT = ROOT / ".subtitle-work"
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_metadata(path: Path, video_id: str) -> None:
    metadata = load_json(path)
    if not isinstance(metadata, dict) or set(metadata) != {
        "youtubeId",
        "date",
        "originalTitle",
        "displayTitle",
    }:
        raise RuntimeError("publish-metadata.json must use exactly the four required fields")
    if metadata["youtubeId"] != video_id:
        raise RuntimeError("publish metadata video ID does not match the job")
    if metadata["date"] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", metadata["date"]):
        raise RuntimeError("publish metadata date must be empty or YYYY-MM-DD")
    for key in ("originalTitle", "displayTitle"):
        if not isinstance(metadata[key], str) or not metadata[key].strip():
            raise RuntimeError(f"publish metadata {key} must be non-empty text")


def validate_single_translation_progress(work: Path, state: dict[str, Any], video_id: str) -> None:
    """Enforce one resumable state file for jobs prepared under the new workflow."""

    declared = state.get("translationProgressFile")
    if declared is None:
        return
    if declared != "translation-progress.json":
        raise RuntimeError("job state must declare translation-progress.json")
    progress_path = work / declared
    progress = load_json(progress_path)
    if not isinstance(progress, dict) or progress.get("youtubeId") != video_id:
        raise RuntimeError("missing or mismatched translation-progress.json")
    for key in ("cues", "chunks", "uncertainties", "speakerNotes"):
        if not isinstance(progress.get(key), list):
            raise RuntimeError(f"translation-progress.json field {key} must be a list")
    forbidden = sorted(
        path.name
        for path in work.glob("*.json")
        if re.fullmatch(r"progress-\d+\.json|scene-\d+(?:-translation)?\.json", path.name)
    )
    if forbidden:
        raise RuntimeError(
            "numbered or per-scene progress files are forbidden; merge them into "
            f"translation-progress.json ({', '.join(forbidden)})"
        )


def select_timing(work: Path, mode: str, progress: dict[str, Any]) -> tuple[str, Path]:
    aligned = work / "audio-aligned.vtt"
    if "audioAlignment" in progress or aligned.exists() or aligned.is_symlink():
        if mode != "full":
            raise RuntimeError("audio-aligned timing currently supports full jobs only")
        if not isinstance(progress.get("audioAlignment"), dict):
            raise RuntimeError("audio-aligned.vtt requires a timing and source review in translation-progress.json")
        return "audio-aligned", aligned if aligned.exists() or aligned.is_symlink() else work / "candidate.vtt"
    if progress.get("workflow") == "livecap-korean-led-full-review":
        if mode != "full":
            raise RuntimeError("reviewed Livecap regrouping currently supports full jobs only")
        return "livecap-reviewed", work / "candidate.vtt"
    return "youtube", work / "candidate.vtt"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video_id")
    args = parser.parse_args()
    if not VIDEO_ID_RE.fullmatch(args.video_id):
        raise RuntimeError("invalid YouTube video ID")
    work = WORK_ROOT / args.video_id
    state_path = work / "job-state.json"
    state = load_json(state_path)
    if not isinstance(state, dict) or state.get("youtubeId") != args.video_id:
        raise RuntimeError("missing or mismatched prepared job state")
    mode = state.get("mode")
    if mode not in {"full", "highlights"}:
        raise RuntimeError("job mode must be full or highlights")
    validate_single_translation_progress(work, state, args.video_id)

    progress_path = work / "translation-progress.json"
    progress = load_json(progress_path) if progress_path.is_file() else {}
    if not isinstance(progress, dict):
        raise RuntimeError("invalid translation-progress.json")
    timing, candidate = select_timing(work, mode, progress)
    if timing == "audio-aligned" and state.get("translationProgressFile") != progress_path.name:
        raise RuntimeError("audio-aligned jobs must declare translation-progress.json")
    source = work / "source-cues.json"
    boundary_file = work / ("chapters.json" if mode == "full" else "scenes.json")
    review = work / "review.md"
    metadata = work / "publish-metadata.json"
    for path in (candidate, source, boundary_file, review, metadata):
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"required non-empty job file is missing: {path.name}")
    validate_metadata(metadata, args.video_id)
    validator = ROOT / "tools" / (
        "validate_subtitle_package.py" if mode == "full" else "validate_partial_subtitle_package.py"
    )
    command = [sys.executable, str(validator), "--source", str(source), "--vtt", str(candidate)]
    command += ["--chapters" if mode == "full" else "--scenes", str(boundary_file)]
    if timing == "audio-aligned":
        sys.path.insert(0, str(ROOT / "tools"))
        from validate_audio_aligned import validate
        try:
            output = validate(work, args.video_id, candidate)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise RuntimeError(f"audio-aligned validation failed: {error}") from error
    elif timing == "livecap-reviewed":
        sys.path.insert(0, str(ROOT / "tools"))
        from validate_reviewed_livecap import validate
        try:
            output = validate(work, args.video_id)
        except (ValueError, KeyError, TypeError) as error:
            raise RuntimeError(f"reviewed Livecap validation failed: {error}") from error
    else:
        completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False)
        output = "\n".join(part for part in (completed.stdout.strip(), completed.stderr.strip()) if part)
        if completed.returncode:
            raise RuntimeError(f"subtitle validation failed:\n{output}")

    files = [candidate, boundary_file, review, metadata]
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    seal = {
        "version": 1,
        "youtubeId": args.video_id,
        "mode": mode,
        "timingMode": timing,
        "candidateFile": candidate.name,
        "validatedAt": now,
        "validatorResult": output,
        "publicationApproved": False,
        "files": {path.name: {"sha256": digest(path), "bytes": path.stat().st_size} for path in files},
    }
    if timing == "audio-aligned":
        seal["audioReviewSha256"] = digest(progress_path)
    write_json(work / "approval-ready.json", seal)
    state.update(
        {
            "status": "ready_for_publication_approval",
            "validatedAt": now,
            "publicationApproved": False,
            "nextAction": "Wait for the user's separate publication approval.",
        }
    )
    write_json(state_path, state)
    print(output)
    print(f"SEALED: {args.video_id} is ready for a separate publication approval; nothing was published.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        print(f"FAILED: {error}", file=sys.stderr)
        raise SystemExit(1)
