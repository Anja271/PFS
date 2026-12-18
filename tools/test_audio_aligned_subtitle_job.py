#!/usr/bin/env python3
"""Offline regression tests for both full subtitle timing variants."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from validate_audio_aligned import digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import finalize_subtitle_job as finalize
import finalize_vlast_caption_job as assisted
from publish_subtitle_job import verify_sealed_package


class AudioAlignedSubtitleJobTests(unittest.TestCase):
    video_id = "fixture123"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.work = self.root / self.video_id
        self.work.mkdir()
        self.write("job-state.json", dict(youtubeId=self.video_id, mode="full",
                                         translationProgressFile="translation-progress.json"))
        self.write("metadata.json", dict(youtubeId=self.video_id, durationSeconds=8))
        self.write("publish-metadata.json", dict(youtubeId=self.video_id, date="2026-01-01",
                                                    originalTitle="테스트", displayTitle="Test"))
        self.write("chapters.json", [dict(startSeconds=1, title="Opening")])
        self.write("source-cues.json", [dict(startSeconds=1, source="첫째"), dict(startSeconds=4, source="둘째")])
        self.write_text("review.md", "Fixture review.")
        self.write_text("candidate.vtt", "WEBVTT\n\n00:00:01.000 --> 00:00:03.999\nFirst.\n\n"
                        "00:00:04.000 --> 00:00:06.000\nSecond.\n")
        self.progress = dict(youtubeId=self.video_id, cues=[], chunks=[], uncertainties=[], speakerNotes=[])
        self.save()

    def write(self, name, data):
        self.write_text(name, json.dumps(data))

    def write_text(self, name, data):
        (self.work / name).write_text(data, encoding="utf-8")

    def save(self):
        self.write("translation-progress.json", self.progress)

    def prepare_audio(self, name="audio-aligned.vtt"):
        self.write_text(name, "WEBVTT\n\n00:00:01.340 --> 00:00:02.610\nFirst.\n\n"
                        "00:00:04.500 --> 00:00:05.321\nSecond.\n")
        self.write("local-asr.json", {"onsetsMs": [1360, 4500]})
        self.progress.update(
            status="review-complete",
            finalEditorialAudit=dict(complete=True, songAuditComplete=True, wordplayAuditComplete=True,
                                     speakerAuditComplete=True, unresolvedMaterialQuestions=[]),
            reviewedRanges=[dict(first=0, lastExclusive=2, **{"pass": p}) for p in (1, 2)],
            audioAlignment=dict(
                version=1, candidateSha256=digest(self.work / name),
                youtubeSourceSha256=digest(self.work / "source-cues.json"),
                evidenceFiles={"local-asr.json": digest(self.work / "local-asr.json")},
                omissions={}, readabilityExceptions={"4500": "Fast reply; next turn starts promptly."},
            ),
            cues=[
                dict(startMs=a, endMs=b, translation=t, sourceIds=[s],
                     audioEvidence=dict(file="local-asr.json", speechStartMs=w))
                for a, b, t, s, w in [(1340, 2610, "First.", "1", 1360), (4500, 5321, "Second.", "4", 4500)]
            ],
        )
        self.save()

    def seal(self):
        with patch.object(finalize, "WORK_ROOT", self.root), patch.object(sys, "argv", ["finalize", self.video_id]):
            finalize.main()
        return json.loads((self.work / "approval-ready.json").read_text())

    def test_youtube_fallback_when_no_audio_variant(self):
        seal = self.seal()
        self.assertEqual(seal["timingMode"], "youtube")
        self.assertEqual(verify_sealed_package(self.work, seal).name, "candidate.vtt")

    def test_audio_takes_precedence_and_exact_file_is_sealed(self):
        self.prepare_audio()
        seal = self.seal()
        self.assertEqual(seal["timingMode"], "audio-aligned")
        self.assertEqual(verify_sealed_package(self.work, seal).name, "audio-aligned.vtt")
        self.assertIn(b"00:00:04.500 --> 00:00:05.321", verify_sealed_package(self.work, seal).read_bytes())

    def test_audio_may_be_the_canonical_candidate(self):
        self.prepare_audio("candidate.vtt")
        self.assertEqual(verify_sealed_package(self.work, self.seal()).name, "candidate.vtt")

    def test_audio_can_account_for_paired_livecap_rows(self):
        self.prepare_audio()
        self.write("paired-source.json", [
            {"seg": "s1", "startMs": 1130}, {"seg": "s2", "startMs": 4270},
        ])
        self.progress["workflow"] = "livecap-korean-led-full-review"
        self.progress["audioAlignment"]["pairedSourceSha256"] = digest(self.work / "paired-source.json")
        for cue, key in zip(self.progress["cues"], ("s1", "s2"), strict=True):
            cue["sourceIds"] = [key]
        self.save()
        self.assertEqual(self.seal()["timingMode"], "audio-aligned")

    def test_audio_evidence_change_is_detected(self):
        self.prepare_audio()
        self.write("local-asr.json", {"onsetsMs": [1360, 4600]})
        with self.assertRaisesRegex(RuntimeError, "audio evidence changed"):
            self.seal()

    def test_assisted_fallback_cannot_overwrite_audio_candidate(self):
        self.prepare_audio("candidate.vtt")
        checksum = digest(self.work / "candidate.vtt")
        with patch.object(assisted, "WORK_ROOT", self.root), patch.object(sys, "argv", ["finalize", self.video_id]):
            with self.assertRaisesRegex(RuntimeError, "audio-aligned version is available"):
                assisted.main()
        self.assertEqual(checksum, digest(self.work / "candidate.vtt"))

    def test_invalid_audio_never_falls_back_to_valid_youtube(self):
        self.prepare_audio()
        del self.progress["cues"][1]["audioEvidence"]
        self.save()
        with self.assertRaisesRegex(RuntimeError, "onset has no audio evidence"):
            self.seal()
        self.assertFalse((self.work / "approval-ready.json").exists())

    def test_explicit_sampled_release_never_claims_full_review(self):
        self.prepare_audio()
        self.progress["status"] = "translation-in-progress"
        del self.progress["cues"][1]["audioEvidence"]
        self.progress["audioAlignment"]["sampledRelease"] = dict(
            approvedCandidateSha256=self.progress["audioAlignment"]["candidateSha256"],
            reviewSha256=digest(self.work / "review.md"),
            acceptedByUser=True, sampledCueStartsMs=[1340],
            acceptedUncertainOnsets={"4500": "Retained onset, evidence not conclusive."},
        )
        self.save()
        self.assertIn("Sampled editorial release", self.seal()["validatorResult"])
        self.progress["finalEditorialAudit"]["unresolvedMaterialQuestions"] = ["A quiz answer appears early."]
        self.save()
        with self.assertRaisesRegex(RuntimeError, "known material editorial questions"):
            self.seal()
        self.progress["finalEditorialAudit"]["unresolvedMaterialQuestions"] = []
        self.save()
        self.write_text("review.md", "Changed scope.")
        with self.assertRaisesRegex(RuntimeError, "editorial review is incomplete"):
            self.seal()

    def test_documented_source_nudge_is_not_called_audio_evidence(self):
        self.prepare_audio()
        first = self.progress["cues"][0]
        del first["audioEvidence"]
        first["sourceTimingAdjustment"] = {"sourceId": "1", "reason": "Bounded reading placement."}
        self.save()
        self.assertEqual(self.seal()["timingMode"], "audio-aligned")
        # A note alone cannot make a half-second shift an approved nudge.
        second = self.progress["cues"][1]
        del second["audioEvidence"]
        second["sourceTimingAdjustment"] = {"sourceId": "4", "reason": "Claimed placement."}
        self.save()
        with self.assertRaisesRegex(RuntimeError, "invalid source timing adjustment"):
            self.seal()

    def test_dense_sibilant_text_is_counted_without_removing_letters(self):
        self.prepare_audio()
        original = self.work / "audio-aligned.vtt"
        line = "Sisters see Swiss scissors."
        original.write_text(original.read_text().replace("First.", line * 2), encoding="utf-8")
        self.progress["cues"][0]["translation"] = line * 2
        self.progress["audioAlignment"]["candidateSha256"] = digest(original)
        self.save()
        with self.assertRaisesRegex(RuntimeError, "readability exceptions"):
            self.seal()

    def test_duration_exceptions_are_explicit(self):
        self.prepare_audio()
        self.progress["audioAlignment"]["readabilityExceptions"] = {}
        self.save()
        with self.assertRaisesRegex(RuntimeError, "readability exceptions"):
            self.seal()

    def test_source_rows_cannot_disappear(self):
        self.prepare_audio()
        self.progress["cues"][1]["sourceIds"] = []
        self.save()
        with self.assertRaisesRegex(RuntimeError, "source rows must be represented"):
            self.seal()

    def test_candidate_changed_after_sealing(self):
        self.prepare_audio()
        seal = self.seal()
        self.write_text("audio-aligned.vtt", "Changed.")
        with self.assertRaisesRegex(RuntimeError, "sealed file changed"):
            verify_sealed_package(self.work, seal)

    def test_youtube_seal_becomes_stale_when_audio_appears(self):
        seal = self.seal()
        self.prepare_audio()
        with self.assertRaisesRegex(RuntimeError, "finalize it before publishing"):
            verify_sealed_package(self.work, seal)

    def test_audio_review_changed_after_sealing(self):
        self.prepare_audio()
        seal = self.seal()
        self.progress["status"] = "translation-in-progress"
        self.save()
        with self.assertRaisesRegex(RuntimeError, "review changed"):
            verify_sealed_package(self.work, seal)

    def test_audio_file_without_review_blocks_selection(self):
        self.write_text("audio-aligned.vtt", "WEBVTT")
        with self.assertRaisesRegex(RuntimeError, "requires a timing and source review"):
            self.seal()


if __name__ == "__main__":
    unittest.main()
