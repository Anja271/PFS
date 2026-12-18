#!/usr/bin/env python3
"""Verify an audio cache's VOD origin from overlapping local waveforms."""

from __future__ import annotations

import argparse
import json
import math
import operator
import subprocess
import sys
from array import array
from itertools import accumulate
from pathlib import Path
from statistics import median

RATE = 1000
WINDOW = 0.7
MIN_CORRELATION = 0.96
MAX_SPREAD_MS = 12


def decode(path: Path, start: float, length: float) -> array:
    data = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-ss", str(start), "-i", str(path),
         "-t", str(length), "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"],
        check=True, capture_output=True,
    ).stdout
    waveform = array("f")
    waveform.frombytes(data)
    if sys.byteorder != "little":
        waveform.byteswap()
    return waveform


def best_match(reference, cache) -> tuple[int, float]:
    """Find a nonambiguous waveform match; reject silence and repeated peaks."""
    length = len(reference)
    if length < RATE * WINDOW * .95 or len(cache) < length:
        raise ValueError("not enough overlapping audio")
    energy = sum(x * x for x in reference)
    if energy < length * 1e-8:
        raise ValueError("reference window is too quiet")
    squared = list(accumulate((x * x for x in cache), initial=0))
    scores = []
    for i in range(len(cache) - length + 1):
        test_energy = squared[i + length] - squared[i]
        if test_energy < length * 1e-8:
            scores.append(-1.0)
        else:
            dot = sum(map(operator.mul, reference, cache[i:i + length]))
            scores.append(dot / math.sqrt(energy * test_energy))
    position = max(range(len(scores)), key=scores.__getitem__)
    score = scores[position]
    if score < MIN_CORRELATION:
        raise ValueError(f"weak waveform match ({score:.3f})")
    other = max((value for i, value in enumerate(scores) if abs(i - position) > 40), default=-1.0)
    if other >= score - .01:
        raise ValueError("two different offsets match this window; use distinctive audio")
    return position, score


def verify(reference: Path, cache: Path, reference_origin: float, guess: float,
           points: list[float], search: float) -> dict:
    if not all(math.isfinite(x) for x in [reference_origin, guess, search, *points]):
        raise ValueError("times must be finite")
    if reference_origin < 0 or guess < 0 or not 0 < search <= 30:
        raise ValueError("origins must be nonnegative and search must be between 0 and 30 seconds")
    points = sorted(points)
    if len(points) < 3 or any(b - a < WINDOW for a, b in zip(points, points[1:])):
        raise ValueError("supply at least three non-overlapping VOD windows")
    if points[0] < reference_origin:
        raise ValueError("a VOD window begins before the trusted reference")
    matches = []
    for vod_second in points:
        expected = vod_second - guess
        low = max(0, round((expected - search) * RATE))
        high = round((expected + search) * RATE)
        if high < low:
            raise ValueError("a VOD window lies outside the candidate audio")
        query = decode(reference, vod_second - reference_origin, WINDOW)
        segment = decode(cache, low / RATE, (high - low) / RATE + WINDOW)
        i, score = best_match(query, segment)
        matches.append({
            "vodSeconds": vod_second,
            "cacheOffsetSeconds": (low + i) / RATE,
            "originSeconds": vod_second - (low + i) / RATE,
            "correlation": round(score, 4),
        })
    origins = [m["originSeconds"] for m in matches]
    if (max(origins) - min(origins)) * 1000 > MAX_SPREAD_MS + 1e-6:
        raise ValueError("overlap windows disagree; no single audio origin was verified")
    return {"reference": reference.name, "cache": cache.name,
            "referenceOriginSeconds": reference_origin,
            "originSeconds": round(median(origins), 4), "matches": matches}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--reference-origin", type=float, required=True, help="already trusted VOD start")
    parser.add_argument("--cache-guess", type=float, required=True, help="approximate VOD start to search around")
    parser.add_argument("--at", type=float, nargs="+", required=True, help="VOD positions in the overlap")
    parser.add_argument("--search", type=float, default=12, help="seconds on each side of the guess")
    args = parser.parse_args()
    try:
        result = verify(args.reference, args.cache, args.reference_origin, args.cache_guess, args.at, args.search)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Audio origin not verified: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
