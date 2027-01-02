#!/usr/bin/env python3
"""Structured robot acceptance test framework (virtual equivalents + physical defs).

Defines formal acceptance tests across motor response, CiA 402 drive states,
wheel odometry, IMU stability, localization, navigation, E-stop, comms loss,
battery monitoring, charging, payload handling, and obstacle detection.

Physical acceptance tests are NEVER marked passed without real hardware
evidence. They report ``requires_physical_hardware`` unless executed on real
equipment with recorded evidence.

Usage:
  python tools/run_acceptance_checks.py --mode virtual --out generated/acceptance_report.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from valtoryn_drive import canopen as co
from valtoryn_drive.eds import DriveEds
from valtoryn_drive.master import PhysicalCiA402Drive
from valtoryn_drive.virtual_bus import VirtualCanBus
from valtoryn_drive.virtual_drive import DriveConfig, VirtualCiA402Drive
from valtoryn_facility.connection_manager import ConnectionConfig, ConnectionManager, ConnectionState
from valtoryn_facility.hardware_hal import (
    CommandStatus,
    ExecutionMode,
    RobotCommand,
    RobotHardwareAdapter,
    RobotHardwareConfig,
    SafetyLimits,
    SensorKind,
    SensorReading,
)
from valtoryn_facility.sensor_validation import evaluate_imu_samples


@dataclass(frozen=True)
class AcceptanceTestResult:
    test_id: str
    objective: str
    preconditions: str
    required_hardware: str
    procedure: str
    expected_result: str
    actual_result: str
    status: str  # passed_virtual | failed_virtual | requires_physical_hardware
    evidence: str
    limitations: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def _run_virtual_drive_state_test() -> tuple[bool, str]:
    bus = VirtualCanBus("acc-drv", log=True)
    slave = VirtualCiA402Drive(
        bus,
        DriveConfig(node_id=2, name="wheel_left", max_velocity=10.0, strict_transitions=True),
    )
    master = PhysicalCiA402Drive(bus, DriveEds(node_id=2, name="wheel_left", max_velocity=10.0))
    # Invalid direct jump must be rejected in strict mode.
    master.send_controlword(co.CW_ENABLE_OPERATION)
    rejected = slave.state is co.CiA402State.SWITCH_ON_DISABLED and slave.rejected_transitions >= 1
    # Valid sequence enables operation.
    ok_enable = False
    for cw in (co.CW_SHUTDOWN, co.CW_SWITCH_ON, co.CW_ENABLE_OPERATION):
        master.send_controlword(cw)
        slave.tick(0.01)
    ok_enable = slave.state is co.CiA402State.OPERATION_ENABLED
    # Fault reaction active -> fault -> reset
    slave.inject_fault(0x7500, via_reaction=True)
    slave.tick(0.01)
    in_reaction = master.state is co.CiA402State.FAULT_REACTION_ACTIVE
    slave.complete_fault_reaction()
    slave.tick(0.01)
    in_fault = master.state is co.CiA402State.FAULT
    master.send_controlword(co.CW_FAULT_RESET)
    slave.tick(0.01)
    cleared = slave.state is co.CiA402State.SWITCH_ON_DISABLED
    bus.close()
    ok = rejected and ok_enable and in_reaction and in_fault and cleared
    return ok, (
        f"rejected_invalid={rejected}, enabled={ok_enable}, "
        f"fault_reaction={in_reaction}, fault={in_fault}, cleared={cleared}"
    )


def _run_virtual_motor_response_test() -> tuple[bool, str]:
    bus = VirtualCanBus("acc-mot")
    slave = VirtualCiA402Drive(
        bus,
        DriveConfig(node_id=2, name="wheel_left", max_velocity=10.0, velocity_tau=0.05),
    )
    master = PhysicalCiA402Drive(bus, DriveEds(node_id=2, name="wheel_left", max_velocity=10.0))
    for cw in (co.CW_SHUTDOWN, co.CW_SWITCH_ON, co.CW_ENABLE_OPERATION):
        master.send_controlword(cw)
    master.command_velocity(4.0)
    for _ in range(30):
        slave.tick(0.02)
    reached = abs(slave._velocity - 4.0) < 0.2
    master.send_controlword(co.CW_QUICK_STOP)
    for _ in range(30):
        slave.tick(0.02)
    stopped = abs(slave._velocity) < 0.2
    bus.close()
    return reached and stopped, f"reached_4rad_s={reached}, quick_stopped={stopped}"


def _run_virtual_imu_stability_test() -> tuple[bool, str]:
    # Deterministic synthetic fixture strictly for software pipeline verification.
    samples = [
        {"t": i * 0.01, "ax": 0.0, "ay": 0.0, "az": 9.81, "gx": 0.0, "gy": 0.0, "gz": 0.0, "frame_id": "imu_link"}
        for i in range(50)
    ]
    res = evaluate_imu_samples(samples, expected_hz=100.0, expected_frame_id="imu_link")
    ok = res.frequency_ok and res.non_monotonic_timestamps == 0 and res.frame_mismatches == 0
    return ok, f"actual_hz={res.actual_hz:.1f}, valid={res.valid_samples}/{res.sample_count}"


def _run_virtual_estop_test() -> tuple[bool, str]:
    adapter = RobotHardwareAdapter(RobotHardwareConfig("acc-amr-01", mode=ExecutionMode.SIMULATION))
    adapter.initialize(t=0.0)
    adapter.set_estop(True, t=0.1)
    blocked = adapter.execute_command(
        RobotCommand("m1", "acc-amr-01", "MOVE", 0.2, {"linear_mps": 0.3}), now=0.2
    )
    denied_clear = not adapter.clear_estop(operator_confirmed=False, t=0.3)
    boundary = adapter.verify_safety_boundary(0.3)
    ok = (
        blocked.status is CommandStatus.REJECTED_SAFETY
        and denied_clear
        and boundary["estop_never_blocked"]
        and not boundary["safe_for_unsupervised_motion"]
    )
    return ok, f"move_blocked={blocked.status.value}, denied_unconfirmed_clear={denied_clear}"


def _run_virtual_comms_recovery_test() -> tuple[bool, str]:
    conn = ConnectionManager("acc-link", ConnectionConfig(comm_timeout_s=0.5, max_retries=2, initial_backoff_s=0.05))
    conn.begin_connect(now=0.0)
    conn.mark_connected(now=0.0)
    timed_out = conn.check_timeout(now=1.0)
    conn.record_failure("loss-1", now=1.0)
    conn.record_failure("loss-2", now=1.2)
    faulted = conn.record_failure("loss-3", now=1.5) is ConnectionState.FAULTED
    ok = timed_out and faulted
    return ok, f"timed_out={timed_out}, bounded_fault_latch={faulted}"


def _run_virtual_battery_test() -> tuple[bool, str]:
    adapter = RobotHardwareAdapter(
        RobotHardwareConfig(
            "acc-bat-01",
            mode=ExecutionMode.SIMULATION,
            limits=SafetyLimits(min_battery_soc=0.25),
        )
    )
    adapter.initialize(t=0.0)
    adapter.battery_soc = 0.15
    adapter.sensors.register("lidar", SensorKind.LIDAR, required_for_motion=True)
    adapter.sensors.ingest(SensorReading("lidar", SensorKind.LIDAR, 0.0, {"ranges": [1.0, 2.0]}))
    res = adapter.execute_command(RobotCommand("n1", "acc-bat-01", "NAVIGATE", 0.1, {"goal_node": "A"}), now=0.1)
    ok = res.status is CommandStatus.REJECTED_SAFETY and "battery_below_limit" in res.detail
    return ok, f"low_soc_rejected={ok}, detail={res.detail}"


def run_acceptance_suite(mode: str = "virtual") -> dict[str, object]:
    results: list[AcceptanceTestResult] = []
    run_virtual = mode in ("virtual", "all")

    def add_virtual(
        test_id: str,
        objective: str,
        preconditions: str,
        required_hardware: str,
        procedure: str,
        expected_result: str,
        fn,
        limitations: str,
    ) -> None:
        if run_virtual:
            ok, detail = fn()
            status = "passed_virtual" if ok else "failed_virtual"
            evidence = "automated_virtual_run"
        else:
            detail = "not_executed"
            status = "requires_physical_hardware"
            evidence = "none"
        results.append(
            AcceptanceTestResult(
                test_id=test_id,
                objective=objective,
                preconditions=preconditions,
                required_hardware=required_hardware,
                procedure=procedure,
                expected_result=expected_result,
                actual_result=detail,
                status=status,
                evidence=evidence,
                limitations=limitations,
            )
        )

    def add_physical_only(
        test_id: str,
        objective: str,
        preconditions: str,
        required_hardware: str,
        procedure: str,
        expected_result: str,
        limitations: str,
    ) -> None:
        results.append(
            AcceptanceTestResult(
                test_id=test_id,
                objective=objective,
                preconditions=preconditions,
                required_hardware=required_hardware,
                procedure=procedure,
                expected_result=expected_result,
                actual_result="not_executed_physical_hardware_unavailable",
                status="requires_physical_hardware",
                evidence="none",
                limitations=limitations,
            )
        )

    add_virtual(
        "AT-DRV-01",
        "Validate CiA 402 state transitions including FAULT_REACTION_ACTIVE and strict rejection.",
        "Virtual CAN bus or real drive with verified EDS.",
        "None for virtual; real CiA 402 drive + SocketCAN adapter for physical.",
        "Attempt invalid jump, run shutdown->switch_on->enable, inject reaction fault, complete fault, reset.",
        "Invalid transition rejected; valid sequence reaches OPERATION_ENABLED; fault clears only on bit-7 edge.",
        _run_virtual_drive_state_test,
        "Virtual drive model does not prove physical drive timing or power-stage behavior.",
    )
    add_virtual(
        "AT-MOT-01",
        "Verify velocity step response and quick-stop deceleration.",
        "Drive enabled with wheels lifted on physical hardware.",
        "None for virtual; real motor + drive + lifted chassis for physical.",
        "Command 4.0 rad/s, verify convergence, assert quick stop, verify return to near zero.",
        "Target reached within tolerance and stopped cleanly on quick stop.",
        _run_virtual_motor_response_test,
        "First-order lag model only; no load torque, inertia, or thermal behavior.",
    )
    add_virtual(
        "AT-IMU-01",
        "Verify IMU stream timestamp monotonicity, frame_id, and rate compliance.",
        "Recorded or live IMU stream.",
        "None for virtual; physical IMU mounted on chassis for physical.",
        "Run sensor_validation.evaluate_imu_samples against logged IMU stream.",
        "Rate within tolerance, zero non-monotonic timestamps, zero frame mismatches.",
        _run_virtual_imu_stability_test,
        "Synthetic fixture only checks software evaluator; real Allan variance requires hardware log.",
    )
    add_virtual(
        "AT-EST-01",
        "Verify emergency-stop command rejection and confirmed reset interlock.",
        "Robot adapter initialized.",
        "Independent hardwired dual-channel E-stop + STO for physical.",
        "Assert E-stop, attempt MOVE, attempt unconfirmed clear, inspect safety boundary.",
        "MOVE rejected; unconfirmed clear denied; unsupervised motion remains False.",
        _run_virtual_estop_test,
        "Software interlock is not a certified safety function.",
    )
    add_virtual(
        "AT-COM-01",
        "Verify communication timeout detection and bounded retry fault latching.",
        "Active link managed by ConnectionManager.",
        "CAN adapter / network link for physical.",
        "Advance clock past comm_timeout_s, record failures past max_retries.",
        "Degrades on timeout and latches FAULTED after retry budget is exhausted.",
        _run_virtual_comms_recovery_test,
        "Simulated monotonic clock only.",
    )
    add_virtual(
        "AT-BAT-01",
        "Verify low-battery state blocks navigation commands.",
        "Battery SoC below configured min_soc.",
        "Real BMS telemetry for physical.",
        "Set SoC below min_soc and submit NAVIGATE command.",
        "NAVIGATE rejected with battery_below_limit.",
        _run_virtual_battery_test,
        "Physical BMS voltage/SoC curve not validated.",
    )

    add_physical_only(
        "AT-ODO-01",
        "Measure physical wheel odometry accuracy (UMBmark).",
        "Calibrated wheel radius/track, flat test floor.",
        "Assembled AMR + ground-truth measurement tape/motion capture.",
        "Run tools/umbmark.py procedure clockwise and counter-clockwise squares.",
        "Residual drift within site-pilot tolerance.",
        "Requires physical AMR and measured floor run.",
    )
    add_physical_only(
        "AT-LOC-01",
        "Verify AMCL localization accuracy against surveyed ground truth.",
        "Mapped test zone, calibrated LiDAR and odometry.",
        "Assembled AMR + 2D LiDAR + ground-truth reference.",
        "Execute multi-waypoint loop and compare pose error against ground truth.",
        "Position/heading error within E3 threshold protocol.",
        "Requires physical robot and surveyed reference points.",
    )
    add_physical_only(
        "AT-NAV-01",
        "Verify autonomous navigation response and stopping accuracy.",
        "Closed test area cleared of personnel.",
        "Assembled AMR + Nav2 + safety scanner + hardwired E-stop.",
        "Run goal sequence with measured arrival error and cycle time.",
        "Repeatable arrival within configured xy/yaw tolerances.",
        "Requires physical robot in closed test area.",
    )
    add_physical_only(
        "AT-CHG-01",
        "Verify physical battery charging handshake and thermal limits.",
        "Verified BMS and compatible charger.",
        "Physical battery pack, BMS, charger, docking station.",
        "Dock, verify charge current taper, fault cutoff, and undock interlock.",
        "Safe charge cycle with no over-voltage or over-temperature event.",
        "Requires physical battery/charger hardware.",
    )
    add_physical_only(
        "AT-PLD-01",
        "Verify rated payload stability, braking, and center-of-mass limits.",
        "Empty-chassis validation complete.",
        "Assembled AMR + calibrated test masses.",
        "Execute motion and stop tests at 0%, 50%, 100% rated payload.",
        "No tip, wheel slip, or over-current trip; braking distance within spec.",
        "Requires physical chassis and test masses.",
    )
    add_physical_only(
        "AT-OBS-01",
        "Verify protective field and obstacle detection stopping distance.",
        "Safety-rated laser scanner configured and verified.",
        "Physical AMR + certified safety scanner + standard test target.",
        "Place test target in approach path at nominal and max speed.",
        "Robot enters safe stop before contact with margin.",
        "Requires certified safety scanner and physical test track.",
    )

    counts = {
        k: sum(1 for r in results if r.status == k)
        for k in ("passed_virtual", "failed_virtual", "requires_physical_hardware")
    }
    return {
        "tool": "run_acceptance_checks",
        "generated_at_epoch_s": round(time.time(), 3),
        "evidence_level": "virtual_only",
        "physical_hardware_validated": False,
        "counts": counts,
        "all_virtual_passed": counts["failed_virtual"] == 0,
        "tests": [r.to_dict() for r in results],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run structured robot acceptance checks.")
    ap.add_argument("--mode", default="virtual", choices=("virtual", "all"))
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    report = run_acceptance_suite(mode=args.mode)
    text = json.dumps(report, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0 if report["all_virtual_passed"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
