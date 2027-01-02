#!/usr/bin/env python3
"""Evaluate IMU log quality (bias, drift, noise, frequency, gaps, Allan deviation).

Reuses ``tools/allan_variance.py`` for overlapping Allan deviation and
``valtoryn_facility.sensor_validation`` for stream checks. Never fabricates
sensor measurements; callers explicitly label provenance via ``--source``.

Usage:
  python tools/evaluate_imu.py imu_log.csv --expected-hz 100 --frame-id imu_link --out report.json
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

from valtoryn_facility.sensor_validation import IMU_CHANNELS, evaluate_imu_samples
from valtoryn_tooling.allan_variance import allan_deviation, check_uniform, noise_parameters


def _load_rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        rows = json.loads(text)
        if not isinstance(rows, list):
            raise ValueError("JSON input must be a list of sample objects")
        return [{str(k).strip().lower(): v for k, v in r.items()} for r in rows]
    rows_csv = list(csv.DictReader(text.splitlines()))
    parsed: list[dict[str, Any]] = []
    for row in rows_csv:
        norm: dict[str, Any] = {}
        for k, v in row.items():
            key = str(k).strip().lower()
            if key in ("frame_id",):
                norm[key] = v
            else:
                try:
                    norm[key] = float(v) if v not in (None, "") else None
                except (TypeError, ValueError):
                    norm[key] = v
        parsed.append(norm)
    return parsed


def evaluate_imu_file(
    path: Path,
    *,
    expected_hz: float = 100.0,
    hz_tolerance_ratio: float = 0.20,
    frame_id: str | None = None,
    source: str = "unverified_log",
) -> dict[str, Any]:
    rows = _load_rows(path)
    stream = evaluate_imu_samples(
        rows,
        expected_hz=expected_hz,
        hz_tolerance_ratio=hz_tolerance_ratio,
        expected_frame_id=frame_id,
    )

    allan: dict[str, Any] = {}
    allan_error: str | None = None
    try:
        ts = [
            float(r["timestamp"] if "timestamp" in r else r["t"])
            for r in rows
            if ("timestamp" in r or "t" in r)
        ]
        dt = check_uniform(ts)
        for ch in IMU_CHANNELS:
            vals = [float(r[ch]) for r in rows if ch in r and isinstance(r[ch], (int, float))]
            if len(vals) >= 16:
                mean = sum(vals) / len(vals)
                centred = [v - mean for v in vals]
                curve = allan_deviation(centred, dt)
                allan[ch] = {
                    "curve_points": len(curve),
                    **noise_parameters(curve),
                }
    except (TypeError, ValueError) as exc:
        allan_error = str(exc)

    return {
        "tool": "evaluate_imu",
        "source": source,
        "physical_hardware_validated": False,
        "input": str(path),
        "stream_quality": stream.to_dict(),
        "allan_summary": allan,
        "allan_error": allan_error,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate IMU log quality and Allan summary.")
    ap.add_argument("input", type=Path, help="CSV or JSON IMU sample log")
    ap.add_argument("--expected-hz", type=float, default=100.0)
    ap.add_argument("--hz-tolerance", type=float, default=0.20)
    ap.add_argument("--frame-id", default=None)
    ap.add_argument(
        "--source",
        default="unverified_log",
        choices=("simulated", "bench_unverified", "unverified_log"),
    )
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    try:
        report = evaluate_imu_file(
            args.input,
            expected_hz=args.expected_hz,
            hz_tolerance_ratio=args.hz_tolerance,
            frame_id=args.frame_id,
            source=args.source,
        )
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: {exc}") from exc

    text = json.dumps(report, indent=2, allow_nan=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
