"""Local AudioSet evidence. Music under speech must never suppress dialogue.

Model: MIT/ast-finetuned-audioset-10-10-0.4593 (BSD-3-Clause).
Scores are independent sigmoid probabilities, NOT a softmax competition
between music and speech. Raw scores are retained in recognition checkpoints.
"""
from __future__ import annotations

from .common import _MODEL_CACHE, cached_pretrained
from ..utils import log, raise_if_cancelled

MODEL_ID = "MIT/ast-finetuned-audioset-10-10-0.4593"
SPEECH = {"Speech", "Male speech, man speaking", "Female speech, woman speaking",
          "Child speech, kid speaking", "Conversation", "Narration, monologue",
          "Whispering", "Shout", "Yell", "Screaming"}
SINGING = {"Singing", "Choir", "Chant", "Mantra", "Rapping", "Humming",
           "Male singing", "Female singing", "Child singing"}
INSTRUMENTS = {"Musical instrument", "Piano", "Electric piano", "Keyboard (musical)",
               "Guitar", "Acoustic guitar", "Electric guitar", "Violin, fiddle",
               "String section", "Orchestra", "Synthesizer", "Organ"}


def choose_device(requested="auto"):
    import torch
    if requested == "auto":
        if torch.cuda.is_available():
            try:
                torch.zeros(1, device="cuda").add_(1).cpu()
                return "cuda"
            except Exception:
                pass
        return "cpu"
    return "cuda" if str(requested).startswith("cuda") else "cpu"


