from fsgrow.audit import audit, snapshot
from fsgrow.store import dispatch
from tests.support import LedgerCase

PVC = "data"
ZONES = {"a": "east", "x": "east", "b": "west", "y": "south"}
VOLUME = {"pvc": PVC, "device": "disk", "driver": "driver", "size": 100, "quantum": 10, "limit": 500}


def address(node, session=1):
    return {"pvc": PVC, "node": node, "agent": f"agent-{node}", "session": session}


def build(call, nodes=("a", "x", "b", "y")):
    call("volume-register", profile="maintenance", **VOLUME)
    for node in nodes:
        call("node-register", node=node, zone=ZONES[node], agent=f"agent-{node}", capability="online")
        call("mount-attach", **{k: v for k, v in address(node).items() if k != "session"}, mode="live")
        call("filesystem-baseline", **address(node), receipt=f"baseline-{node}", observed=100, generation=0)
    call("workload-register", workload="app", pvc=PVC, steward="owner")
    call("plan-authorize", workload="app", steward="owner", plan="growth", base=0, minimum=180,
         placement="spread", cardinality=2, nodes=list(nodes))
    call("grow-request", pvc=PVC, request="r1", target=250)
    call("device-start", request="r1", attempt="grow-1", driver="driver")
    call("device-record", attempt="grow-1", receipt="receipt-grow-1", driver="driver",
         device="disk", observed=250)


def grow_fs(call, node, target, attempt, observed=None, session=1, generation=1):
    """Quiesced growth for a maintenance profile volume, then back to live."""
    addr = address(node, session)
    call("mount-mode", **addr, mode="quiesced")
    call("filesystem-start", **addr, attempt=attempt, target=target)
    call("filesystem-observe", agent=addr["agent"], attempt=attempt, receipt=f"receipt-{attempt}",
         observed=target if observed is None else observed, generation=generation, evidence="completion")
    call("mount-mode", **addr, mode="live")


def observe_all(call):
    # East: a=180, x=220. West: b=190. South: y=240.
    grow_fs(call, "a", 180, "fs-a")
    grow_fs(call, "x", 220, "fs-x")
    grow_fs(call, "b", 190, "fs-b")
    grow_fs(call, "y", 240, "fs-y")


def detach(call, node, session=1):
    return call("mount-detach", **address(node, session))


def attach(call, node, session, observed, generation=1):
    call("mount-attach", **{k: v for k, v in address(node, session).items() if k != "session"}, mode="live")
    call("filesystem-baseline", **address(node, session), receipt=f"baseline-{node}-{session}",
         observed=observed, generation=generation)


def member_names(result):
    return [item["node"] for item in result["members"]]


