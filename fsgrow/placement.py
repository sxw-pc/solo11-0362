"""Compute route membership from local filesystem evidence and placement contract."""

from . import controller, mounts
from .store import many, one


def _candidate(db, pvc, node, minimum, excluded=frozenset()):
    mount = mounts.active(db, pvc, node["node"])
    result = {"node": node["node"], "zone": node["zone"], "session": None, "effective": None, "receipt": None}
    if node["node"] in excluded:
        return {**result, "reason": "maintenance_window"}
    if mount is None:
        return {**result, "reason": "mount_absent"}
    result.update(session=mount["session"], effective=mount["effective"])
    receipt = one(db, "SELECT receipt FROM node_receipts WHERE pvc=? AND node=? AND session=? ORDER BY rowid DESC LIMIT 1",
                  mounts.key_of(mount))
    if receipt:
        result["receipt"] = receipt["receipt"]
    if mount["mode"] != "live":
        return {**result, "reason": "mount_quiesced"}
    if receipt is None or mount["effective"] is None:
        return {**result, "reason": "filesystem_unobserved"}
    if mount["effective"] < minimum:
        return {**result, "reason": "filesystem_too_small"}
    return {**result, "reason": "eligible"}


def _select(candidates, plan):
    selected = []
    zones = set()
    for row in candidates:
        if row["reason"] != "eligible":
            continue
        zone = row["zone"]
        if plan["placement"] == "resident" and zone != plan["anchor"]:
            continue
        if plan["placement"] == "spread" and zone in zones:
            continue
        zones.add(zone)
        selected.append(row)
        if len(selected) == plan["cardinality"]:
            return selected
    return []


def evaluate(db, workload, plan, excluded=frozenset()):
    vol = controller.volume(db, workload["pvc"])
    nodes = many(db, "SELECT node_profiles.node,zone FROM plan_nodes JOIN node_profiles USING(node) "
                 "WHERE workload=? AND plan=? ORDER BY priority", (workload["workload"], plan["plan"]))
    candidates = [_candidate(db, vol["pvc"], row, plan["minimum"], excluded) for row in nodes]
    selected = _select(candidates, plan)
    return {"device_size": vol["device_size"], "device_generation": vol["generation"],
            "minimum": plan["minimum"], "members": selected, "candidates": candidates}


def still_serving(frozen, current):
    latest = {row["node"]: row for row in current["candidates"]}
    return [row["node"] for row in frozen["members"]
            if latest[row["node"]]["reason"] != "eligible" or latest[row["node"]]["session"] != row["session"]]
