"""Reusable sensor stream validation and IMU evaluation utilities.

Covers configuration checks, coordinate-frame validation, timestamp
monotonicity and jitter, message-frequency verification, stale-data and
missing-measurement detection, and IMU bias/drift/noise characterization.

NOTE: This module evaluates logged or live samples; it never fabricates
sensor measurements. Evidence level depends on the source of the samples.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence

IMU_CHANNELS: tuple[str, ...] = ("ax", "ay", "az", "gx", "gy", "gz")


@dataclass(frozen=True)
class SensorStreamConfig:
    """Validation rules for a single ROS 2 / HAL sensor stream."""

    name: str
    kind: str  # imu | lidar | encoder | camera | odometry | battery
    topic: str
    frame_id: str
    expected_hz: float
    hz_tolerance_ratio: float = 0.20
    max_age_s: float = 0.5
    required_fields: tuple[str, ...] = ()

    def validate(self) -> list[str]:
        issues: list[str] = []
        if not self.name.strip():
            issues.append("sensor name must be non-empty")
        if not self.topic.startswith("/"):
            issues.append(f"sensor {self.name!r}: topic {self.topic!r} must start with '/'")
        if not self.frame_id.strip():
            issues.append(f"sensor {self.name!r}: frame_id must be non-empty")
        if not math.isfinite(self.expected_hz) or self.expected_hz <= 0.0:
            issues.append(f"sensor {self.name!r}: expected_hz must be finite and > 0")
        if not math.isfinite(self.hz_tolerance_ratio) or not (0.0 < self.hz_tolerance_ratio < 1.0):
            issues.append(f"sensor {self.name!r}: hz_tolerance_ratio must be in (0, 1)")
        if not math.isfinite(self.max_age_s) or self.max_age_s <= 0.0:
            issues.append(f"sensor {self.name!r}: max_age_s must be finite and > 0")
        return issues


@dataclass(frozen=True)
class SensorSampleCheck:
    """Outcome of validating a single sensor measurement."""

    valid: bool
    stale: bool
    age_s: float | None
    issues: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _all_nested_finite(value: Any) -> bool:
    if value is None or isinstance(value, (bool, str)):
        return True
    if isinstance(value, (int, float)):
        return math.isfinite(float(value))
    if isinstance(value, Mapping):
        return all(_all_nested_finite(v) for v in value.values())
    if isinstance(value, Sequence):
        return all(_all_nested_finite(v) for v in value)
    return True


def validate_sensor_sample(
    sample: Mapping[str, Any],
    config: SensorStreamConfig,
    *,
    now: float | None = None,
    previous_timestamp: float | None = None,
) -> SensorSampleCheck:
    """Validate one sample against frame, timestamp, freshness, and field rules."""
    issues: list[str] = []
    ts_raw = sample.get("timestamp", sample.get("t"))
    ts = float(ts_raw) if _is_finite_number(ts_raw) else None
    if ts is None:
        issues.append("missing_or_non_finite_timestamp")
    elif previous_timestamp is not None and math.isfinite(previous_timestamp):
        if ts <= previous_timestamp:
            issues.append(f"non_monotonic_timestamp({ts}<={previous_timestamp})")

    frame_id = sample.get("frame_id")
    if frame_id is not None and str(frame_id) != config.frame_id:
        issues.append(f"frame_id_mismatch(expected={config.frame_id!r},got={frame_id!r})")

    for key in config.required_fields:
        if key not in sample or sample[key] is None:
            issues.append(f"missing_field({key})")
        elif not _all_nested_finite(sample[key]):
            issues.append(f"non_finite_field({key})")

    if not config.required_fields and not _all_nested_finite(sample):
        issues.append("non_finite_sample_value")

    age_s: float | None = None
    stale = False
    if now is not None and ts is not None and math.isfinite(now):
        age_s = float(now) - ts
        if age_s > config.max_age_s or age_s < -config.max_age_s:
            stale = True
            issues.append(f"stale_sample(age={age_s:.4f}s,max={config.max_age_s:.4f}s)")

    return SensorSampleCheck(
        valid=not issues,
        stale=stale,
        age_s=age_s,
        issues=tuple(issues),
    )


@dataclass(frozen=True)
class ImuChannelStats:
    """Bias, drift, and noise characterization for one IMU channel."""

    channel: str
    count: int
    mean: float
    std_dev: float
    rms: float
    min_value: float
    max_value: float
    drift_rate_per_s: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ImuEvaluationResult:
    """Complete IMU stream quality evaluation (excluding Allan curve)."""

    sample_count: int
    valid_samples: int
    missing_measurements: int
    non_monotonic_timestamps: int
    frame_mismatches: int
    duration_s: float
    mean_dt_s: float
    actual_hz: float
    expected_hz: float
    frequency_ok: bool
    max_jitter_s: float
    gap_count: int
    estimated_dropped_samples: int
    channels: dict[str, ImuChannelStats]
    issues: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["channels"] = {k: v.to_dict() for k, v in self.channels.items()}
        return d


def _channel_stats(name: str, ts: list[float], vals: list[float]) -> ImuChannelStats:
    n = len(vals)
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / n
    rms = math.sqrt(sum(v * v for v in vals) / n)
    # Linear regression slope (drift rate per second)
    t_mean = sum(ts) / n
    denom = sum((t - t_mean) ** 2 for t in ts)
    slope = (
        sum((t - t_mean) * (v - mean) for t, v in zip(ts, vals)) / denom
        if denom > 0.0
        else 0.0
    )
    return ImuChannelStats(
        channel=name,
        count=n,
        mean=mean,
        std_dev=math.sqrt(max(var, 0.0)),
        rms=rms,
        min_value=min(vals),
        max_value=max(vals),
        drift_rate_per_s=slope,
    )


def evaluate_imu_samples(
    samples: Sequence[Mapping[str, Any]],
    *,
    expected_hz: float = 100.0,
    hz_tolerance_ratio: float = 0.20,
    expected_frame_id: str | None = None,
    channels: Sequence[str] = IMU_CHANNELS,
) -> ImuEvaluationResult:
    """Evaluate IMU sample quality: timestamps, frequency, gaps, bias, and noise."""
    if not samples:
        return ImuEvaluationResult(
            sample_count=0,
            valid_samples=0,
            missing_measurements=0,
            non_monotonic_timestamps=0,
            frame_mismatches=0,
            duration_s=0.0,
            mean_dt_s=0.0,
            actual_hz=0.0,
            expected_hz=expected_hz,
            frequency_ok=False,
            max_jitter_s=0.0,
            gap_count=0,
            estimated_dropped_samples=0,
            channels={},
            issues=("no_samples",),
        )

    issues: list[str] = []
    ts_all: list[float] = []
    ch_ts: dict[str, list[float]] = {c: [] for c in channels}
    ch_vals: dict[str, list[float]] = {c: [] for c in channels}
    non_monotonic = 0
    frame_mismatches = 0
    missing = 0
    valid_samples = 0
    prev_t: float | None = None

    for idx, row in enumerate(samples):
        row_ok = True
        t_raw = row.get("timestamp", row.get("t"))
        if not _is_finite_number(t_raw):
            issues.append(f"row_{idx}_invalid_timestamp")
            missing += 1
            continue
        t = float(t_raw)
        if prev_t is not None and t <= prev_t:
            non_monotonic += 1
            row_ok = False
        prev_t = t
        ts_all.append(t)

        if expected_frame_id is not None and "frame_id" in row:
            if str(row["frame_id"]) != expected_frame_id:
                frame_mismatches += 1
                row_ok = False

        any_present = False
        for c in channels:
            if c not in row:
                continue
            any_present = True
            v_raw = row[c]
            if not _is_finite_number(v_raw):
                missing += 1
                row_ok = False
                continue
            ch_ts[c].append(t)
            ch_vals[c].append(float(v_raw))
        if not any_present:
            missing += 1
            row_ok = False
        if row_ok:
            valid_samples += 1

    dts = [b - a for a, b in zip(ts_all, ts_all[1:]) if b > a]
    duration = (ts_all[-1] - ts_all[0]) if len(ts_all) >= 2 and ts_all[-1] > ts_all[0] else 0.0
    mean_dt = (sum(dts) / len(dts)) if dts else 0.0
    actual_hz = (1.0 / mean_dt) if mean_dt > 0.0 else 0.0
    expected_dt = (1.0 / expected_hz) if expected_hz > 0.0 else 0.0
    max_jitter = max((abs(d - expected_dt) for d in dts), default=0.0)
    gap_threshold = expected_dt * 1.5 if expected_dt > 0.0 else float("inf")
    gap_count = sum(1 for d in dts if d > gap_threshold)
    dropped = sum(
        max(0, round(d / expected_dt) - 1) for d in dts if expected_dt > 0.0 and d > gap_threshold
    )

    low_hz = expected_hz * (1.0 - hz_tolerance_ratio)
    high_hz = expected_hz * (1.0 + hz_tolerance_ratio)
    freq_ok = (actual_hz > 0.0) and (low_hz <= actual_hz <= high_hz)
    if not freq_ok:
        issues.append(f"frequency_out_of_tolerance(actual={actual_hz:.2f}Hz,expected={expected_hz:.2f}Hz)")
    if non_monotonic:
        issues.append(f"non_monotonic_timestamps({non_monotonic})")
    if frame_mismatches:
        issues.append(f"frame_id_mismatches({frame_mismatches})")
    if missing:
        issues.append(f"missing_or_invalid_measurements({missing})")
    if gap_count:
        issues.append(f"timestamp_gaps({gap_count})")

    stats: dict[str, ImuChannelStats] = {}
    for c in channels:
        if ch_vals[c]:
            stats[c] = _channel_stats(c, ch_ts[c], ch_vals[c])

    return ImuEvaluationResult(
        sample_count=len(samples),
        valid_samples=valid_samples,
        missing_measurements=missing,
        non_monotonic_timestamps=non_monotonic,
        frame_mismatches=frame_mismatches,
        duration_s=duration,
        mean_dt_s=mean_dt,
        actual_hz=actual_hz,
        expected_hz=expected_hz,
        frequency_ok=freq_ok,
        max_jitter_s=max_jitter,
        gap_count=gap_count,
        estimated_dropped_samples=dropped,
        channels=stats,
        issues=tuple(issues),
    )


def default_sensor_configs() -> dict[str, SensorStreamConfig]:
    """Return canonical sensor stream validation contracts for ref-amr-diff-v1."""
    return {
        "imu": SensorStreamConfig(
            name="imu",
            kind="imu",
            topic="/imu/data",
            frame_id="imu_link",
            expected_hz=100.0,
            max_age_s=0.1,
            required_fields=("ax", "ay", "az", "gx", "gy", "gz"),
        ),
        "lidar": SensorStreamConfig(
            name="lidar",
            kind="lidar",
            topic="/scan",
            frame_id="laser_link",
            expected_hz=10.0,
            max_age_s=0.5,
            required_fields=("ranges",),
        ),
        "odometry": SensorStreamConfig(
            name="odometry",
            kind="odometry",
            topic="/diff_drive_controller/odom",
            frame_id="odom",
            expected_hz=50.0,
            max_age_s=0.25,
            required_fields=("x", "y", "yaw", "vx", "wz"),
        ),
        "battery": SensorStreamConfig(
            name="battery",
            kind="battery",
            topic="/battery_state",
            frame_id="base_link",
            expected_hz=1.0,
            max_age_s=5.0,
            required_fields=("voltage", "soc"),
        ),
    }
