"""CPU OCR sessions that leave the GPU decoder's host thread available."""
from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=1)
def _quiet_ocr_type():
    from rapidocr import RapidOCR
    from rapidocr.inference_engine.onnxruntime.main import OrtInferSession

    class QuietOrtSession(OrtInferSession):
        @staticmethod
        def _init_sess_opts(cfg):
            options = OrtInferSession._init_sess_opts(cfg)
            # Four OCR wrappers own several sessions each. Their idle thread
            # pools must not spin while PyTorch feeds the GPU. Keep operator
            # threads, models, providers and numerical settings unchanged.
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            return options

    class QuietOCR(RapidOCR):
        def _load_config(self, config_path, params):
            cfg = super()._load_config(config_path, params)
            # RapidOCR supports supplied ONNX InferenceSession objects. Build
            # these through its own resolver/verification/provider setup, then
            # let its ordinary detector, classifier and recognizer wrap them.
            cfg._set_flag("allow_objects", True)
            for name in ("Det", "Cls", "Rec"):
                section = cfg[name]
                if section.engine_type.value != "onnxruntime":
                    continue
                section.engine_cfg = cfg.EngineConfig[section.engine_type.value]
                section.model_root_dir = cfg.Global.model_root_dir
                section.session = QuietOrtSession(section).session
            return cfg

    return QuietOCR


def create_ocr_engine(params):
    return _quiet_ocr_type()(params=params)
