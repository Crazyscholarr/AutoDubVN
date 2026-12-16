"""Independent measured pacing primitives; no AutoDubVN imports or services."""
from .budget import allocate_syllables, budget_group, budget_seconds, effective_slot, max_syllables, percentile, spoken_text, syllables, translation_budgets
from .calibration import CalibrationProfile, RecordingEvidence, calibration_key, load_profile, profile_from_recordings, save_profile
from .config import ConfigConflictError, PacingConfig
from .models import Cue, FragmentBudget, GroupBudget, SentenceGroup
from .timeline import build_timeline, can_join, ends_sentence, group_sentences, packed_source_tail

__all__ = ["PacingConfig", "ConfigConflictError", "Cue", "SentenceGroup", "FragmentBudget", "GroupBudget", "CalibrationProfile", "RecordingEvidence", "calibration_key", "profile_from_recordings", "load_profile", "save_profile", "group_sentences", "build_timeline", "can_join", "ends_sentence", "packed_source_tail", "effective_slot", "budget_seconds", "budget_group", "translation_budgets", "allocate_syllables", "max_syllables", "spoken_text", "syllables", "percentile"]
