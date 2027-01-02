#!/usr/bin/env python3
"""Tests for hardware readiness, CiA 402 validation, sensors, and safety boundaries."""
from __future__ import annotations

import csv
import math
import tempfile
import unittest
from pathlib import Path

from valtoryn_drive import canopen as co
from valtoryn_drive.eds import DriveEds
from valtoryn_drive.master import PhysicalCiA402Drive, discover_can_nodes
from valtoryn_drive.virtual_bus import VirtualCanBus
from valtoryn_drive.virtual_drive import DriveConfig, VirtualCiA402Drive
from valtoryn_facility.fault_detector import (
    SAFETY_CRITICAL_FAULT_CATEGORIES,
    FaultCategory,
    FaultDetector,
    FaultSeverity,
)
from valtoryn_facility.hardware_hal import (
    ExecutionMode,
    RobotHardwareAdapter,
    RobotHardwareConfig,
)
from valtoryn_facility.sensor_validation import (
    SensorStreamConfig,
    default_sensor_configs,
    evaluate_imu_samples,
    validate_sensor_sample,
)
from valtoryn_lifecycle.lifecycle_supervisor import (
    LifecycleState,
    LifecycleSupervisor,
    MockLifecycleClient,
)
from valtoryn_tooling.benchmark_hardware_readiness import run_benchmarks
from valtoryn_tooling.evaluate_imu import evaluate_imu_file
from valtoryn_tooling.run_acceptance_checks import run_acceptance_suite


