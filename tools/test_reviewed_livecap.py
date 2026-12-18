#!/usr/bin/env python3
"""Fail-closed regression checks for the opt-in reviewed regrouping gate."""
import json
import tempfile
import unittest
from pathlib import Path

from validate_reviewed_livecap import digest, validate


class ReviewedLivecapTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="plave-ledger-test-")
        self.work = Path(self.directory.name)
        self.rows = [dict(seg="s1", startMs=1000, endMs=3000),
                     dict(seg="s2", startMs=4000, endMs=6500)]
        self.write("source.json", self.rows)
        self.write("source-cues.json", [{"startSeconds": 1}, {"startSeconds": 4}])
        self.write("chapters.json", [{"startSeconds": 1, "title": "Opening"}])
        self.state = dict(
            youtubeId="fixture123", workflow="livecap-korean-led-full-review",
            status="review-complete", pairedSourcePath=str(self.work / "source.json"),
            livecapSourceRows=2,
            finalEditorialAudit=dict(complete=True, retimingAuthorized=True,
                unresolvedMaterialQuestions=[],
                pairedSourceSha256=digest(self.work / "source.json"),
                youtubeSourceSha256=digest(self.work / "source-cues.json"),
                songAuditComplete=True, wordplayAuditComplete=True, speakerAuditComplete=True),
            reviewedRanges=[dict(first=0, lastExclusive=2, **{"pass": p}) for p in (1, 2)],
            sourceTranslationLedger=[dict(sourceId=r["seg"], sourceIndex=i,
                startMs=r["startMs"], endMs=r["endMs"], translation="Hello.", suppressed=False)
                for i, r in enumerate(self.rows)],
            cues=[dict(startMs=r["startMs"], endMs=r["endMs"], translation="Hello.",
                       sourceIds=[r["seg"]]) for r in self.rows],
            compositionAudit=dict(pendingReadabilityFlags=[], unusedCardEditStarts=[]))

    def tearDown(self):
        self.directory.cleanup()

    def write(self, name, value):
        (self.work / name).write_text(json.dumps(value), encoding="utf-8")

    def emit(self):
        self.write("translation-progress.json", self.state)
        blocks = ["WEBVTT", ""]
        for cue in self.state["cues"]:
            def stamp(ms):
                return f"00:00:{ms // 1000:02}.{ms % 1000:03}"
            blocks.extend([f"{stamp(cue['startMs'])} --> {stamp(cue['endMs'])}",
                           cue["translation"], ""])
        (self.work / "candidate.vtt").write_text("\n".join(blocks) + "\n", encoding="utf-8")

    def assert_rejected(self):
        self.emit()
        with self.assertRaises(ValueError):
            validate(self.work, "fixture123")

    def test_valid_source_accounted_package(self):
        self.emit()
        self.assertIn("2 original Livecap rows", validate(self.work, "fixture123"))

    def test_missing_source_disposition(self):
        self.state["cues"].pop()
        self.assert_rejected()

    def test_source_drift(self):
        self.write("source.json", self.rows + [dict(seg="s3")])
        self.assert_rejected()

    def test_incomplete_second_pass(self):
        self.state["reviewedRanges"][1]["lastExclusive"] = 1
        self.assert_rejected()

    def test_overlap(self):
        self.state["cues"][0]["endMs"] = 4500
        self.assert_rejected()

    def test_unanchored_onset(self):
        self.state["cues"][1]["startMs"] = 4100
        self.assert_rejected()

    def test_short_flash(self):
        self.state["cues"][0]["endMs"] = 1500
        self.assert_rejected()

    def test_dense_text(self):
        self.state["cues"][0]["translation"] = "Too many words to read in this very short interval. " * 2
        self.assert_rejected()

    def test_candidate_changed_after_review(self):
        self.emit()
        path = self.work / "candidate.vtt"
        path.write_text(path.read_text().replace("Hello.", "Changed."), encoding="utf-8")
        with self.assertRaises(ValueError):
            validate(self.work, "fixture123")

    def test_no_implicit_regrouping_authority(self):
        self.state["finalEditorialAudit"]["retimingAuthorized"] = False
        self.assert_rejected()

    def test_duplicate_state_key(self):
        self.emit()
        path = self.work / "translation-progress.json"
        path.write_text(path.read_text().replace('{"youtubeId":', '{"youtubeId":"other", "youtubeId":'), encoding="utf-8")
        with self.assertRaises(ValueError):
            validate(self.work, "fixture123")


if __name__ == "__main__":
    unittest.main()
