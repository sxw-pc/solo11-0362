from fsgrow.audit import snapshot
from fsgrow.demo import (activate, addresses, assess, attach, observe_fs, plan, record_device,
                         setup, start_device, start_fs)
from tests.support import LedgerCase


def member_names(result):
    return [item["node"] for item in result["members"]]


class ResizeOutcomes(LedgerCase):
    def test_device_success_waits_for_each_node_and_partial_retry_recovers_route(self):
        call = self.call
        setup(call)
        plan(call)
        start_device(call)
        self.assertEqual(call("device-fail", attempt="grow-1", driver="driver", reason="timeout")["status"],
                         "device_attempt_uncertain")
        self.assertCode(call("device-start", request="r1", attempt="grow-2", driver="driver", previous="grow-1"),
                        "device_evidence_unsettled")
        self.assertEqual(record_device(call, "grow-1", 150)["status"], "device_partial")
        self.assertCode(start_fs(call, "a", "too-large", 180), "device_capacity_insufficient")
        call("device-start", request="r1", attempt="grow-2", driver="driver", previous="grow-1")
        self.assertEqual(record_device(call, "grow-2", 200)["status"], "device_satisfied")
        waiting = assess(call, "device-only")
        self.assertEqual(waiting["status"], "route_waiting")
        self.assertEqual(waiting["device_size"], 200)
        self.assertEqual([row["effective"] for row in waiting["candidates"]], [100, 100, 100])
        self.assertCode(activate(call, "device-only"), "check_not_ready")
        start_fs(call, "a", "a-1", 190)
        call("filesystem-fail", attempt="a-1", agent="agent-a", reason="timeout")
        self.assertCode(start_fs(call, "a", "a-early", 190, previous="a-1"), "filesystem_evidence_unsettled")
        self.assertEqual(observe_fs(call, "a", "a-1", 150, generation=2, evidence="probe")["status"], "filesystem_partial")
        self.assertCode(start_fs(call, "a", "a-wrong", 190), "filesystem_retry_parent_required")
        start_fs(call, "a", "a-2", 190, previous="a-1")
        observe_fs(call, "a", "a-2", 190, generation=2)
        start_fs(call, "c", "c-1", 190)
        observe_fs(call, "c", "c-1", 180, generation=2)
        self.assertEqual(member_names(assess(call, "ready")), ["a", "c"])
        self.assertEqual(activate(call, "ready")["status"], "route_activated")
        self.assertEqual(call("route-inspect", workload="app")["members"], ["a", "c"])
        states = {r["attempt"]: r["state"] for r in snapshot(self.path, "filesystem_attempts")["filesystem_attempts"]}
        self.assertEqual(states, {"a-1": "partial", "a-2": "satisfied", "c-1": "partial"})

    def test_remount_fences_stale_receipt_and_active_route_recovers_with_new_session(self):
        call = self.call
        setup(call)
        plan(call)
        start_device(call)
        record_device(call, "grow-1", 200)
        for node in ("a", "c"):
            start_fs(call, node, node + "-1", 190)
            observe_fs(call, node, node + "-1", 190)
        assess(call, "first")
        activate(call, "first")
        assess(call, "before-rotation")
        start_fs(call, "c", "old-attempt", 200, previous="c-1")
        self.assertEqual(call("mount-detach", **addresses("c"))["abandoned_attempts"], 1)
        attach(call, "c", session=2)
        self.assertCode(observe_fs(call, "c", "old-attempt", 200), "stale_mount_session")
        lost = call("route-inspect", workload="app")
        self.assertEqual((lost["status"], lost["lost"]), ("route_degraded", ["c"]))
        call("filesystem-baseline", **addresses("c", 2), receipt="new-session", observed=195, generation=1)
        self.assertCode(activate(call, "before-rotation"), "route_evidence_changed")
        second = assess(call, "second")
        self.assertEqual([(r["node"], r["session"]) for r in second["members"]], [("a", 1), ("c", 2)])
        self.assertEqual(activate(call, "second")["previous"], "first")
        self.assertEqual(call("route-inspect", workload="app")["status"], "route_serving")

    def test_same_readiness_input_selects_distinct_authorized_topologies(self):
        selections = {}
        for mode in ("spread", "resident"):
            _, path, call = self.open_ledger()
            setup(call)
            plan(call, mode=mode)
            start_device(call)
            record_device(call, "grow-1", 200)
            for node_id in ("a", "b", "c"):
                start_fs(call, node_id, node_id + "-1", 200)
                if node_id != "c":
                    observe_fs(call, node_id, node_id + "-1", 200)
            early = assess(call, "early")
            if mode == "spread":
                self.assertCode(activate(call, "early"), "check_not_ready")
            else:
                self.assertEqual(member_names(early), ["a", "b"])
            observe_fs(call, "c", "c-1", 200)
            result = assess(call, "same")
            self.assertEqual(result["status"], "route_ready")
            self.assertEqual(len(result["members"]), 2)
            self.assertEqual(activate(call, "same")["status"], "route_activated")
            selections[mode] = call("route-inspect", workload="app")["members"]
            self.assertEqual(len(snapshot(path, "route_receipts")["route_receipts"]), 1)
        self.assertEqual(selections, {"spread": ["a", "c"], "resident": ["a", "b"]})

    def test_maintenance_and_device_epoch_reconciliation_require_fresh_probe(self):
        call = self.call
        setup(call, profile="maintenance")
        plan(call)
        start_device(call)
        record_device(call, "grow-1", 200)
        self.assertCode(start_fs(call, "a", "not-quiesced", 180), "mount_must_quiesce")
        for node in ("a", "c"):
            call("mount-mode", **addresses(node), mode="quiesced")
            start_fs(call, node, node + "-1", 180)
        start_device(call, "grow-2", "r2", 240)
        record_device(call, "grow-2", 240)
        self.assertCode(observe_fs(call, "a", "a-1", 180), "stale_device_generation")
        self.assertCode(observe_fs(call, "a", "a-1", 180, generation=2), "fresh_probe_required")
        self.assertCode(call("mount-mode", **addresses("a"), mode="live"), "filesystem_evidence_unsettled")
        for node in ("a", "c"):
            self.assertEqual(observe_fs(call, node, node + "-1", 180, generation=2, evidence="probe")["status"],
                             "filesystem_satisfied")
        self.assertEqual(assess(call, "quiesced")["status"], "route_waiting")
        for node in ("a", "c"):
            call("mount-mode", **addresses(node), mode="live")
        self.assertEqual(member_names(assess(call, "live")), ["a", "c"])
        self.assertEqual(activate(call, "live")["status"], "route_activated")
