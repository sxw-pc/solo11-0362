"""Authorized workload route contracts, readiness proposals, and activation."""

import json

from . import controller, mounts, placement
from .store import many, one
from .validation import choices, encode, fields, identifier, need, number, sequence, unique


def _workload(db, name):
    row = one(db, "SELECT * FROM rollout_workloads WHERE workload=?", (name,))
    need(row is not None, "unknown_workload", workload=name)
    return row


def _steward(db, data):
    work = _workload(db, identifier(data["workload"], "workload"))
    need(identifier(data["steward"], "steward") == work["steward"], "wrong_steward")
    return work


def _plan(db, workload, plan):
    row = one(db, "SELECT * FROM rollout_plans WHERE workload=? AND plan=?", (workload, plan))
    need(row is not None, "unknown_rollout_plan", plan=plan)
    return row


def _open_window(db, workload):
    return one(db, "SELECT * FROM maintenance_windows WHERE workload=? AND state='open'", (workload,))


def _excluded_nodes(db, workload):
    return {row["node"] for row in many(
        db, "SELECT node FROM maintenance_windows JOIN window_targets USING(window_id) "
            "WHERE maintenance_windows.workload=? AND state='open'", (workload,))}


def _window(db, window_id):
    row = one(db, "SELECT * FROM maintenance_windows WHERE window_id=?", (window_id,))
    need(row is not None, "unknown_maintenance_window", window=window_id)
    return row


def _targets(db, window_id):
    return many(db, "SELECT node,target_size FROM window_targets WHERE window_id=? ORDER BY node", (window_id,))


def _takeover_check_id(window_id):
    # Keep the synthetic check inside the 64-character identifier grammar.
    return window_id[:55] + "-takeover"


def register(db, data):
    fields(data, ("workload", "pvc", "steward"))
    name = identifier(data["workload"], "workload")
    pvc = identifier(data["pvc"], "pvc")
    steward = identifier(data["steward"], "steward")
    controller.volume(db, pvc)
    need(one(db, "SELECT 1 FROM rollout_workloads WHERE workload=?", (name,)) is None, "workload_exists")
    db.execute("INSERT INTO rollout_workloads VALUES (?,?,?,NULL,0)", (name, pvc, steward))
    return {"status": "workload_registered", "workload": name}


def authorize(db, data):
    fields(data, ("workload", "steward", "plan", "base", "minimum", "placement", "cardinality", "nodes"), ("anchor",))
    work = _steward(db, data)
    name = work["workload"]
    plan = identifier(data["plan"], "plan")
    base = number(data["base"], "base")
    need(base == work["plan_epoch"], "stale_plan_epoch", current=work["plan_epoch"])
    need(one(db, "SELECT 1 FROM rollout_plans WHERE workload=? AND plan=?", (name, plan)) is None, "plan_exists")
    mode = choices(data["placement"], ("spread", "resident"), "placement")
    need((mode == "resident") == ("anchor" in data), "invalid_placement_anchor")
    anchor = identifier(data["anchor"], "anchor") if "anchor" in data else None
    hosts = unique([identifier(host, "node") for host in sequence(data["nodes"], "nodes", 2, 32)], "nodes")
    cardinality = number(data["cardinality"], "cardinality", 2, len(hosts))
    minimum = controller.capacity(data["minimum"], "minimum")
    vol = controller.volume(db, work["pvc"])
    need(minimum <= vol["limit_size"], "minimum_above_device_limit")
    zones = [mounts.node(db, host)["zone"] for host in hosts]
    places = len(set(zones)) if mode == "spread" else zones.count(anchor)
    need(places >= cardinality, "unrealizable_topology", places=places)
    epoch = base + 1
    db.execute("INSERT INTO rollout_plans VALUES (?,?,?,?,?,?,?)", (name, plan, epoch, minimum, mode, anchor, cardinality))
    db.executemany("INSERT INTO plan_nodes VALUES (?,?,?,?)", [(name, plan, host, index) for index, host in enumerate(hosts)])
    db.execute("UPDATE rollout_workloads SET plan_epoch=? WHERE workload=?", (epoch, name))
    return {"status": "rollout_plan_authorized", "plan": plan, "epoch": epoch}


def assess(db, data):
    fields(data, ("workload", "plan", "check"))
    name = identifier(data["workload"], "workload")
    work = _workload(db, name)
    plan = _plan(db, name, identifier(data["plan"], "plan"))
    check = identifier(data["check"], "check")
    need(plan["epoch"] == work["plan_epoch"], "plan_superseded")
    need(one(db, "SELECT 1 FROM readiness_checks WHERE check_id=?", (check,)) is None, "check_exists")
    result = placement.evaluate(db, work, plan, _excluded_nodes(db, name))
    status = "route_ready" if result["members"] else "route_waiting"
    db.execute("INSERT INTO readiness_checks VALUES (?,?,?,?,?)", (check, name, plan["plan"], status, encode(result)))
    return {"status": status, "check": check, **result}


def _check(db, check):
    row = one(db, "SELECT * FROM readiness_checks WHERE check_id=?", (check,))
    need(row is not None, "unknown_readiness_check", check=check)
    return row


def _commit_route(db, work, check_id, plan, evidence):
    db.execute("INSERT INTO route_receipts VALUES (?,?,?)", (check_id, work["active_check"], encode(evidence)))
    db.execute("UPDATE rollout_workloads SET active_check=? WHERE workload=?", (check_id, work["workload"]))


