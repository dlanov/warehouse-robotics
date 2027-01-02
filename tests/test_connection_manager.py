#!/usr/bin/env python3
"""Unit tests for bounded hardware connection management and recovery."""
from __future__ import annotations

import threading
import unittest
from unittest import mock

from valtoryn_facility.connection_manager import (
    ConnectionConfig,
    ConnectionManager,
    ConnectionState,
)


class ConnectionManagerTests(unittest.TestCase):
    def test_config_rejects_invalid_values(self) -> None:
        with self.assertRaises(ValueError):
            ConnectionConfig(connect_timeout_s=0.0)
        with self.assertRaises(ValueError):
            ConnectionConfig(comm_timeout_s=float("nan"))
        with self.assertRaises(ValueError):
            ConnectionConfig(max_retries=-1)
        with self.assertRaises(ValueError):
            ConnectionConfig(initial_backoff_s=2.0, max_backoff_s=1.0)
        with self.assertRaises(ValueError):
            ConnectionConfig(backoff_multiplier=0.5)
        with self.assertRaises(ValueError):
            ConnectionConfig(max_error_history=0)

    def test_connect_heartbeat_timeout_and_degraded_recovery(self) -> None:
        cm = ConnectionManager("can_link", ConnectionConfig(comm_timeout_s=1.0, max_retries=2))
        self.assertEqual(cm.state, ConnectionState.DISCONNECTED)
        self.assertFalse(cm.is_healthy(now=0.0))

        cm.begin_connect(now=0.0)
        cm.mark_connected(now=0.1)
        self.assertTrue(cm.is_healthy(now=0.9))
        self.assertFalse(cm.check_timeout(now=1.0))

        self.assertTrue(cm.check_timeout(now=1.5))
        self.assertEqual(cm.state, ConnectionState.DEGRADED)
        self.assertFalse(cm.is_healthy(now=1.5))

        cm.record_heartbeat(now=1.6)
        self.assertEqual(cm.state, ConnectionState.CONNECTED)
        self.assertTrue(cm.is_healthy(now=1.8))

    def test_bounded_retries_backoff_and_fault_latch(self) -> None:
        cfg = ConnectionConfig(
            comm_timeout_s=1.0,
            max_retries=2,
            initial_backoff_s=0.5,
            max_backoff_s=2.0,
            backoff_multiplier=2.0,
            max_error_history=2,
        )
        cm = ConnectionManager("drive_tcp", cfg)
        cm.begin_connect(now=0.0)
        cm.mark_connected(now=0.0)

        s1 = cm.record_failure("err1", now=1.0)
        self.assertEqual(s1, ConnectionState.RECOVERING)
        self.assertFalse(cm.can_retry(now=1.2))
        self.assertTrue(cm.can_retry(now=1.5))

        s2 = cm.record_failure("err2", now=1.5)
        self.assertEqual(s2, ConnectionState.FAULTED)
        self.assertTrue(cm.retries_exhausted)
        self.assertFalse(cm.can_retry(now=10.0))
        self.assertIsNone(cm.health_snapshot(now=1.5)["next_retry_at"])

        s3 = cm.record_failure("err3", now=2.0)
        self.assertEqual(s3, ConnectionState.FAULTED)
        with self.assertRaises(RuntimeError):
            cm.begin_connect(now=3.0)

        snap = cm.health_snapshot(now=3.0)
        self.assertEqual(len(snap["recent_errors"]), 2)
        self.assertEqual(snap["recent_errors"][-1]["error"], "err3")
        self.assertEqual(snap["total_failures"], 3)

        with self.assertRaises(ValueError):
            cm.reset(operator_confirmed=False)
        cm.reset(operator_confirmed=True)
        self.assertEqual(cm.state, ConnectionState.DISCONNECTED)
        self.assertEqual(cm.retry_count, 0)

    def test_attempt_recovery_succeeds_and_tracks_count(self) -> None:
        cm = ConnectionManager("bus", ConnectionConfig(max_retries=3, initial_backoff_s=0.1))
        attempts = 0

        def flaky() -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("temporary drop")

        self.assertFalse(cm.attempt_recovery(flaky, now=0.0))
        self.assertEqual(cm.state, ConnectionState.DISCONNECTED)
        self.assertFalse(cm.attempt_recovery(flaky, now=0.05))
        self.assertTrue(cm.attempt_recovery(flaky, now=0.2))
        self.assertEqual(cm.state, ConnectionState.CONNECTED)
        self.assertEqual(cm.retry_count, 0)

    def test_shutdown_prevents_reconnect_until_reset(self) -> None:
        cm = ConnectionManager("bus")
        cm.begin_connect(now=0.0)
        cm.mark_connected(now=0.0)
        cm.shutdown(now=1.0)
        self.assertEqual(cm.state, ConnectionState.SHUTDOWN)
        with self.assertRaises(RuntimeError):
            cm.begin_connect(now=2.0)
        cm.reset()
        self.assertEqual(cm.state, ConnectionState.DISCONNECTED)

    def test_last_allowed_failed_attempt_latches_faulted(self) -> None:
        for limit in (1, 3):
            with self.subTest(max_retries=limit):
                cfg = ConnectionConfig(max_retries=limit, initial_backoff_s=0.0)
                cm = ConnectionManager("bus", cfg)
                connect = mock.Mock(side_effect=OSError("down"))

                for attempt in range(1, limit + 1):
                    self.assertFalse(cm.attempt_recovery(connect, now=0.0))
                    self.assertEqual(connect.call_count, attempt)
                    self.assertEqual(cm.retry_count, attempt)
                    self.assertEqual(cm.state == ConnectionState.FAULTED, attempt == limit)

                for _ in range(3):
                    self.assertFalse(cm.attempt_recovery(connect, now=100.0))
                snap = cm.health_snapshot(now=100.0)
                self.assertEqual(connect.call_count, limit)
                self.assertEqual(snap["state"], "FAULTED")
                self.assertEqual(snap["retry_count"], limit)
                self.assertEqual(snap["total_failures"], limit)
                self.assertEqual(snap["last_error"], "OSError: down")
                self.assertTrue(cm.retries_exhausted)
                self.assertFalse(cm.can_retry(now=100.0))
                self.assertIsNone(snap["next_retry_at"])

                cm.reset(operator_confirmed=True)
                self.assertTrue(cm.attempt_recovery(mock.Mock(), now=100.0))
                self.assertEqual(cm.state, ConnectionState.CONNECTED)

    def test_attempt_recovery_waits_for_exponential_backoff(self) -> None:
        cfg = ConnectionConfig(
            max_retries=5, initial_backoff_s=0.5, max_backoff_s=1.5, backoff_multiplier=2.0
        )
        cm = ConnectionManager("bus", cfg)
        connect = mock.Mock(side_effect=OSError("down"))

        now = 0.0
        for delay in (0.5, 1.0, 1.5, 1.5):
            self.assertFalse(cm.attempt_recovery(connect, now=now))
            self.assertEqual(cm.health_snapshot(now=now)["next_retry_at"], now + delay)
            calls = connect.call_count
            self.assertFalse(cm.attempt_recovery(connect, now=now + delay - 0.25))
            self.assertEqual(connect.call_count, calls)
            now += delay

    def test_zero_retries_never_invokes_recovery_callback(self) -> None:
        cm = ConnectionManager("bus", ConnectionConfig(max_retries=0))
        connect = mock.Mock()
        self.assertFalse(cm.attempt_recovery(connect, now=0.0))
        connect.assert_not_called()
        self.assertEqual(cm.health_snapshot(now=0.0)["total_failures"], 0)

    def test_shutdown_blocks_recovery_and_stays_latched(self) -> None:
        cm = ConnectionManager("bus", ConnectionConfig(max_retries=1))
        cm.shutdown(now=0.0)
        connect = mock.Mock()
        self.assertFalse(cm.attempt_recovery(connect, now=1.0))
        connect.assert_not_called()
        self.assertEqual(cm.record_failure("late", now=1.0), ConnectionState.SHUTDOWN)

    def test_failure_from_another_thread_does_not_hide_the_attempt(self) -> None:
        cm = ConnectionManager("bus", ConnectionConfig(max_retries=5))

        def connect() -> None:
            # Joining inside the callback also shows that no lock is held here.
            other = threading.Thread(target=cm.record_failure, args=("unrelated",))
            other.start()
            other.join(timeout=5.0)
            if other.is_alive():
                raise TimeoutError("record_failure blocked during recovery")
            raise OSError("down")

        self.assertFalse(cm.attempt_recovery(connect))
        snap = cm.health_snapshot()
        self.assertEqual(
            [rec["error"] for rec in snap["recent_errors"]], ["unrelated", "OSError: down"]
        )
        self.assertEqual(snap["total_failures"], 2)

    def test_new_connection_in_callback_counts_its_own_failure(self) -> None:
        cm = ConnectionManager("bus", ConnectionConfig(max_retries=2, initial_backoff_s=0.0))

        def connect() -> None:
            cm.record_failure("first", now=0.0)
            cm.begin_connect(now=0.0)
            raise OSError("second")

        self.assertFalse(cm.attempt_recovery(connect, now=0.0))
        self.assertEqual(cm.state, ConnectionState.FAULTED)
        self.assertEqual(cm.retry_count, 2)
        self.assertEqual(cm.health_snapshot(now=0.0)["last_error"], "OSError: second")

    def test_failure_after_a_reconnect_inside_the_callback_is_recorded(self) -> None:
        cm = ConnectionManager("bus", ConnectionConfig(max_retries=3))

        def connect() -> None:
            cm.record_failure("first_try", now=0.0)
            cm.begin_connect(now=0.0)
            cm.mark_connected(now=0.0)
            raise OSError("handshake")

        self.assertFalse(cm.attempt_recovery(connect, now=0.0))
        self.assertEqual(cm.state, ConnectionState.RECOVERING)
        self.assertEqual(cm.retry_count, 1)
        self.assertEqual(cm.health_snapshot(now=0.0)["last_error"], "OSError: handshake")


if __name__ == "__main__":
    unittest.main()
