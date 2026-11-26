"""Fenced filesystem increments and evidence-led retries."""

from . import controller, mounts
from .store import one
from .validation import choices, fields, identifier, need, number


def _attempt(db, name):
    row = one(db, "SELECT * FROM filesystem_attempts WHERE attempt=?", (name,))
    need(row is not None, "unknown_filesystem_attempt", attempt=name)
    return row


def start(db, data):
    fields(data, ("pvc", "node", "agent", "session", "attempt", "target"), ("previous",))
    vol, host, mount = mounts.context(db, data)
    attempt = identifier(data["attempt"], "attempt")
    previous = identifier(data["previous"], "previous") if "previous" in data else None
    target = controller.capacity(data["target"], "target")
    need(mount["effective"] is not None, "filesystem_baseline_required")
    need(target > mount["effective"], "filesystem_already_large_enough", effective=mount["effective"])
    need(target <= vol["device_size"], "device_capacity_insufficient", device_size=vol["device_size"])
    need((vol["profile"] == host["capability"] == "online") or mount["mode"] == "quiesced",
         "mount_must_quiesce")
    key = mounts.key_of(mount)
    old = one(db, "SELECT * FROM filesystem_attempts WHERE pvc=? AND node=? AND session=? ORDER BY rowid DESC LIMIT 1", key)
    need(previous == (old["attempt"] if old else None), "filesystem_retry_parent_required",
         latest=old["attempt"] if old else None)
    need(not old or old["state"] not in ("dispatched", "uncertain"), "filesystem_evidence_unsettled",
         attempt=old["attempt"] if old else None)
    need(one(db, "SELECT 1 FROM filesystem_attempts WHERE attempt=?", (attempt,)) is None, "filesystem_attempt_exists")
    db.execute("INSERT INTO filesystem_attempts VALUES (?,?,?,?,?,?,?,'dispatched',NULL,?)",
               (attempt, *key, vol["generation"], target, mount["effective"], previous))
    return {"status": "filesystem_resize_sent", "attempt": attempt, "previous": previous, "target": target,
            "device_size": vol["device_size"], "generation": vol["generation"], "session": mount["session"]}


def _own_attempt(db, data):
    attempt = _attempt(db, identifier(data["attempt"], "attempt"))
    host = mounts.node(db, attempt["node"])
    need(identifier(data["agent"], "agent") == host["agent"], "wrong_node_agent")
    mount = mounts.require_active(db, attempt["pvc"], attempt["node"], attempt["session"])
    return attempt, mount


def fail(db, data):
    fields(data, ("attempt", "agent", "reason"))
    attempt, mount = _own_attempt(db, data)
    reason = choices(data["reason"], ("timeout", "busy", "unsupported"), "reason")
    need(attempt["state"] == "dispatched", "filesystem_attempt_closed", state=attempt["state"])
    state = "uncertain" if reason == "timeout" else "failed"
    db.execute("UPDATE filesystem_attempts SET state=?,failure=? WHERE attempt=?", (state, reason, attempt["attempt"]))
    return {"status": "filesystem_" + state, "effective": mount["effective"], "reason": reason}


def observe(db, data):
    fields(data, ("attempt", "agent", "receipt", "observed", "generation", "evidence"))
    attempt, mount = _own_attempt(db, data)
    need(attempt["state"] in ("dispatched", "uncertain"), "filesystem_attempt_closed", state=attempt["state"])
    volume = controller.volume(db, mount["pvc"])
    receipt = identifier(data["receipt"], "receipt")
    observed = controller.capacity(data["observed"], "observed")
    generation = number(data["generation"], "generation")
    evidence = choices(data["evidence"], ("completion", "probe"), "evidence")
    need(generation == volume["generation"], "stale_device_generation", current=volume["generation"])
    need(evidence == "probe" or generation == attempt["generation"], "fresh_probe_required")
    need(evidence == "probe" or observed <= attempt["target"], "completion_above_target")
    state = "satisfied" if observed >= attempt["target"] else "partial" if observed > mount["effective"] else "unchanged"
    mounts.applied_receipt(db, volume, mount, receipt, observed, f"{evidence}_{state}", attempt["attempt"])
    db.execute("UPDATE filesystem_attempts SET state=? WHERE attempt=?", (state, attempt["attempt"]))
    return {"status": "filesystem_" + state, "effective": observed, "target": attempt["target"],
            "evidence": evidence, "generation": generation, "session": mount["session"]}