def activate(db, data):
    fields(data, ("workload", "steward", "check"))
    work = _steward(db, data)
    check = _check(db, identifier(data["check"], "check"))
    need(check["workload"] == work["workload"], "wrong_check_workload")
    plan = _plan(db, check["workload"], check["plan"])
    need(plan["epoch"] == work["plan_epoch"], "plan_superseded")
    need(check["state"] == "route_ready", "check_not_ready", state=check["state"])
    excluded = _excluded_nodes(db, work["workload"])
    before = json.loads(check["evidence"])
    need(not any(row["node"] in excluded for row in before["members"]), "check_includes_maintenance_node",
         nodes=[row["node"] for row in before["members"] if row["node"] in excluded])
    current = placement.evaluate(db, work, plan, excluded)
    need(before["members"] == current["members"], "route_evidence_changed",
         before=[row["node"] for row in before["members"]], after=[row["node"] for row in current["members"]])
    _commit_route(db, work, check["check_id"], plan, current)
    db.execute("UPDATE readiness_checks SET state='route_activated' WHERE check_id=?", (check["check_id"],))
    return {"status": "route_activated", "check": check["check_id"], "previous": work["active_check"],
            "members": current["members"]}


def open_window(db, data):
    """Quiesce traffic away from maintenance nodes inside one atomic operation.

    The effective plan (the plan behind the active route) supplies node scope,
    placement, cardinality and minimum. A replacement route is evaluated with the
    maintenance nodes excluded; if the contract cannot be met, nothing is recorded
    and the current route stays in force.
    """
    fields(data, ("workload", "steward", "window", "targets"))
    work = _steward(db, data)
    window_id = identifier(data["window"], "window")
    need(one(db, "SELECT 1 FROM maintenance_windows WHERE window_id=?", (window_id,)) is None, "window_exists")
    need(_open_window(db, work["workload"]) is None, "window_already_open")
    need(work["active_check"] is not None, "no_active_route")
    active_check = _check(db, work["active_check"])
    plan = _plan(db, work["workload"], active_check["plan"])
    need(isinstance(data["targets"], dict), "expected_object")
    need(1 <= len(data["targets"]) <= 32, "invalid_list", field="targets")
    vol = controller.volume(db, work["pvc"])
    targets = {}
    plan_hosts = {row["node"] for row in many(
        db, "SELECT node FROM plan_nodes WHERE workload=? AND plan=?", (work["workload"], plan["plan"]))}
    for host, target in data["targets"].items():
        node_id = identifier(host, "node")
        need(node_id in plan_hosts, "window_node_outside_plan", node=node_id)
        size = controller.capacity(target, "target")
        need(size <= vol["limit_size"], "window_target_above_device_limit", node=node_id)
        need(node_id not in targets, "duplicate_value", field="targets")
        targets[node_id] = size
    excluded = set(targets)
    replacement = placement.evaluate(db, work, plan, excluded)
    need(bool(replacement["members"]), "takeover_unavailable")
    takeover_check = _takeover_check_id(window_id)
    need(one(db, "SELECT 1 FROM readiness_checks WHERE check_id=?", (takeover_check,)) is None, "check_exists")
    db.execute("INSERT INTO readiness_checks VALUES (?,?,?,?,?)",
               (takeover_check, work["workload"], plan["plan"], "route_activated", encode(replacement)))
    _commit_route(db, work, takeover_check, plan, replacement)
    db.execute("INSERT INTO maintenance_windows VALUES (?,?,?,?,?)",
               (window_id, work["workload"], plan["plan"], "open", takeover_check))
    db.executemany("INSERT INTO window_targets VALUES (?,?,?)",
                   [(window_id, host, size) for host, size in sorted(targets.items())])
    return {"status": "maintenance_window_open", "window": window_id, "takeover_check": takeover_check,
            "previous": active_check["check_id"], "excluded": sorted(excluded),
            "members": replacement["members"]}


def close_window(db, data):
    """Close once every maintenance node is live again in its current session.

    The current mount session must report an effective size at or above the
    declared target. Older sessions and stale receipts never qualify. The
    replacement route remains in force until an explicit route activation.
    """
    fields(data, ("workload", "steward", "window"))
    work = _steward(db, data)
    window_id = identifier(data["window"], "window")
    window = _window(db, window_id)
    need(window["workload"] == work["workload"], "wrong_window_workload")
    need(window["state"] == "open", "window_not_open", state=window["state"])
    waiting = []
    for row in _targets(db, window_id):
        host, target = row["node"], row["target_size"]
        observed = mounts.current_observation(db, work["pvc"], host)
        if observed is None or observed["effective"] < target:
            waiting.append({"node": host, "target": target,
                            "session": observed["session"] if observed else None,
                            "effective": observed["effective"] if observed else None})
    need(not waiting, "window_node_not_recovered", nodes=waiting)
    db.execute("UPDATE maintenance_windows SET state='closed' WHERE window_id=?", (window_id,))
    return {"status": "maintenance_window_closed", "window": window_id,
            "route_check": work["active_check"], "members": json.loads(
                one(db, "SELECT evidence FROM route_receipts WHERE check_id=?", (work["active_check"],))["evidence"])["members"]}


def inspect(db, data):
    fields(data, ("workload",))
    work = _workload(db, identifier(data["workload"], "workload"))
    if work["active_check"] is None:
        return {"status": "no_active_route", "members": []}
    check = _check(db, work["active_check"])
    plan = _plan(db, check["workload"], check["plan"])
    receipt = one(db, "SELECT evidence FROM route_receipts WHERE check_id=?", (check["check_id"],))
    frozen = json.loads(receipt["evidence"])
    current = placement.evaluate(db, work, plan, _excluded_nodes(db, work["workload"]))
    lost = placement.still_serving(frozen, current)
    return {"status": "route_degraded" if lost else "route_serving", "check": check["check_id"],
            "lost": lost, "members": [row["node"] for row in frozen["members"]]}
