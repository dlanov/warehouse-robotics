#!/usr/bin/env python3
"""Repeatable hardware readiness benchmark (virtual CAN and software only).

Measures actual host timings for:
- Virtual CAN SDO round-trip latency
- Virtual CiA 402 enable/disable response time
- Virtual control-loop tick timing jitter
- Sensor validation throughput & data-age check latency
- Connection timeout + bounded fault-latch time
- Adapter startup readiness check latency

Never invents measurements or claims physical hardware performance.

Usage:
  python tools/benchmark_hardware_readiness.py --samples 100 --out generated/hw_bench.json
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from pathlib import Path

from valtoryn_drive import canopen as co
from valtoryn_drive.eds import DriveEds
from valtoryn_drive.master import PhysicalCiA402Drive
from valtoryn_drive.virtual_bus import VirtualCanBus
from valtoryn_drive.virtual_drive import DriveConfig, VirtualCiA402Drive
from valtoryn_facility.connection_manager import ConnectionConfig, ConnectionManager
from valtoryn_facility.hardware_hal import (
    ExecutionMode,
    RobotHardwareAdapter,
    RobotHardwareConfig,
    SensorKind,
    SensorReading,
)
from valtoryn_facility.sensor_validation import default_sensor_configs, validate_sensor_sample


def _summary(samples_ms: list[float]) -> dict[str, float]:
    ordered = sorted(samples_ms)
    n = len(ordered)
    def pct(p: float) -> float:
        idx = min(n - 1, max(0, int(round(p * (n - 1)))))
        return round(ordered[idx], 4)
    return {
        "count": n,
        "min_ms": round(ordered[0], 4),
        "p50_ms": pct(0.50),
        "p95_ms": pct(0.95),
        "p99_ms": pct(0.99),
        "max_ms": round(ordered[-1], 4),
        "mean_ms": round(statistics.fmean(ordered), 4),
    }


def run_benchmarks(samples: int = 100) -> dict[str, object]:
    n = max(10, int(samples))

    # 1. Virtual CAN SDO round-trip latency
    bus = VirtualCanBus("bench-can")
    slave = VirtualCiA402Drive(bus, DriveConfig(node_id=2, name="wheel_left", max_velocity=10.0))
    master = PhysicalCiA402Drive(bus, DriveEds(node_id=2, name="wheel_left", max_velocity=10.0))
    sdo_ms: list[float] = []
    for _ in range(n):
        t0 = time.perf_counter()
        master.read_sdo(co.OD_STATUSWORD, 0, timeout=0.2)
        sdo_ms.append((time.perf_counter() - t0) * 1000.0)

    # 2. Virtual drive control-tick timing
    tick_ms: list[float] = []
    for _ in range(n):
        t0 = time.perf_counter()
        slave.tick(0.01)
        tick_ms.append((time.perf_counter() - t0) * 1000.0)

    # 3. Virtual drive enable/disable sequence timing (simplified quick sequence)
    enable_ms: list[float] = []
    for _ in range(min(n, 25)):
        t0 = time.perf_counter()
        for cw in (co.CW_SHUTDOWN, co.CW_SWITCH_ON, co.CW_ENABLE_OPERATION):
            master.send_controlword(cw)
            slave.tick(0.005)
        enable_ms.append((time.perf_counter() - t0) * 1000.0)
        master.disable()
        slave.tick(0.005)
    bus.close()

    # 4. Sensor validation throughput (IMU sample check)
    imu_cfg = default_sensor_configs()["imu"]
    sensor_ms: list[float] = []
    prev_t: float | None = None
    for i in range(n):
        ts = i * 0.01
        sample = {
            "timestamp": ts,
            "frame_id": "imu_link",
            "ax": 0.01,
            "ay": -0.01,
            "az": 9.81,
            "gx": 0.0,
            "gy": 0.0,
            "gz": 0.0,
        }
        t0 = time.perf_counter()
        validate_sensor_sample(sample, imu_cfg, now=ts + 0.005, previous_timestamp=prev_t)
        sensor_ms.append((time.perf_counter() - t0) * 1000.0)
        prev_t = ts

    # 5. Startup readiness check latency
    adapter = RobotHardwareAdapter(RobotHardwareConfig("bench-amr", mode=ExecutionMode.SIMULATION))
    adapter.initialize(t=0.0)
    adapter.sensors.register("lidar", SensorKind.LIDAR, max_age_s=1.0, required_for_motion=True)
    adapter.sensors.ingest(SensorReading("lidar", SensorKind.LIDAR, 0.0, {"ranges": [1.0, 2.0]}))
    startup_ms: list[float] = []
    for _ in range(n):
        t0 = time.perf_counter()
        adapter.startup_check(0.1)
        startup_ms.append((time.perf_counter() - t0) * 1000.0)

    # 6. Bounded connection recovery fault-latch overhead
    recovery_ms: list[float] = []
    for _ in range(min(n, 50)):
        t0 = time.perf_counter()
        conn = ConnectionManager("bench-link", ConnectionConfig(comm_timeout_s=0.5, max_retries=3, initial_backoff_s=0.05))
        conn.begin_connect(now=0.0)
        conn.mark_connected(now=0.0)
        conn.check_timeout(now=1.0)
        for k in range(4):
            conn.record_failure(f"err-{k}", now=1.0 + k * 0.1)
        recovery_ms.append((time.perf_counter() - t0) * 1000.0)

    return {
        "tool": "benchmark_hardware_readiness",
        "evidence_level": "virtual_can_and_software_only",
        "physical_hardware_validated": False,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "processor": platform.processor() or "unknown",
        },
        "sample_size": n,
        "metrics": {
            "virtual_can_sdo_round_trip": _summary(sdo_ms),
            "virtual_drive_tick": _summary(tick_ms),
            "virtual_drive_enable_sequence": _summary(enable_ms),
            "sensor_sample_validation": _summary(sensor_ms),
            "adapter_startup_readiness_check": _summary(startup_ms),
            "connection_timeout_and_fault_latch": _summary(recovery_ms),
        },
        "limitations": [
            "VirtualCanBus delivers frames synchronously in-process; real SocketCAN bus latency, arbitration, and interrupt jitter are NOT measured.",
            "No physical motor drive, IMU, LiDAR, BMS, or safety PLC timings are included.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run virtual-CAN/software hardware readiness benchmarks.")
    ap.add_argument("--samples", type=int, default=100)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    report = run_benchmarks(samples=args.samples)
    text = json.dumps(report, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
