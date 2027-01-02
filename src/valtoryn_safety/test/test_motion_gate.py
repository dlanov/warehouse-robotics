#!/usr/bin/env python3
"""Unit tests for the fail-closed motion gate (issue #88).

No ROS needed: these exercise ``MotionGateCore``, the part of
``safety_gate_consumer_node`` that decides whether a command may reach the
drive. Runs under ``colcon test`` (pytest) and under plain unittest.
"""
from __future__ import annotations

import unittest

from valtoryn_safety.motion_gate import (
    REASON_ALLOW,
    REASON_DENY,
    REASON_NO_VERDICT,
    REASON_REQUEST_STALE,
    REASON_STALE,
    MotionGateCore,
)
from valtoryn_safety.safety_gate import (
    Verdict,
    stamp_from_message_age,
    verdict_code,
    verdict_from_code,
)


def core_with(verdict: Verdict | None = None, receipt: float = 100.0) -> MotionGateCore:
    core = MotionGateCore(gate_timeout=0.5, degraded_speed_scale=0.5)
    if verdict is not None:
        core.on_gate(verdict, receipt)
    return core


class MotionGateCoreTests(unittest.TestCase):
    def test_no_verdict_fails_closed(self):
        command = core_with().command(0.4, 0.2, now=100.0)
        self.assertEqual((command.linear_x, command.angular_z), (0.0, 0.0))
        self.assertEqual(command.reason, REASON_NO_VERDICT)

    def test_allow_passes_through_and_deny_stops(self):
        allowed = core_with(Verdict.ALLOW).command(0.4, 0.2, now=100.0)
        self.assertAlmostEqual(allowed.linear_x, 0.4)
        self.assertEqual(allowed.reason, REASON_ALLOW)
        denied = core_with(Verdict.DENY).command(0.4, 0.2, now=100.0)
        self.assertEqual(denied.linear_x, 0.0)
        self.assertEqual(denied.reason, REASON_DENY)

    def test_degraded_scales_the_request(self):
        command = core_with(Verdict.ALLOW_DEGRADED).command(0.4, 0.2, now=100.0)
        self.assertAlmostEqual(command.linear_x, 0.2)
        self.assertAlmostEqual(command.angular_z, 0.1)

    def test_a_stale_verdict_fails_closed(self):
        command = core_with(Verdict.ALLOW, receipt=100.0).command(
            0.4, 0.0, now=100.6
        )
        self.assertFalse(command.allowed)
        self.assertEqual(command.reason, REASON_STALE)

    def test_bad_parameters_are_refused(self):
        with self.assertRaises(ValueError):
            MotionGateCore(gate_timeout=0.0)
        with self.assertRaises(ValueError):
            MotionGateCore(degraded_speed_scale=2.0)


class FutureStampTests(unittest.TestCase):
    """A stamp ahead of the local clock must not turn valid later (issue #609)."""

    # Arrival, around the future stamp (110), and long after it.
    TIMES = (100.0, 109.5, 110.0, 110.5, 111.0, 200.0)
    AHEAD_10_S = stamp_from_message_age(100.0, -10.0)

    def test_future_verdict_and_request_never_move_the_robot(self):
        core = core_with(Verdict.ALLOW, receipt=self.AHEAD_10_S)
        core.on_request(0.5, 0.0, receipt=self.AHEAD_10_S)
        for now in self.TIMES:
            with self.subTest(now=now):
                command = core.output(now)
                self.assertEqual((command.linear_x, command.allowed), (0.0, False))

    def test_future_verdict_is_not_rescued_by_fresh_requests(self):
        core = core_with(Verdict.ALLOW, receipt=self.AHEAD_10_S)
        for now in self.TIMES:
            with self.subTest(now=now):
                core.on_request(0.5, 0.0, receipt=now)
                command = core.output(now)
                self.assertEqual((command.linear_x, command.reason), (0.0, REASON_STALE))

    def test_future_request_is_not_rescued_by_fresh_verdicts(self):
        core = core_with()
        core.on_request(0.5, 0.0, receipt=self.AHEAD_10_S)
        for now in self.TIMES:
            with self.subTest(now=now):
                core.on_gate(Verdict.ALLOW, receipt=now)
                command = core.output(now)
                self.assertEqual(
                    (command.linear_x, command.reason), (0.0, REASON_REQUEST_STALE)
                )

    def test_new_valid_messages_restore_motion(self):
        core = core_with(Verdict.ALLOW, receipt=self.AHEAD_10_S)
        core.on_request(0.5, 0.0, receipt=self.AHEAD_10_S)
        core.on_gate(Verdict.ALLOW, receipt=stamp_from_message_age(101.0, 0.0))
        core.on_request(0.5, 0.0, receipt=stamp_from_message_age(101.0, 0.0))
        self.assertEqual(core.output(101.0).linear_x, 0.5)

    def test_slightly_future_messages_do_not_outlive_the_timeout(self):
        # Skew within the timeout is accepted, but must not extend the lifetime.
        stamp = stamp_from_message_age(100.0, -0.2)
        core = core_with(Verdict.ALLOW, receipt=stamp)
        core.on_request(0.5, 0.0, receipt=stamp)
        self.assertEqual(core.output(100.0).linear_x, 0.5)
        self.assertEqual(core.output(100.6).linear_x, 0.0)


class VerdictCodeTests(unittest.TestCase):
    def test_codes_round_trip(self):
        for verdict in (Verdict.ALLOW, Verdict.ALLOW_DEGRADED, Verdict.DENY):
            with self.subTest(verdict=verdict):
                self.assertIs(verdict_from_code(verdict_code(verdict)), verdict)

    def test_unknown_code_is_refused(self):
        with self.assertRaises(ValueError):
            verdict_from_code(42)


if __name__ == "__main__":
    unittest.main()
