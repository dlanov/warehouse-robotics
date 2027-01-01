#!/usr/bin/env python3
"""Unit tests for tools/run_fleet_sim.py: fleet, orders, evaluation and exit status.

Run: python -m unittest tests.test_run_fleet_sim -v
"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from valtoryn_facility.coordinator import OrderState
from valtoryn_facility.facility_model import load_facility
from valtoryn_tooling.run_fleet_sim import (
    build_fleet,
    build_orders,
    evaluate,
    main,
)

NOT_CONVERGED = "simulation did not reach a terminal state for every order"


def good_report() -> dict:
    """The fields ``evaluate`` reads, with the values a passing reference run produces."""
    return {
        "violations": [],
        "converged": True,
        "orders": [
            {"order_id": "move-1001", "state": "COMPLETED", "rejection_detail": ""},
            {"order_id": "move-1002", "state": "COMPLETED", "rejection_detail": ""},
            {
                "order_id": "transfer-2001",
                "state": "REJECTED",
                "rejection_detail": (
                    "amr_01: UNVERIFIED_CAPABILITY 'payload.pick_place' is declared only; "
                    "amr_02: MISSING_CAPABILITY 'payload.pick_place' not declared"
                ),
            },
        ],
    }


def order_in(report: dict, order_id: str) -> dict:
    return next(order for order in report["orders"] if order["order_id"] == order_id)


class BuildFleetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fleet = build_fleet()

    def test_robots_start_at_their_pick_stations_with_known_batteries(self) -> None:
        self.assertEqual(
            {
                key: (robot.robot_id, robot.at_node, robot.battery)
                for key, robot in self.fleet.items()
            },
            {
                "amr_01": ("amr_01", "pick_1", 0.92),
                "amr_02": ("amr_02", "pick_2", 0.88),
            },
        )

    def test_only_amr_01_declares_payload_and_it_is_unverified(self) -> None:
        self.assertEqual(
            {
                robot_id: {name: cap.verified for name, cap in robot.capabilities.items()}
                for robot_id, robot in self.fleet.items()
            },
            {
                "amr_01": {
                    "navigation.autonomous": True,
                    "traffic.route_following": True,
                    "payload.pick_place": False,
                },
                "amr_02": {
                    "navigation.autonomous": True,
                    "traffic.route_following": True,
                },
            },
        )

    def test_verified_capabilities_and_only_those_cite_evidence(self) -> None:
        for robot_id, robot in self.fleet.items():
            for name, capability in robot.capabilities.items():
                with self.subTest(robot=robot_id, capability=name):
                    self.assertEqual(capability.name, name)
                    self.assertEqual(bool(capability.verification_ref), capability.verified)


class BuildOrdersTests(unittest.TestCase):
    def setUp(self) -> None:
        self.orders = build_orders()

    def test_orders_have_the_expected_task_stations_and_capabilities(self) -> None:
        # Written out, not imported, so a change to MOVE_CAPABILITIES is caught.
        move = ("navigation.autonomous", "traffic.route_following")
        self.assertEqual(
            [
                (
                    o.order_id,
                    o.task_type,
                    o.pickup_node,
                    o.dropoff_node,
                    tuple(o.required_capabilities),
                )
                for o in self.orders
            ],
            [
                ("move-1001", "move_pallet", "pick_1", "drop_1", move),
                ("move-1002", "move_pallet", "pick_2", "drop_2", move),
                (
                    "transfer-2001",
                    "replenish_shelf",
                    "pick_1",
                    "drop_1",
                    ("payload.pick_place",),
                ),
            ],
        )

    def test_order_ids_and_idempotency_keys_are_distinct(self) -> None:
        self.assertEqual(len({o.order_id for o in self.orders}), len(self.orders))
        self.assertEqual(len({o.idempotency_key for o in self.orders}), len(self.orders))

    def test_every_station_exists_in_the_reference_facility(self) -> None:
        nodes = load_facility().nodes
        for order in self.orders:
            with self.subTest(order=order.order_id):
                self.assertIn(order.pickup_node, nodes)
                self.assertIn(order.dropoff_node, nodes)


class EvaluateTests(unittest.TestCase):
    """Each test compares the whole list, so an extra or repeated failure is caught too."""

    def setUp(self) -> None:
        self.report = good_report()

    def test_good_report_has_no_failures(self) -> None:
        self.assertEqual(evaluate(self.report), [])

    def test_every_violation_is_passed_through(self) -> None:
        self.report["violations"] = ["first violation", "second violation"]
        self.assertEqual(evaluate(self.report), ["first violation", "second violation"])

    def test_a_run_that_did_not_converge_fails(self) -> None:
        self.report["converged"] = False
        self.assertEqual(evaluate(self.report), [NOT_CONVERGED])

    def test_a_missing_order_fails(self) -> None:
        for order_id in ("move-1001", "move-1002", "transfer-2001"):
            with self.subTest(order=order_id):
                report = good_report()
                report["orders"].remove(order_in(report, order_id))
                self.assertEqual(evaluate(report), [f"{order_id} was never submitted"])

    def test_a_move_order_that_did_not_complete_fails(self) -> None:
        for order_id in ("move-1001", "move-1002"):
            with self.subTest(order=order_id):
                report = good_report()
                order_in(report, order_id)["state"] = OrderState.FAILED.value
                self.assertEqual(evaluate(report), [f"{order_id} ended in FAILED"])

    def test_a_payload_order_that_was_not_denied_fails(self) -> None:
        order_in(self.report, "transfer-2001")["state"] = OrderState.COMPLETED.value
        self.assertEqual(
            evaluate(self.report),
            ["transfer-2001 should be denied by capability dispatch, ended in COMPLETED"],
        )

    def test_a_denial_for_another_reason_fails(self) -> None:
        order_in(self.report, "transfer-2001")["rejection_detail"] = "amr_01: OFFLINE"
        self.assertEqual(
            evaluate(self.report),
            [
                "transfer-2001 denial does not cite the missing payload capability: "
                "amr_01: OFFLINE"
            ],
        )

    def test_several_problems_are_all_reported(self) -> None:
        self.report.update(violations=["a violation"], converged=False, orders=[])
        self.assertEqual(
            evaluate(self.report),
            [
                "a violation",
                NOT_CONVERGED,
                "move-1001 was never submitted",
                "move-1002 was never submitted",
                "transfer-2001 was never submitted",
            ],
        )


class MainTests(unittest.TestCase):
    def run_main(self, *args: str) -> tuple[int, dict, str]:
        """Run ``main`` with its report in a temporary directory, never in the repository."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "fleet_report.json"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = main(["--report", str(path), *args])
            report = json.loads(path.read_text(encoding="utf-8"))
        return status, report, out.getvalue()

    def test_reference_run_passes(self) -> None:
        status, report, output = self.run_main()
        self.assertEqual(status, 0, output)
        self.assertEqual(report["failures"], [])
        self.assertEqual(
            [(o["order_id"], o["state"], o["robot_id"]) for o in report["orders"]],
            [
                ("move-1001", "COMPLETED", "amr_01"),
                ("move-1002", "COMPLETED", "amr_02"),
                ("transfer-2001", "REJECTED", None),
            ],
        )
        self.assertEqual(
            order_in(report, "transfer-2001")["rejection_detail"],
            order_in(good_report(), "transfer-2001")["rejection_detail"],
        )
        self.assertEqual(report["facility"]["name"], load_facility().name)
        self.assertNotIn("FAILURE:", output)

    def test_a_run_that_is_cut_short_fails_and_says_why(self) -> None:
        status, report, output = self.run_main("--max-seconds", "1")
        self.assertEqual(status, 1, output)
        self.assertIn(NOT_CONVERGED, report["failures"])
        for failure in report["failures"]:
            self.assertIn(f"FAILURE: {failure}", output)


if __name__ == "__main__":
    unittest.main()
