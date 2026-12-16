import json
import tempfile
import unittest
from pathlib import Path

from autodub.asr.artifacts import (caption_signature, load_caption_artifacts,
                                  reused_caption_source, save_caption_artifacts)
from autodub.asr.nonspeech import bind_source, save_latest_review
from autodub.srt_utils import Segment, save_srt_file


class CaptionArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.media = self.root/'source.mp4'
        self.media.write_bytes(b'first source')
        bind_source(self.root, self.media)
        self.raw = [Segment(1, 12.64, 12.8, '话。直')]
        self.packed = [Segment(1, 12.64, 12.72, '话。'), Segment(2, 12.72, 12.8, '直')]
        self.review = [dict(start=30, end=35, reason='recognition_clock_failure', withheld=True)]

    def test_raw_source_and_display_signature_survive_srt_reload(self):
        from autodub.srt_utils import load_srt_file
        save_caption_artifacts(self.root, self.raw, self.packed, self.review)
        path = self.root/'captions.srt'
        save_srt_file(str(path), self.packed)
        loaded = load_srt_file(str(path))
        raw, review = reused_caption_source(self.root, loaded)
        self.assertEqual([(s.start,s.end,s.text) for s in raw], [(12.64,12.8,'话。直')])
        self.assertEqual(review, self.review)
        self.assertEqual(caption_signature(loaded), caption_signature(self.packed))

    def test_legacy_migration_matches_published_captions_not_latest_failed_repack(self):
        old = self.root/'caption-review-original'
        old.mkdir()
        save_srt_file(str(old/'source.srt'), self.raw)
        save_srt_file(str(old/'packed.needs-review.srt'), self.packed)
        (old/'review.json').write_text(json.dumps(self.review), encoding='utf-8')
        failed = self.root/'caption-review-newer-failed'
        failed.mkdir()
        save_srt_file(str(failed/'source.srt'), self.packed)
        save_srt_file(str(failed/'packed.needs-review.srt'), [])
        false_review = [dict(start=12.64, end=12.72, reason='missing_speech_marks', withheld=True)]
        (failed/'review.json').write_text(json.dumps(false_review), encoding='utf-8')
        save_latest_review(self.root, false_review, failed)
        artifact = load_caption_artifacts(self.root, self.packed)
        self.assertEqual(artifact['review'], self.review)
        self.assertEqual(caption_signature(artifact['source']), caption_signature(self.raw))
        # Preserve the genuine recognizer blocker; no blanket noise acceptance.
        self.assertEqual(artifact['review'][0]['reason'], 'recognition_clock_failure')

    def test_changed_caption_file_and_source_never_reuse_unrelated_evidence(self):
        save_caption_artifacts(self.root, self.raw, self.packed, self.review)
        changed = [Segment(1, 12.64, 12.8, 'different text')]
        self.assertIsNone(load_caption_artifacts(self.root, changed))
        self.media.write_bytes(b'replaced source')
        bind_source(self.root, self.media)
        self.assertIsNone(load_caption_artifacts(self.root, self.packed))


if __name__ == '__main__':
    unittest.main()
