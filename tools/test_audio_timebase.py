#!/usr/bin/env python3
"""Test audio-origin matching without media or network access."""

import random
import unittest
from pathlib import Path
from unittest.mock import patch

from check_audio_timebase import best_match, verify


class AudioTimebaseTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(261217)
        self.samples = [rng.uniform(-1, 1) for _ in range(6000)]

    def test_exact_overlap(self):
        offset, correlation = best_match(self.samples[1234:1934], self.samples[:3000])
        self.assertEqual(offset, 1234)
        self.assertAlmostEqual(correlation, 1)

    def test_ambiguity_and_silence_do_not_verify(self):
        word = self.samples[:700]
        with self.assertRaisesRegex(ValueError, "two different offsets"):
            best_match(word, word + self.samples[800:900] + word)
        with self.assertRaisesRegex(ValueError, "too quiet"):
            best_match([0.0] * 700, self.samples)

    def test_three_windows_recover_true_origin_not_guess(self):
        def fake_decode(path, start, duration):
            origin = 0 if path.name == "vod" else 1.25
            i = round((start + origin) * 1000)
            return self.samples[i:i + round(duration * 1000)]

        with patch("check_audio_timebase.decode", fake_decode):
            report = verify(Path("vod"), Path("cache"), 0, 1.7, [2, 3, 4], .8)
        self.assertEqual(report["originSeconds"], 1.25)
        self.assertEqual(len(report["matches"]), 3)

    def test_rejects_inconsistent_windows(self):
        with (patch("check_audio_timebase.decode", return_value=self.samples),
              patch("check_audio_timebase.best_match", side_effect=[(150, .99), (170, .99), (150, .99)])):
            with self.assertRaisesRegex(ValueError, "disagree"):
                verify(Path("vod"), Path("cache"), 0, .8, [2, 3, 4], .15)


if __name__ == "__main__":
    unittest.main()
