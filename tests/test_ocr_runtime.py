import unittest
from pathlib import Path


class QuietOCRRuntimeTests(unittest.TestCase):
    def test_quiet_sessions_preserve_real_ocr_outputs_and_worker_isolation(self):
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        import rapidocr
        from rapidocr import RapidOCR
        from autodub.asr.ocr_runtime import create_ocr_engine

        # This is an offline integration check, not a model download test.
        model_root = Path(rapidocr.__file__).parent / "models"
        if len(list(model_root.glob("*.onnx"))) < 3:
            self.skipTest("Cached RapidOCR models are required for offline comparison")
        params = {
            "Global.use_cls": False, "Global.log_level": "error",
            "Det.limit_side_len": 960, "Det.limit_type": "max",
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 2,
        }
        previous = RapidOCR(params=params)
        current = create_ocr_engine(params)
        image = Image.new("RGB", (600, 140), "white")
        ImageDraw.Draw(image).text((20, 35), "HELLO 123", font=ImageFont.load_default(size=48), fill="black")
        pixels = np.asarray(image)[:, :, ::-1]
        old_result, new_result = previous(pixels), current(pixels)
        self.assertTrue(old_result.txts)
        self.assertEqual(old_result.txts, new_result.txts)
        np.testing.assert_array_equal(old_result.scores, new_result.scores)
        for name in ("text_det", "text_cls", "text_rec"):
            old = getattr(previous, name).session.session
            new = getattr(current, name).session.session
            self.assertIsNot(old, new)
            old_options, options = old.get_session_options(), new.get_session_options()
            self.assertEqual(options.intra_op_num_threads, old_options.intra_op_num_threads)
            self.assertEqual(options.inter_op_num_threads, old_options.inter_op_num_threads)
            self.assertEqual(options.graph_optimization_level, old_options.graph_optimization_level)
            self.assertEqual(new.get_providers(), old.get_providers())
            for pool in ("intra_op", "inter_op"):
                self.assertEqual(options.get_session_config_entry(f"session.{pool}.allow_spinning"), "0")


if __name__ == "__main__":
    unittest.main()
