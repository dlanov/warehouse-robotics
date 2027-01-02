#!/usr/bin/env python3
"""Unit, transaction, workflow, recovery, optimization, and API tests for fulfillment operations."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from valtoryn_facility.api import make_server
from valtoryn_facility.dispatch import RobotState
from valtoryn_facility.facility_model import load_facility
from valtoryn_facility.fulfillment_optimizer import (
    PickRequest,
    TaskDependencyTracker,
    optimize_pick_sequence,
    plan_pick_batches,
    score_robot_candidates,
)
from valtoryn_facility.fulfillment_scenarios import (
    build_fulfillment_stack,
    list_fulfillment_scenarios,
    run_fulfillment_scenario,
)
from valtoryn_facility.inventory import InventoryManager
from valtoryn_facility.inventory_ops import InsufficientStockError, ReservationLedger
from valtoryn_facility.orders_oms import OrderLineItem, OrderManagementSystem
from valtoryn_facility.packing_stations import PackingStationManager
from valtoryn_facility.slotting import optimize_slotting
from valtoryn_facility.twin_engine import DEFAULT_ROBOT_CAPS
from valtoryn_facility.warehouse_events import WarehouseEventBus, validate_order_transition

FACILITY_PATH = Path(__file__).resolve().parent.parent / "facilities" / "warehouse_ai2.yaml"


class WarehouseEventsTests(unittest.TestCase):
    def test_deduplication_and_retry_dead_letter(self) -> None:
        bus = WarehouseEventBus(max_retries=2)
        seen: list[str] = []
        bus.subscribe("OrderCreated", lambda e: seen.append(e.event_id))
        self.assertIsNotNone(bus.emit("OrderCreated", timestamp=1.0, event_id="e-1", order_id="CO-1"))
        self.assertIsNone(bus.emit("OrderCreated", timestamp=1.5, event_id="e-1", order_id="CO-1"))
        self.assertEqual(seen, ["e-1"])
        self.assertEqual(bus.stats()["duplicates_ignored"], 1)

        def always_fail(_event):
            raise RuntimeError("boom")

        bus.subscribe("OrderFailed", always_fail, name="broken_handler")
        bus.emit("OrderFailed", timestamp=2.0, event_id="e-2", order_id="CO-1")
        self.assertEqual(bus.stats()["retry_queue_size"], 1)
        res = bus.retry_failed()
        self.assertEqual(res["dead_lettered"], 1)
        self.assertEqual(bus.stats()["dead_letter_count"], 1)

    def test_state_transition_guard(self) -> None:
        self.assertTrue(validate_order_transition("CREATED", "VALIDATED"))
        self.assertTrue(validate_order_transition("PACKING", "FULFILLED"))
        self.assertFalse(validate_order_transition("CANCELLED", "PICKING"))
        self.assertFalse(validate_order_transition("FULFILLED", "FAILED"))


class InventoryReservationTests(unittest.TestCase):
    def test_atomic_reservation_prevents_oversell_and_negative_stock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "inv.db"
            inv = InventoryManager(available_nodes={"pick_1", "pick_2", "pick_3", "pick_4"}, db_path=db)
            ledger = ReservationLedger(inv)
            start_qty = inv.items["SKU-111"].quantity  # 6
            ledger.reserve_order("CO-0001", [("SKU-111", 4, "pick_3")], timestamp=1.0)
            self.assertEqual(ledger.available_for_sku("SKU-111"), start_qty - 4)

            # All-or-nothing: second line exceeds stock, so SKU-101 must NOT be reserved either.
            with self.assertRaises(InsufficientStockError):
                ledger.reserve_order(
                    "CO-0002",
                    [("SKU-101", 1, "pick_1"), ("SKU-111", 4, "pick_3")],
                    timestamp=2.0,
                )
            self.assertEqual(ledger.reserved_for_sku("SKU-101"), 0)

            # Idempotent duplicate reserve for CO-0001 returns same record without double reserving.
            ledger.reserve_order("CO-0001", [("SKU-111", 4, "pick_3")], timestamp=2.5)
            self.assertEqual(ledger.reserved_for_sku("SKU-111"), 4)

            # Commit pick once; duplicate commit with same task_id is ignored.
            mov = ledger.commit_pick(
                order_id="CO-0001", sku="SKU-111", quantity=4,
                task_id="task-1", robot_id="amr_01", location_node="pick_3", timestamp=5.0,
            )
            self.assertIsNotNone(mov)
            self.assertIsNone(
                ledger.commit_pick(
                    order_id="CO-0001", sku="SKU-111", quantity=4,
                    task_id="task-1", robot_id="amr_01", location_node="pick_3", timestamp=6.0,
                )
            )
            self.assertEqual(inv.items["SKU-111"].quantity, start_qty - 4)
            self.assertEqual(ledger.reserved_for_sku("SKU-111"), 0)
            cons = ledger.check_consistency({"pick_1", "pick_2", "pick_3", "pick_4", "b_mid", "c_mid"})
            self.assertTrue(cons["ok"], cons["issues"])
            inv.close()

    def test_release_and_concurrent_reservations(self) -> None:
        inv = InventoryManager(available_nodes={"pick_1", "pick_2", "pick_3", "pick_4"})
        ledger = ReservationLedger(inv)
        inv.items["SKU-105"].quantity = 5
        successes: list[str] = []
        failures: list[str] = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            try:
                ledger.reserve_order(f"CO-{idx}", [("SKU-105", 3, "pick_3")], timestamp=float(idx))
                with lock:
                    successes.append(f"CO-{idx}")
            except InsufficientStockError:
                with lock:
                    failures.append(f"CO-{idx}")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 5)
        self.assertEqual(ledger.reserved_for_sku("SKU-105"), 3)
        ledger.release_order(successes[0], timestamp=10.0, reason="cancelled")
        self.assertEqual(ledger.available_for_sku("SKU-105"), 5)


class OmsFilterAndPackingTests(unittest.TestCase):
    def test_oms_idempotency_and_filters(self) -> None:
        oms = OrderManagementSystem()
        item = OrderLineItem("SKU-101", "LiDAR", 1, "pick_1", "drop_1", zone="Aisle A (North)")
        o1 = oms.create_order(
            customer_name="Alpha", priority="URGENT", dropoff_node="drop_1",
            items=[item], sim_time=5.0, idempotency_key="k-1",
        )
        o1_dup = oms.create_order(
            customer_name="Alpha", priority="URGENT", dropoff_node="drop_1",
            items=[item], sim_time=6.0, idempotency_key="k-1",
        )
        self.assertEqual(o1.customer_order_id, o1_dup.customer_order_id)
        with self.assertRaises(ValueError):
            oms.create_order(
                customer_name="Alpha", priority="LOW", dropoff_node="drop_1",
                items=[item], sim_time=7.0, idempotency_key="k-1",
            )
        self.assertEqual(len(oms.list_orders(priority_filter="URGENT", sku_filter="SKU-101", zone_filter="aisle a")), 1)
        self.assertEqual(len(oms.list_orders(min_time=10.0)), 0)

    def test_packing_failover_and_barcode_verification(self) -> None:
        facility = load_facility(FACILITY_PATH)
        mgr = PackingStationManager(facility, default_capacity=1, pack_time_per_unit_s=1.0)
        job, _ = mgr.enqueue_delivery(
            customer_order_id="CO-1", task_id="t-1", target_node="drop_1",
            sku="SKU-101", quantity=1, barcode_expected="BC-101", barcode_scanned="BC-101",
            priority=2, sim_time=0.0,
        )
        self.assertEqual(job.status, "QUEUED")
        res = mgr.set_station_available(job.station_id, False, sim_time=0.5)
        self.assertEqual(len(res["rerouted_jobs"]), 1)
        done = []
        for step in range(10):
            done.extend(mgr.step(0.5, 1.0 + step * 0.5))
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0].verified_ok)

        bad_job, _ = mgr.enqueue_delivery(
            customer_order_id="CO-2", task_id="t-2", target_node="drop_2",
            sku="SKU-102", quantity=1, barcode_expected="BC-102", barcode_scanned="WRONG",
            priority=1, sim_time=5.0,
        )
        bad_done = []
        for step in range(10):
            bad_done.extend(mgr.step(0.5, 5.5 + step * 0.5))
        self.assertEqual(bad_done[0].job_id, bad_job.job_id)
        self.assertFalse(bad_done[0].verified_ok)

    def test_opening_station_reroutes_waiting_jobs_from_closed_stations_in_order(self) -> None:
        facility = load_facility(FACILITY_PATH)
        mgr = PackingStationManager(facility, default_capacity=1, pack_time_per_unit_s=1.0)
        station_ids = sorted(mgr.stations)
        self.assertGreaterEqual(len(station_ids), 3)
        for sid in station_ids:
            mgr.set_station_available(sid, False, sim_time=0.0)

        low_job, _ = mgr.enqueue_delivery(
            customer_order_id="CO-1", task_id="t-1", target_node="drop_1",
            sku="SKU-101", quantity=1, barcode_expected="BC-101", barcode_scanned="BC-101",
            priority=0, sim_time=1.0,
        )
        normal_job, _ = mgr.enqueue_delivery(
            customer_order_id="CO-2", task_id="t-2", target_node="drop_1",
            sku="SKU-102", quantity=1, barcode_expected="BC-102", barcode_scanned="BC-102",
            priority=1, sim_time=0.5,
        )
        high_job, _ = mgr.enqueue_delivery(
            customer_order_id="CO-3", task_id="t-3", target_node="drop_2",
            sku="SKU-103", quantity=1, barcode_expected="BC-103", barcode_scanned="BC-103",
            priority=3, sim_time=2.0,
        )
        own_job, _ = mgr.enqueue_delivery(
            customer_order_id="CO-4", task_id="t-4", target_node="drop_3",
            sku="SKU-104", quantity=1, barcode_expected="BC-104", barcode_scanned="BC-104",
            priority=2, sim_time=1.5,
        )

        drop_1_id = mgr.node_to_station["drop_1"]
        drop_2_id = mgr.node_to_station["drop_2"]
        target_id = own_job.station_id
        res = mgr.set_station_available(target_id, True, sim_time=3.0)
        self.assertEqual(
            res["rerouted_jobs"],
            [
                {"job_id": high_job.job_id, "from": drop_2_id, "to": target_id},
                {"job_id": normal_job.job_id, "from": drop_1_id, "to": target_id},
                {"job_id": low_job.job_id, "from": drop_1_id, "to": target_id},
            ],
        )
        self.assertEqual(high_job.rerouted_from, drop_2_id)
        self.assertEqual(normal_job.rerouted_from, drop_1_id)
        self.assertEqual(low_job.rerouted_from, drop_1_id)
        self.assertEqual(own_job.rerouted_from, "")
        for sid, st in mgr.stations.items():
            if sid != target_id:
                self.assertEqual(st.queue, [])
        self.assertEqual(
            [j.job_id for j in mgr.stations[target_id].queue],
            [high_job.job_id, own_job.job_id, normal_job.job_id, low_job.job_id],
        )

    def test_order_reaches_fulfilled_when_another_station_opens(self) -> None:
        _service, sim, twin = build_fulfillment_stack(robot_count=1)
        fp = twin.fulfillment
        for sid in list(fp.packing.stations):
            fp.toggle_packing_station(sid, False)

        order = fp.create_order(
            {
                "customer_name": "Closed-Stations",
                "priority": "NORMAL",
                "dropoff_node": "drop_1",
                "items": [{"sku": "SKU-101", "quantity": 1}],
            }
        )
        coid = order["customer_order_id"]
        for _ in range(400):
            sim.step_once()
            if twin.oms.orders[coid].status == "PACKING":
                break
        self.assertEqual(twin.oms.orders[coid].status, "PACKING")
        origin_id = fp.packing.node_to_station["drop_1"]
        self.assertEqual(len(fp.packing.stations[origin_id].queue), 1)
        waiting_job = fp.packing.stations[origin_id].queue[0]

        for _ in range(40):
            sim.step_once()
        self.assertEqual(twin.oms.orders[coid].status, "PACKING")

        other_id = next(sid for sid in sorted(fp.packing.stations) if sid != origin_id)
        reopened = fp.toggle_packing_station(other_id, True)
        self.assertEqual(
            reopened["rerouted_jobs"],
            [{"job_id": waiting_job.job_id, "from": origin_id, "to": other_id}],
        )
        self.assertEqual(waiting_job.rerouted_from, origin_id)
        self.assertEqual(waiting_job.station_id, other_id)
        self.assertEqual(fp.packing.stations[origin_id].queue, [])

        for _ in range(400):
            sim.step_once()
            if twin.oms.orders[coid].status == "FULFILLED":
                break
        self.assertEqual(twin.oms.orders[coid].status, "FULFILLED")


class OptimizationAndSlottingTests(unittest.TestCase):
    def test_scorer_batching_route_and_dependencies(self) -> None:
        facility = load_facility(FACILITY_PATH)
        robots = {
            "r1": RobotState("r1", dict(DEFAULT_ROBOT_CAPS), at_node="pick_1", battery=0.95),
            "r2": RobotState("r2", dict(DEFAULT_ROBOT_CAPS), at_node="drop_4", battery=0.30),
        }
        ranked = score_robot_candidates(facility, robots, pickup_node="pick_1", dropoff_node="drop_1", priority=3)
        self.assertEqual(ranked[0]["robot_id"], "r1")

        batches = plan_pick_batches(
            facility,
            [
                PickRequest("CO-1", "SKU-101", 1, "pick_1", "drop_1", 2, 2.0),
                PickRequest("CO-1", "SKU-101", 1, "pick_1", "drop_1", 2, 2.0),  # duplicate
                PickRequest("CO-2", "SKU-102", 1, "pick_1", "drop_2", 1, 3.0),
            ],
        )
        self.assertEqual(batches["duplicates_removed"], 1)
        self.assertEqual(batches["batch_count"], 1)

        seq = optimize_pick_sequence(facility, "drop_1", ["pick_4", "pick_1", "pick_3"])
        self.assertLessEqual(seq["optimized_distance_m"], seq["baseline_distance_m"])

        deps = TaskDependencyTracker()
        deps.register("pack:CO-1", ["t-1", "t-2"])
        self.assertFalse(deps.is_ready("pack:CO-1"))
        deps.mark_done("t-1")
        self.assertEqual(deps.pending_for("pack:CO-1"), ["t-2"])
        deps.mark_done("t-2")
        self.assertTrue(deps.is_ready("pack:CO-1"))

    def test_deterministic_slotting_reduces_or_matches_distance(self) -> None:
        facility = load_facility(FACILITY_PATH)
        inv = InventoryManager(available_nodes=set(facility.nodes))
        report = optimize_slotting(facility, inv, extra_demand={"SKU-101": 40, "SKU-107": 25})
        self.assertEqual(report["mode"], "deterministic_abc_slotting")
        self.assertLessEqual(report["optimized_weighted_distance_m"], report["baseline_weighted_distance_m"])
        self.assertGreaterEqual(report["distance_reduction_pct"], 0.0)


class FulfillmentScenariosAndApiTests(unittest.TestCase):
    def test_end_to_end_fulfillment_and_recovery_scenarios(self) -> None:
        self.assertEqual(len(list_fulfillment_scenarios()), 8)
        for sid in ("single_order_one_robot", "low_inventory", "packing_station_overload", "robot_failure_recovery"):
            with self.subTest(scenario=sid):
                res = run_fulfillment_scenario(sid)
                self.assertTrue(res["consistency_ok"])
                self.assertEqual(res["violations"], 0)
                if sid == "single_order_one_robot":
                    self.assertEqual(res["metrics"]["completed_orders"], 1)
                elif sid == "low_inventory":
                    self.assertEqual(res["rejected_insufficient_stock"], 2)
                elif sid == "robot_failure_recovery":
                    self.assertGreaterEqual(res["metrics"]["task_reassignment_count"], 1)

    def test_fulfillment_http_api_lifecycle(self) -> None:
        service, sim, _ = build_fulfillment_stack(robot_count=3)
        server = make_server(service, host="127.0.0.1", port=0, log=None)
        host, port = server.server_address[:2]
        base = f"http://{host}:{port}/api/v1"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(path: str, payload: dict):
                req = urllib.request.Request(
                    f"{base}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return r.status, json.loads(r.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read().decode("utf-8"))

            def get(path: str):
                with urllib.request.urlopen(f"{base}{path}", timeout=10) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            code, created = post(
                "/v2/fulfillment/orders",
                {"customer_name": "HTTP-Test", "priority": "HIGH", "dropoff_node": "drop_1", "items": [{"sku": "SKU-111", "quantity": 5}]},
            )
            self.assertEqual(code, 201)
            coid = created["order"]["customer_order_id"]

            # Insufficient stock returns 409 and does not go negative.
            code, short = post(
                "/v2/fulfillment/orders",
                {"customer_name": "HTTP-Short", "priority": "LOW", "dropoff_node": "drop_1", "items": [{"sku": "SKU-111", "quantity": 5}]},
            )
            self.assertEqual(code, 409)
            self.assertEqual(short["error"]["code"], "INSUFFICIENT_STOCK")

            code, _ = post(f"/v2/fulfillment/orders/{coid}/cancel", {"reason": "test cancel"})
            self.assertEqual(code, 200)

            code, cons = get("/v2/fulfillment/consistency")
            self.assertEqual(code, 200)
            self.assertTrue(cons["ok"])
            self.assertEqual(cons["total_reserved"], 0)

            code, evts = get("/v2/fulfillment/events?limit=20")
            self.assertEqual(code, 200)
            self.assertGreater(len(evts["events"]), 0)

            code, metrics = get("/v2/fulfillment/metrics")
            self.assertEqual(code, 200)
            self.assertIn("packing_station_utilization_pct", metrics)

            code, slot = get("/v2/fulfillment/slotting")
            self.assertEqual(code, 200)
            self.assertIn("distance_reduction_pct", slot)

            code, zones = get("/v2/fulfillment/zones")
            self.assertEqual(code, 200)
            self.assertIn("inventory_heatmap", zones)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_cancel_delivered_order_emits_no_cancelled_event(self) -> None:
        service, sim, twin = build_fulfillment_stack(robot_count=1)
        server = make_server(service, host="127.0.0.1", port=0, log=None)
        host, port = server.server_address[:2]
        base = f"http://{host}:{port}/api/v1"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(path: str, payload: dict):
                req = urllib.request.Request(
                    f"{base}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            def get(path: str):
                with urllib.request.urlopen(f"{base}{path}", timeout=10) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            code, created = post(
                "/v2/fulfillment/orders",
                {"customer_name": "Delivered-Test", "priority": "NORMAL", "dropoff_node": "drop_1", "items": [{"sku": "SKU-101", "quantity": 1}]},
            )
            self.assertEqual(code, 201)
            coid = created["order"]["customer_order_id"]
            for _ in range(400):
                sim.step_once()
                if twin.oms.orders[coid].status == "FULFILLED":
                    break
            self.assertEqual(twin.oms.orders[coid].status, "FULFILLED")

            code, cancelled = post(f"/v2/fulfillment/orders/{coid}/cancel", {"reason": "too late"})
            self.assertEqual(code, 200)
            self.assertEqual(cancelled["order"]["status"], "FULFILLED")

            code, evts = get(f"/v2/fulfillment/events?order_id={coid}&limit=50")
            self.assertEqual(code, 200)
            types = [e["event_type"] for e in evts["events"]]
            self.assertIn("OrderFulfilled", types)
            self.assertNotIn("OrderCancelled", types)
            self.assertEqual(evts["stats"]["by_type"].get("OrderCancelled", 0), 0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_cancel_open_order_twice_emits_one_cancelled_event(self) -> None:
        service, _sim, _twin = build_fulfillment_stack(robot_count=1)
        service.coordinator.pause_robot("amr_01")
        server = make_server(service, host="127.0.0.1", port=0, log=None)
        host, port = server.server_address[:2]
        base = f"http://{host}:{port}/api/v1"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(path: str, payload: dict):
                req = urllib.request.Request(
                    f"{base}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            def get(path: str):
                with urllib.request.urlopen(f"{base}{path}", timeout=10) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))

            code, created = post(
                "/v2/fulfillment/orders",
                {"customer_name": "Double-Cancel", "priority": "NORMAL", "dropoff_node": "drop_1", "items": [{"sku": "SKU-101", "quantity": 1}]},
            )
            self.assertEqual(code, 201)
            coid = created["order"]["customer_order_id"]

            for _ in range(2):
                code, cancelled = post(f"/v2/fulfillment/orders/{coid}/cancel", {"reason": "changed mind"})
                self.assertEqual(code, 200)
                self.assertEqual(cancelled["order"]["status"], "CANCELLED")

            code, evts = get(f"/v2/fulfillment/events?type=OrderCancelled&order_id={coid}")
            self.assertEqual(code, 200)
            self.assertEqual(len(evts["events"]), 1)
            self.assertEqual(evts["stats"]["by_type"].get("OrderCancelled", 0), 1)
            self.assertEqual(evts["stats"]["by_type"].get("InventoryReleased", 0), 1)
            self.assertEqual(evts["stats"]["duplicates_ignored"], 0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_cancel_after_retry_records_the_second_cancellation(self) -> None:
        service, _sim, twin = build_fulfillment_stack(robot_count=1)
        service.coordinator.pause_robot("amr_01")
        fp = twin.fulfillment
        order = fp.create_order(
            {"customer_name": "Cancel-Retry", "dropoff_node": "drop_1", "items": [{"sku": "SKU-101", "quantity": 1}]}
        )
        coid = order["customer_order_id"]
        self.assertEqual(fp.reservations.reserved_for_sku("SKU-101"), 1)

        self.assertEqual(fp.cancel_order(coid)["status"], "CANCELLED")
        self.assertEqual(fp.retry_order(coid)["status"], "CREATED")
        self.assertEqual(fp.reservations.reserved_for_sku("SKU-101"), 1)
        self.assertEqual(fp.cancel_order(coid)["status"], "CANCELLED")
        self.assertEqual(fp.reservations.reserved_for_sku("SKU-101"), 0)

        for event_type in ("OrderCancelled", "InventoryReleased"):
            with self.subTest(event_type=event_type):
                events = fp.events.list_events(event_type=event_type, order_id=coid)
                self.assertEqual(len(events), 2)
                self.assertEqual(len({e["event_id"] for e in events}), 2)
        self.assertEqual(fp.events.stats()["duplicates_ignored"], 0)


if __name__ == "__main__":
    unittest.main()