class AudioEvents:
    def __init__(self, device="auto"):
        import torch
        from transformers import AutoFeatureExtractor, ASTForAudioClassification
        self.device = choose_device(device)
        key = ("audioset-ast", self.device)
        cached = _MODEL_CACHE.get(key)
        if cached is None:
            log("Nạp bộ phân loại thoại / nhạc / tiếng hát (AST AudioSet)…", "info")
            extractor = cached_pretrained(AutoFeatureExtractor, MODEL_ID)
            model = cached_pretrained(ASTForAudioClassification, MODEL_ID, use_safetensors=True)
            model = model.eval().to(self.device)
            _MODEL_CACHE[key] = (extractor, model)
        self.extractor, self.model = _MODEL_CACHE[key]
        self.torch = torch

    def scan(self, samples, start=0., step=4.):
        """Bounded windows; keep speech/music mixtures and uncertain decisions."""
        import numpy as np
        import math
        if not math.isfinite(step) or step <= 0 or int(step * 16000) < 1:
            raise ValueError('Audio event step must be a positive duration.')
        rows = []
        pending = []
        count = len(samples)
        for first in range(0, count, int(step * 16000)):
            raise_if_cancelled()
            last = min(count, first + int(step * 16000))
            audio = samples[first:last]
            rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) if len(audio) else 0.0
            row = dict(start=start + first / 16000, end=start + last / 16000,
                       speech=0., music=0., singing=0., silence=rms < 1e-5)
            if not row["silence"]:
                # AST kaldi fbank requires >= 400 samples (25 ms @ 16 kHz); pad tiny trailing tails.
                if len(audio) < 400:
                    audio = np.pad(audio, (0, 400 - len(audio)))
                pending.append((row, audio))
            rows.append(row)

        # AST's padded spectrograms have the same shape for every 4 s slice.
        # Batch their GPU forwards without changing the FP32 classifier or its
        # thresholds. CPU retains one-at-a-time inference to bound memory.
        batch_size = 4 if self.device == 'cuda' else 1
        cursor = 0
        while cursor < len(pending):
            raise_if_cancelled()
            batch = pending[cursor:cursor+batch_size]
            retry = False
            try:
                scores_batch = self._scores([audio for _, audio in batch])
            except self.torch.cuda.OutOfMemoryError:
                if batch_size == 1:
                    raise
                batch_size = max(1, batch_size // 2)
                retry = True
            if retry:
                # Leave the handler first: its traceback owns _scores' failed
                # tensors, which otherwise remain allocated during empty_cache.
                self.torch.cuda.empty_cache()
                continue
            if len(scores_batch) != len(batch):
                raise ValueError('Audio classifier returned an incomplete batch.')
            labels = self.model.config.id2label
            for (row, _), scores in zip(batch, scores_batch):
                row.update(
                    speech=max((v for i, v in enumerate(scores) if labels[i] in SPEECH), default=0.),
                    music=max((v for i, v in enumerate(scores) if labels[i] == "Music"), default=0.),
                    singing=max((v for i, v in enumerate(scores) if labels[i] in SINGING), default=0.),
                    top=sorted(((labels[i], round(v, 4)) for i, v in enumerate(scores)),
                               key=lambda item: item[1], reverse=True)[:4])
            cursor += len(batch)
        return rows

    def _scores(self, audio_batch):
        # Keep tensors in this frame so an OOM unwinds their references before
        # scan retries the exact same rows at a smaller batch size.
        inputs = self.extractor(audio_batch, sampling_rate=16000, return_tensors="pt")
        inputs = {k: v.to(self.device) for k, v in inputs.items()}
        with self.torch.inference_mode():
            return self.model(**inputs).logits.sigmoid().cpu().tolist()


def event_kind(row, include_singing=False):
    """Only high-confidence absence of speech can exclude ASR text."""
    if row.get("silence"):
        return "silence"
    speech = row.get("speech", 0.)
    if speech >= .08:
        return "speech"  # speech + background music is still dialogue
    if include_singing:
        return "uncertain"  # do not erase lyrics based on the generic Music label
    if row.get("singing", 0.) >= .35 and speech < .04:
        return "singing"
    if row.get("music", 0.) >= .85 and speech < .025:
        return "music"
    return "uncertain"


def excluded_span(start, end, events, include_singing=False):
    """Require complete coverage; preserve tokens crossing an uncertain boundary."""
    # AudioSet can give an isolated instrument a moderate Music score. Require
    # a sustained run of *both* instrument and music evidence, with virtually
    # no speech or singing, instead of lowering the generic music threshold.
    instrumental = []
    run = []
    for row in events:
        instrument = max((score for label, score in row.get('top', [])
                          if label in INSTRUMENTS), default=0.)
        candidate = (row.get('music', 0.) >= .4 and instrument >= .075
                     and row.get('speech', 0.) < .02 and row.get('singing', 0.) < .01)
        if run and (not candidate or row['start'] > run[-1]['end']+.001):
            if run[-1]['end']-run[0]['start'] >= 12.:
                instrumental.append((run[0]['start'], run[-1]['end']))
            run = []
        if candidate:
            run.append(row)
    if run and run[-1]['end']-run[0]['start'] >= 12.:
        instrumental.append((run[0]['start'], run[-1]['end']))
    # J-Rock / anime OP, ED and insert songs with heavy guitars or synth often score
    # moderate Music (>=0.50), small Singing (>=0.01), and very low Speech (<0.08)
    # on AudioSet AST. Require a sustained >=12 s contiguous run so isolated
    # uncertain slices and dialogue over BGM are never touched.
    sustained_song = []
    if not include_singing:
        song_run = []
        for row in events:
            song_cand = (row.get('music', 0.) >= .50
                         and row.get('singing', 0.) >= .01
                         and row.get('speech', 0.) < .08)
            if song_run and (not song_cand or row['start'] > song_run[-1]['end'] + .001):
                if song_run[-1]['end'] - song_run[0]['start'] >= 12.:
                    sustained_song.append((song_run[0]['start'], song_run[-1]['end']))
                song_run = []
            if song_cand:
                song_run.append(row)
        if song_run and song_run[-1]['end'] - song_run[0]['start'] >= 12.:
            sustained_song.append((song_run[0]['start'], song_run[-1]['end']))
    covered = start
    kinds = set()
    for row in events:
        if row['end'] <= start or row['start'] >= end:
            continue
        kind = event_kind(row, include_singing)
        if kind == 'uncertain' and any(a <= row['start'] and b >= row['end'] for a,b in instrumental):
            kind = 'instrumental'
        if kind == 'uncertain' and any(a <= row['start'] and b >= row['end'] for a,b in sustained_song):
            kind = 'singing'
        if kind not in {"music", "singing", "silence", "instrumental"} or row['start'] > covered + .001:
            return None
        covered = max(covered, row['end'])
        kinds.add(kind)
    return "+".join(sorted(kinds)) if covered >= end - .001 and kinds else None