class CiA402StateMachineTests(unittest.TestCase):
    def test_decode_fault_reaction_active_vs_fault(self) -> None:
        self.assertIs(co.decode_statusword(0x000F), co.CiA402State.FAULT_REACTION_ACTIVE)
        self.assertIs(co.decode_statusword(0x0008), co.CiA402State.FAULT)
        self.assertIs(co.decode_statusword(0x0040), co.CiA402State.SWITCH_ON_DISABLED)
        self.assertIs(co.decode_statusword(0x0021), co.CiA402State.READY_TO_SWITCH_ON)
        self.assertIs(co.decode_statusword(0x0023), co.CiA402State.SWITCHED_ON)
        self.assertIs(co.decode_statusword(0x0027), co.CiA402State.OPERATION_ENABLED)
        self.assertIs(co.decode_statusword(0x0007), co.CiA402State.QUICK_STOP_ACTIVE)

    def test_valid_and_invalid_transitions(self) -> None:
        self.assertTrue(
            co.is_valid_cia402_transition(
                co.CiA402State.SWITCH_ON_DISABLED, co.CiA402State.READY_TO_SWITCH_ON
            )
        )
        self.assertFalse(
            co.is_valid_cia402_transition(
                co.CiA402State.SWITCH_ON_DISABLED, co.CiA402State.OPERATION_ENABLED
            )
        )
        self.assertIs(
            co.evaluate_controlword_transition(co.CiA402State.SWITCH_ON_DISABLED, co.CW_SHUTDOWN),
            co.CiA402State.READY_TO_SWITCH_ON,
        )
        self.assertIsNone(
            co.evaluate_controlword_transition(
                co.CiA402State.SWITCH_ON_DISABLED, co.CW_ENABLE_OPERATION
            )
        )
        self.assertIsNone(
            co.evaluate_controlword_transition(
                co.CiA402State.FAULT, co.CW_FAULT_RESET, fault_reset_edge=False
            )
        )
        self.assertIs(
            co.evaluate_controlword_transition(
                co.CiA402State.FAULT, co.CW_FAULT_RESET, fault_reset_edge=True
            ),
            co.CiA402State.SWITCH_ON_DISABLED,
        )

    def test_strict_virtual_drive_and_emcy_reset(self) -> None:
        bus = VirtualCanBus("strict-cia402", log=True)
        slave = VirtualCiA402Drive(
            bus,
            DriveConfig(node_id=2, name="wheel_left", max_velocity=10.0, strict_transitions=True),
        )
        master = PhysicalCiA402Drive(bus, DriveEds(node_id=2, name="wheel_left", max_velocity=10.0))

        # Invalid skip rejected
        master.send_controlword(co.CW_ENABLE_OPERATION)
        self.assertIs(slave.state, co.CiA402State.SWITCH_ON_DISABLED)
        self.assertGreaterEqual(slave.rejected_transitions, 1)

        # Valid sequence succeeds
        for cw in (co.CW_SHUTDOWN, co.CW_SWITCH_ON, co.CW_ENABLE_OPERATION):
            master.send_controlword(cw)
            slave.tick(0.01)
        self.assertIs(slave.state, co.CiA402State.OPERATION_ENABLED)
        self.assertTrue(master.pdo_ok(max_age_s=1.0))

        # Fault reaction active -> fault -> edge-triggered reset emits EMCY reset 0x0000
        slave.inject_fault(0x7500, via_reaction=True)
        slave.tick(0.01)
        self.assertIs(master.state, co.CiA402State.FAULT_REACTION_ACTIVE)
        master.send_controlword(co.CW_FAULT_RESET)
        self.assertIs(slave.state, co.CiA402State.FAULT_REACTION_ACTIVE)

        slave.complete_fault_reaction()
        slave.tick(0.01)
        self.assertIs(master.state, co.CiA402State.FAULT)
        self.assertGreaterEqual(master.emcy_count, 1)
        self.assertEqual(master.last_emcy_code, 0x7500)

        master.send_controlword(0x0000)
        master.send_controlword(co.CW_FAULT_RESET)
        slave.tick(0.01)
        self.assertIs(slave.state, co.CiA402State.SWITCH_ON_DISABLED)
        self.assertEqual(master.last_emcy_code, 0x0000)

        diag = master.diagnostics()
        self.assertEqual(diag["node_id"], 2)
        self.assertIn("pdo_ok", diag)
        bus.close()

    def test_discover_can_nodes_on_virtual_bus(self) -> None:
        bus = VirtualCanBus("discover-test")
        VirtualCiA402Drive(bus, DriveConfig(node_id=2, name="left", vendor_id=0x1111, product_code=0x0002))
        VirtualCiA402Drive(bus, DriveConfig(node_id=3, name="right", vendor_id=0x1111, product_code=0x0003))
        found = discover_can_nodes(bus, node_ids=(1, 2, 3, 4), timeout=0.02)
        self.assertEqual([n["node_id"] for n in found], [2, 3])
        self.assertEqual(found[0]["product_code"], 0x0002)
        self.assertEqual(found[1]["product_code"], 0x0003)
        bus.close()

    def test_master_bounded_reconnect_fails_cleanly_without_slave(self) -> None:
        bus = VirtualCanBus("empty-bus")
        master = PhysicalCiA402Drive(
            bus,
            DriveEds(node_id=9, name="missing", max_velocity=5.0, heartbeat_timeout=0.02, sdo_timeout=0.01),
            control_period=0.005,
        )
        ok = master.reconnect(max_retries=2, retry_delay=0.0, step_timeout=0.03)
        self.assertFalse(ok)
        self.assertEqual(master.reconnect_attempts, 2)
        self.assertGreater(master.sdo_errors, 0)
        bus.close()


