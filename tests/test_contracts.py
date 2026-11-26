from fsgrow.audit import snapshot
from fsgrow.demo import VOLUME, addresses, attach, observe_fs, plan, record_device, setup, start_device, start_fs
from fsgrow.store import dispatch
from tests.support import LedgerCase


class ResizeContracts(LedgerCase):
    def test_controller_geometry_supersession_and_receipt_identity(self):
        call = self.call
        self.assertCode(call("volume-register", profile="online", **{**VOLUME, "size": 101}), "invalid_geometry")
        self.assertEqual(call("volume-register", profile="online", **VOLUME)["status"], "bound_baseline")
        self.assertCode(call("volume-register", profile="online", **{**VOLUME, "pvc": "different"}), "binding_exists")
        for bad in (True, 111, 510):
            outcome = call("grow-request", pvc="data", request="no", target=bad)
            self.assertIn(outcome["code"], ("invalid_integer", "target_outside_geometry"))
        self.assertCode(call("grow-request", pvc="data", request="old", target=90), "target_not_growth")
        start_device(call, target=180)
        self.assertCode(call("grow-request", pvc="data", request="r2", target=200), "device_evidence_unsettled")
        self.assertCode(call("device-record", attempt="grow-1", receipt="wrong", driver="driver", device="other", observed=180),
                        "wrong_device")
        self.assertCode(record_device(call, "grow-1", 99), "invalid_observed_device_size")
        self.assertEqual(record_device(call, "grow-1", 100)["status"], "device_unchanged")
        self.assertCode(call("grow-request", pvc="data", request="r2", target=160), "target_not_increasing")
        self.assertEqual(call("grow-request", pvc="data", request="r2", target=200)["superseded"], "r1")
        self.assertCode(call("device-start", request="r1", attempt="stale", driver="driver", previous="grow-1"),
                        "grow_request_closed")
        self.assertCode(call("device-start", request="r2", attempt="grow-2", driver="wrong"), "wrong_driver")
        call("device-start", request="r2", attempt="grow-2", driver="driver")
        self.assertCode(record_device(call, "grow-2", 210, receipt="receipt-grow-1"), "device_receipt_exists")
        overshoot = record_device(call, "grow-2", 210)
        self.assertEqual((overshoot["device_size"], overshoot["generation"]), (210, 1))
        self.assertCode(record_device(call, "grow-1", 210, receipt="late"), "device_attempt_closed")

    def test_node_rejects_cross_agent_and_capacity_inflation_without_losing_attempt(self):
        call = self.call
        setup(call)
        start_device(call)
        record_device(call, "grow-1", 200)
        start_fs(call, "a", "a-1", 185)
        self.assertCode(observe_fs(call, "b", "a-1", 185), "wrong_node_agent")
        self.assertCode(observe_fs(call, "a", "a-1", 190), "completion_above_target")
        self.assertCode(observe_fs(call, "a", "a-1", 201, evidence="probe"), "invalid_observed_filesystem_size")
        self.assertCode(observe_fs(call, "a", "a-1", 99), "invalid_observed_filesystem_size")
        self.assertEqual(observe_fs(call, "a", "a-1", 185)["effective"], 185)
        self.assertCode(observe_fs(call, "a", "a-1", 185, receipt="second"), "filesystem_attempt_closed")
        self.assertEqual({r["node"]: r["effective"] for r in snapshot(self.path, "mounts")["mounts"]},
                         {"a": 185, "b": 100, "c": 100})

    def test_plan_authority_topology_and_epoch_are_validated(self):
        call = self.call
        setup(call)
        contract = {"workload": "app", "steward": "owner", "plan": "first", "base": 0, "minimum": 100,
                    "placement": "spread", "cardinality": 2, "nodes": ["a", "b"]}
        self.assertCode(call("plan-authorize", **contract), "unrealizable_topology")
        self.assertCode(call("plan-authorize", **{**contract, "steward": "intruder"}), "wrong_steward")
        self.assertCode(call("plan-authorize", **{**contract, "nodes": ["a", "a"]}), "duplicate_value")
        self.assertCode(call("plan-authorize", **{**contract, "anchor": "east"}), "invalid_placement_anchor")
        self.assertEqual(plan(call, minimum=100)["epoch"], 1)
        self.assertCode(plan(call, mode="resident", name="next"), "stale_plan_epoch")
        self.assertEqual(plan(call, mode="resident", name="next", epoch=1)["epoch"], 2)
        self.assertCode(call("route-assess", workload="app", plan="growth", check="old"), "plan_superseded")

    def test_idempotent_receipt_and_new_mount_baseline(self):
        call = self.call
        setup(call)
        start_device(call)
        data = {"attempt": "grow-1", "receipt": "settled", "driver": "driver", "device": "disk", "observed": 200}
        first = dispatch(self.db, "settle", "device-record", data)
        self.assertEqual(first, dispatch(self.db, "settle", "device-record", data))
        self.assertCode(dispatch(self.db, "settle", "device-record", {**data, "observed": 190}), "request_id_in_use")
        self.assertCode(attach(call, "a"), "mount_still_attached")
        call("mount-detach", **addresses("a"))
        attach(call, "a", session=2)
        self.assertCode(start_fs(call, "a", "no-baseline", 180, session=2), "filesystem_baseline_required")
        payload = {**addresses("a", 2), "receipt": "new-a", "generation": 0, "observed": 140}
        self.assertCode(call("filesystem-baseline", **payload), "stale_device_generation")
        self.assertEqual(call("filesystem-baseline", **{**payload, "generation": 1})["effective"], 140)
        self.assertCode(call("filesystem-baseline", **{**payload, "generation": 1}), "baseline_already_present")