class MaintenanceWindowFlow(LedgerCase):
    def test_takeover_unavailable_keeps_route_and_records_no_window(self):
        call = self.call
        build(call)
        observe_all(call)
        self.assertEqual(member_names(call("route-assess", workload="app", plan="growth", check="first")),
                         ["a", "b"])
        self.assertEqual(call("route-activate", workload="app", steward="owner", check="first")["status"],
                         "route_activated")

        # Both possible replacements for the east zone are detached: no spread pair remains.
        detach(call, "x")
        detach(call, "y")
        self.assertCode(call("window-open", workload="app", steward="owner", window="w1", targets={"a": 200}),
                        "takeover_unavailable")
        serving = call("route-inspect", workload="app")
        self.assertEqual((serving["status"], serving["members"]), ("route_serving", ["a", "b"]))
        self.assertEqual(snapshot(self.path, "maintenance_windows")["maintenance_windows"], [])
        self.assertEqual(snapshot(self.path, "window_targets")["window_targets"], [])

        # Once x and y are back, the same window opens and the takeover route serves.
        attach(call, "x", 2, 220)
        attach(call, "y", 2, 240)
        opened = call("window-open", workload="app", steward="owner", window="w1", targets={"a": 200})
        self.assertEqual((opened["status"], member_names(opened)), ("maintenance_window_open", ["x", "b"]))
        self.assertEqual(opened["previous"], "first")
        self.assertEqual(call("route-inspect", workload="app")["status"], "route_serving")

    def test_window_lifecycle_excludes_nodes_until_current_session_recovers(self):
        call = self.call
        build(call)
        observe_all(call)
        call("route-assess", workload="app", plan="growth", check="first")
        call("route-activate", workload="app", steward="owner", check="first")
        # A check selected before the window opens; it must not be admitted afterwards.
        call("route-assess", workload="app", plan="growth", check="pre-pick")

        opened = call("window-open", workload="app", steward="owner", window="w1", targets={"a": 200})
        self.assertEqual((opened["status"], member_names(opened), opened["excluded"]),
                         ("maintenance_window_open", ["x", "b"], ["a"]))
        self.assertEqual(opened["takeover_check"], "w1-takeover")

        # Regular evaluation and activation now avoid the maintenance node.
        self.assertEqual(member_names(call("route-assess", workload="app", plan="growth", check="during")),
                         ["x", "b"])
        self.assertCode(call("route-activate", workload="app", steward="owner", check="pre-pick"),
                        "check_includes_maintenance_node")

        # Old session reaches 210 before the technician detaches the mount.
        grow_fs(call, "a", 210, "fs-a-old")
        detach(call, "a")
        serving = call("route-inspect", workload="app")
        self.assertEqual((serving["status"], serving["members"]), ("route_serving", ["x", "b"]))

        # b fails unexpectedly: inspection must report the selected member as lost.
        detach(call, "b")
        degraded = call("route-inspect", workload="app")
        self.assertEqual((degraded["status"], degraded["lost"], degraded["members"]),
                         ("route_degraded", ["b"], ["x", "b"]))

        # a remounts; the new session only observes 180, so the old 210 receipt cannot close the window.
        attach(call, "a", 2, 180)
        rejected = call("window-close", workload="app", steward="owner", window="w1")
        self.assertCode(rejected, "window_node_not_recovered")
        self.assertEqual(rejected["nodes"], [{"node": "a", "target": 200, "session": 2, "effective": 180}])

        # Grow the new session to the 200 target and bring it back live; closing now succeeds.
        grow_fs(call, "a", 200, "fs-a-new", session=2)
        closed = call("window-close", workload="app", steward="owner", window="w1")
        self.assertEqual(closed["status"], "maintenance_window_closed")
        # The takeover route stays in force until an explicit switch, and still shows b lost.
        still_degraded = call("route-inspect", workload="app")
        self.assertEqual((still_degraded["status"], still_degraded["lost"]), ("route_degraded", ["b"]))

        # After closing, a is eligible again; the current route remains untouched.
        after = call("route-assess", workload="app", plan="growth", check="after")
        eligible = {row["node"]: row["reason"] for row in after["candidates"]}
        self.assertEqual(eligible["a"], "eligible")
        # b is still detached, so the fresh proposal pairs east a with the south node y.
        self.assertEqual(member_names(after), ["a", "y"])
        self.assertEqual(call("route-inspect", workload="app")["check"], "w1-takeover")
        self.assertTrue(audit(self.path)["verified"], audit(self.path))

    def test_takeover_selection_is_deterministic_and_replayable(self):
        # Same priority rule (plan order, spread per zone) reproduces either replacement pair.
        for order, expected in ((("a", "x", "b", "y"), ["x", "b"]),
                                (("a", "x", "y", "b"), ["x", "y"])):
            with self.subTest(order=order):
                _, path, call = self.open_ledger()
                build(call, nodes=order)
                observe_all(call)
                first = call("route-assess", workload="app", plan="growth", check="first")
                self.assertEqual(member_names(first), ["a", expected[1]])
                call("route-activate", workload="app", steward="owner", check="first")
                opened = call("window-open", workload="app", steward="owner", window="w1",
                              targets={"a": 200})
                self.assertEqual(member_names(opened), expected)
                self.assertTrue(audit(path)["verified"])

    def test_window_contracts_one_open_per_workload_and_known_scope(self):
        call = self.call
        build(call)
        observe_all(call)
        call("node-register", node="z", zone="north", agent="agent-z", capability="online")
        call("route-assess", workload="app", plan="growth", check="first")
        call("route-activate", workload="app", steward="owner", check="first")

        self.assertCode(call("window-open", workload="app", steward="intruder", window="w1",
                             targets={"a": 200}), "wrong_steward")
        self.assertCode(call("window-open", workload="app", steward="owner", window="w1",
                             targets={"z": 200}), "window_node_outside_plan")
        self.assertCode(call("window-open", workload="app", steward="owner", window="w1",
                             targets={"a": 600}), "window_target_above_device_limit")
        self.assertCode(call("window-open", workload="app", steward="owner", window="w1",
                             targets={}), "invalid_list")

        self.assertEqual(call("window-open", workload="app", steward="owner", window="w1",
                              targets={"a": 200})["status"], "maintenance_window_open")
        self.assertCode(call("window-open", workload="app", steward="owner", window="w2",
                             targets={"a": 210}), "window_already_open")
        self.assertCode(call("window-close", workload="app", steward="owner", window="missing"),
                        "unknown_maintenance_window")

        detach(call, "a")
        self.assertCode(call("window-close", workload="app", steward="owner", window="w1"),
                        "window_node_not_recovered")
        attach(call, "a", 2, 200)
        self.assertEqual(call("window-close", workload="app", steward="owner", window="w1")["status"],
                         "maintenance_window_closed")
        # A second window is allowed once the first is closed.
        self.assertEqual(call("window-open", workload="app", steward="owner", window="w2",
                              targets={"a": 210})["status"], "maintenance_window_open")
        rows = snapshot(self.path, "maintenance_windows")["maintenance_windows"]
        self.assertEqual([(row["window_id"], row["state"]) for row in rows],
                         [("w1", "closed"), ("w2", "open")])
        targets = snapshot(self.path, "window_targets")["window_targets"]
        self.assertEqual([(row["window_id"], row["node"], row["target_size"]) for row in targets],
                         [("w1", "a", 200), ("w2", "a", 210)])

    def test_window_requires_an_active_route(self):
        call = self.call
        build(call)
        observe_all(call)
        self.assertCode(call("window-open", workload="app", steward="owner", window="w1",
                             targets={"a": 200}), "no_active_route")

    def test_multi_node_window_closes_only_when_every_target_recovers(self):
        call = self.call
        build(call)
        observe_all(call)
        call("route-assess", workload="app", plan="growth", check="first")
        call("route-activate", workload="app", steward="owner", check="first")
        # Maintaining both original members at once: x (east) and y (south) take over.
        opened = call("window-open", workload="app", steward="owner", window="w1",
                      targets={"a": 200, "b": 210})
        self.assertEqual(member_names(opened), ["x", "y"])
        self.assertEqual(opened["excluded"], ["a", "b"])
        targets = {(row["node"]): row["target_size"]
                   for row in snapshot(self.path, "window_targets")["window_targets"]}
        self.assertEqual(targets, {"a": 200, "b": 210})

        detach(call, "a")
        attach(call, "a", 2, 200)
        # b still serves from its old 190 session, below its 210 target.
        still_waiting = call("window-close", workload="app", steward="owner", window="w1")
        self.assertCode(still_waiting, "window_node_not_recovered")
        self.assertEqual([row["node"] for row in still_waiting["nodes"]], ["b"])

        detach(call, "b")
        attach(call, "b", 2, 210)
        self.assertEqual(call("window-close", workload="app", steward="owner", window="w1")["status"],
                         "maintenance_window_closed")

    def test_long_window_identifier_and_idempotent_replay(self):
        call = self.call
        build(call)
        observe_all(call)
        call("route-assess", workload="app", plan="growth", check="first")
        call("route-activate", workload="app", steward="owner", check="first")
        long_name = "w" + "0123456789" * 6 + "end"  # 64 characters, at the identifier limit
        self.assertEqual(len(long_name), 64)
        payload = {"workload": "app", "steward": "owner", "window": long_name, "targets": {"a": 200}}
        # Journal-layer idempotence: an exact repeat with the same request id replays the stored result.
        opened = dispatch(self.db, "open-1", "window-open", payload)
        self.assertEqual(opened["status"], "maintenance_window_open")
        self.assertEqual(opened["takeover_check"], long_name[:55] + "-takeover")
        self.assertEqual(dispatch(self.db, "open-1", "window-open", payload), opened)
        self.assertEqual(len(snapshot(self.path, "maintenance_windows")["maintenance_windows"]), 1)
        self.assertTrue(audit(self.path)["verified"])