class SensorValidationTests(unittest.TestCase):
    def test_default_configs_valid(self) -> None:
        for cfg in default_sensor_configs().values():
            self.assertEqual(cfg.validate(), [])

    def test_invalid_config_rejected(self) -> None:
        bad = SensorStreamConfig("", "imu", "imu/data", "", expected_hz=-1.0, hz_tolerance_ratio=2.0, max_age_s=0.0)
        issues = bad.validate()
        self.assertGreaterEqual(len(issues), 5)

    def test_validate_sensor_sample_flags_errors(self) -> None:
        cfg = default_sensor_configs()["imu"]
        bad = validate_sensor_sample(
            {"timestamp": 1.0, "frame_id": "wrong", "ax": math.nan, "ay": 0.0, "az": 9.81, "gx": 0.0, "gy": 0.0},
            cfg,
            now=2.0,
            previous_timestamp=1.5,
        )
        self.assertFalse(bad.valid)
        self.assertTrue(bad.stale)
        joined = " ".join(bad.issues)
        self.assertIn("non_monotonic_timestamp", joined)
        self.assertIn("frame_id_mismatch", joined)
        self.assertIn("missing_field(gz)", joined)
        self.assertIn("non_finite_field(ax)", joined)

    def test_evaluate_imu_samples_and_cli_helper(self) -> None:
        rows = [
            {
                "t": i * 0.01,
                "ax": 0.02 + 0.001 * i,
                "ay": -0.01,
                "az": 9.81,
                "gx": 0.0,
                "gy": 0.0,
                "gz": 0.002,
                "frame_id": "imu_link",
            }
            for i in range(40)
        ]
        res = evaluate_imu_samples(rows, expected_hz=100.0, expected_frame_id="imu_link")
        self.assertTrue(res.frequency_ok)
        self.assertEqual(res.non_monotonic_timestamps, 0)
        self.assertAlmostEqual(res.channels["az"].mean, 9.81, places=5)
        self.assertGreater(res.channels["ax"].drift_rate_per_s, 0.05)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "imu.csv"
            with p.open("w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
            report = evaluate_imu_file(p, expected_hz=100.0, frame_id="imu_link", source="simulated")
            self.assertFalse(report["physical_hardware_validated"])
            self.assertIn("ax", report["allan_summary"])


class SafetyAndRecoveryTests(unittest.TestCase):
    def test_safety_critical_fault_requires_authorization(self) -> None:
        det = FaultDetector()
        self.assertIn(FaultCategory.CAN_COMMUNICATION_FAILURE, SAFETY_CRITICAL_FAULT_CATEGORIES)
        det._record(
            "amr_1",
            FaultCategory.CAN_COMMUNICATION_FAILURE,
            FaultSeverity.CRITICAL,
            1.0,
            "ERROR",
            immediate=True,
            detail="bus_off",
        )
        self.assertIsNone(
            det.mark_recovered("amr_1", FaultCategory.CAN_COMMUNICATION_FAILURE, 2.0, authorized=False)
        )
        cleared = det.mark_recovered(
            "amr_1", FaultCategory.CAN_COMMUNICATION_FAILURE, 3.0, authorized=True
        )
        self.assertIsNotNone(cleared)

    def test_lifecycle_refresh_states_marks_unreachable_critical_error(self) -> None:
        client = MockLifecycleClient()
        sup = LifecycleSupervisor(system_id="amr_test", transport=client)
        sup.register_node("diff_drive_hw", tier=1, is_critical=True)
        self.assertTrue(sup.configure_all())
        self.assertTrue(sup.activate_all())
        client.inject_timeout("diff_drive_hw")
        actual = sup.refresh_states(timeout_sec=0.5)
        self.assertIs(actual["diff_drive_hw"], LifecycleState.UNKNOWN)
        self.assertIs(sup.nodes["diff_drive_hw"].state, LifecycleState.ERROR)

    def test_hal_safety_boundary_honest_and_never_blocks_estop(self) -> None:
        adapter = RobotHardwareAdapter(RobotHardwareConfig("amr_b", mode=ExecutionMode.SIMULATION))
        adapter.initialize(t=0.0)
        boundary = adapter.verify_safety_boundary(0.1)
        self.assertTrue(boundary["estop_never_blocked"])
        self.assertTrue(boundary["shutdown_never_blocked"])
        self.assertFalse(boundary["safe_for_unsupervised_motion"])


class AcceptanceAndBenchmarkTests(unittest.TestCase):
    def test_acceptance_suite_separates_virtual_and_physical(self) -> None:
        report = run_acceptance_suite(mode="virtual")
        self.assertTrue(report["all_virtual_passed"])
        self.assertFalse(report["physical_hardware_validated"])
        self.assertGreater(report["counts"]["passed_virtual"], 0)
        self.assertGreater(report["counts"]["requires_physical_hardware"], 0)

    def test_hardware_readiness_benchmark_runs_cleanly(self) -> None:
        report = run_benchmarks(samples=15)
        self.assertFalse(report["physical_hardware_validated"])
        self.assertEqual(report["evidence_level"], "virtual_can_and_software_only")
        self.assertIn("virtual_can_sdo_round_trip", report["metrics"])
        self.assertIn("sensor_sample_validation", report["metrics"])


if __name__ == "__main__":
    unittest.main()
