"""Serializable pacing evidence, keeping predictions distinct from measurements."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
from typing import Mapping

from .planner import PlanResult
from .validator import validate_plan


def percentile(values, quantile: float) -> float | None:
    values = sorted(values)
    if not values:
        return None
    position = (len(values) - 1) * quantile
    first = int(position)
    last = min(first + 1, len(values) - 1)
    return values[first] + (values[last] - values[first]) * (position - first)


def build_report(result: PlanResult, *, stage_times: Mapping[str, float] | None = None) -> dict:
    audit = validate_plan(result)
    observed = [unit.speed for unit in result.placements if unit.rendered_duration_is_measured]
    planned = [unit.speed for unit in result.placements]
    rescued = Counter(step for unit in result.placements if not unit.manual_reason for step in set(unit.rescue_steps))
    cuts = [{"cue_ids": list(unit.cue_ids), "tail_cut_s": unit.tail_cut_s, "fade_ms": unit.fade_ms}
            for unit in result.placements if unit.tail_cut_s > 0]
    natural_count = sum(unit.speed <= result.config.speed_target + 1e-9 for unit in result.placements
                        if unit.rendered_duration_is_measured)
    natural_fraction = natural_count / len(observed) if observed else None
    manual = [{"cue_ids": list(unit.cue_ids), "text": unit.text, "reason": unit.manual_reason,
               "raw_duration": unit.raw_duration, "expected_duration": unit.expected_duration,
               "measured_duration": unit.measured_duration, "rescue_steps": list(unit.rescue_steps)}
              for unit in result.manual_review]
    return {"schema_version": 1, "config": result.config.to_dict(),
            "config_fingerprint": result.config.fingerprint(), "source_cue_count": len(result.cues),
            "unit_count": len(result.placements), "overflow_before": result.overflow_before,
            "overflow_after": result.overflow_after, "manual_cue_count": audit.manual_count,
            "manual_fraction": audit.manual_fraction, "rescued_by_step": dict(sorted(rescued.items())),
            "max_speed": result.config.speed_cap, "speed_soft_max": result.config.speed_soft_max,
            "max_speed_actual": max(observed) if observed else None,
            "p95_speed_actual": percentile(observed, .95),
            "max_speed_planned": max(planned) if planned else None,
            "p95_speed_planned": percentile(planned, .95),
            "speed_measurement_count": len(observed), "speed_measurement_total": len(result.placements),
            "speed_measurement_complete": len(observed) == len(result.placements),
            "natural_speed_fraction": natural_fraction,
            "natural_speed_requirement_passed": (natural_fraction is not None and
                len(observed) == len(result.placements) and natural_fraction >= result.config.natural_speed_fraction),
            "video_duration": result.video_duration, "audio_duration": result.audio_duration,
            "cuts": cuts, "rounds": [asdict(round_log) for round_log in result.rounds],
            "manual_review": manual, "validation": audit.to_dict(),
            "stage_times": dict(stage_times or {}), "units": [asdict(unit) for unit in result.placements]}


def report_markdown(report: Mapping) -> str:
    """Compact readable companion to the machine-readable JSON report."""
    actual_max = report.get("max_speed_actual")
    actual_p95 = report.get("p95_speed_actual")
    lines = ["# Pacing report", "",
             f"Export validation: {'PASS' if report['validation']['exportable'] else 'BLOCKED'}", "",
             f"Source cues: {report['source_cue_count']}; spoken units: {report['unit_count']}.",
             f"Overflows before: {report['overflow_before']}; unresolved after: {report['overflow_after']}.",
             f"Configured cap: {report['max_speed']:.3f}x; soft maximum: {report['speed_soft_max']:.3f}x.",
             "Measured rendered max/p95 speed: " + (
                 f"{actual_max:.3f}x / {actual_p95:.3f}x." if actual_max is not None else "not measured."),
             f"Measured rendered clips: {report['speed_measurement_count']}/{report['speed_measurement_total']}.", "",
             "## Rescue steps", ""]
    lines.extend(f"- {step}: {count}" for step, count in report['rescued_by_step'].items())
    if not report['rescued_by_step']:
        lines.append("No rescue was needed or completed.")
    lines.extend(["", "## Validation", ""])
    lines.extend(f"- {issue['invariant']} {issue['cue_ids']}: {issue['message']}"
                 for issue in report['validation']['violations'])
    if not report['validation']['violations']:
        lines.append("All recorded invariant checks passed.")
    lines.extend(["", "## Manual review", ""])
    lines.extend(f"- Cues {unit['cue_ids']}: {unit['reason']}" for unit in report['manual_review'])
    if not report['manual_review']:
        lines.append("None.")
    if report.get('stage_times'):
        lines.extend(["", "## Stage durations (seconds)", ""])
        lines.extend(f"- {stage}: {seconds:.3f}s" for stage,seconds in report['stage_times'].items())
    if report.get('batch_rescue'):
        lines.extend(["", "## Measured batch rescue", ""])
        lines.extend(f"- {step}: {count}" for step,count in report['batch_rescue'].items())
        lines.append(f"Rewrite rounds used: {report.get('batch_rewrite_rounds',0)}.")
    lines.extend(["", "## Configuration used", "", "```json",
                  json.dumps(report['config'], ensure_ascii=False, sort_keys=True, indent=2), "```", ""])
    return "\n".join(lines)


def write_report(result: PlanResult, path: str | Path, *, stage_times: Mapping[str, float] | None = None) -> tuple[Path, Path]:
    base = Path(path)
    json_path = base if base.suffix.lower() == ".json" else base.with_suffix(".json")
    markdown_path = json_path.with_suffix(".md")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    report = build_report(result, stage_times=stage_times)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    markdown_path.write_text(report_markdown(report), encoding="utf-8")
    return json_path, markdown_path
