"""Authorized workload route contracts, readiness proposals, and activation."""

import json

from . import controller, mounts, placement
from .store import one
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
    result = placement.evaluate(db, work, plan)
    status = "route_ready" if result["members"] else "route_waiting"
    db.execute("INSERT INTO readiness_checks VALUES (?,?,?,?,?)", (check, name, plan["plan"], status, encode(result)))
    return {"status": status, "check": check, **result}


def _check(db, check):
    row = one(db, "SELECT * FROM readiness_checks WHERE check_id=?", (check,))
    need(row is not None, "unknown_readiness_check", check=check)
    return row


def activate(db, data):
    fields(data, ("workload", "steward", "check"))
    work = _steward(db, data)
    check = _check(db, identifier(data["check"], "check"))
    need(check["workload"] == work["workload"], "wrong_check_workload")
    plan = _plan(db, check["workload"], check["plan"])
    need(plan["epoch"] == work["plan_epoch"], "plan_superseded")
    need(check["state"] == "route_ready", "check_not_ready", state=check["state"])
    before = json.loads(check["evidence"])
    current = placement.evaluate(db, work, plan)
    need(before["members"] == current["members"], "route_evidence_changed",
         before=[row["node"] for row in before["members"]], after=[row["node"] for row in current["members"]])
    db.execute("INSERT INTO route_receipts VALUES (?,?,?)", (check["check_id"], work["active_check"], encode(current)))
    db.execute("UPDATE readiness_checks SET state='route_activated' WHERE check_id=?", (check["check_id"],))
    db.execute("UPDATE rollout_workloads SET active_check=? WHERE workload=?", (check["check_id"], work["workload"]))
    return {"status": "route_activated", "check": check["check_id"], "previous": work["active_check"],
            "members": current["members"]}


def inspect(db, data):
    fields(data, ("workload",))
    work = _workload(db, identifier(data["workload"], "workload"))
    if work["active_check"] is None:
        return {"status": "no_active_route", "members": []}
    check = _check(db, work["active_check"])
    plan = _plan(db, check["workload"], check["plan"])
    receipt = one(db, "SELECT evidence FROM route_receipts WHERE check_id=?", (check["check_id"],))
    frozen = json.loads(receipt["evidence"])
    current = placement.evaluate(db, work, plan)
    lost = placement.still_serving(frozen, current)
    return {"status": "route_degraded" if lost else "route_serving", "check": check["check_id"],
            "lost": lost, "members": [row["node"] for row in frozen["members"]]}
