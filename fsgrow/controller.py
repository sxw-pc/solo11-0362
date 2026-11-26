"""Controller geometry, request lineage, and physical resize receipts."""

from .store import one
from .validation import choices, fields, identifier, need, number

MAX_SIZE = 2**42


def capacity(value, field):
    return number(value, field, 1, MAX_SIZE)


def volume(db, pvc):
    row = one(db, "SELECT * FROM volumes WHERE pvc=?", (pvc,))
    need(row is not None, "unknown_pvc", pvc=pvc)
    return row


def register(db, data):
    fields(data, ("pvc", "device", "profile", "size", "quantum", "limit", "driver"))
    pvc = identifier(data["pvc"], "pvc")
    device = identifier(data["device"], "device")
    driver = identifier(data["driver"], "driver")
    profile = choices(data["profile"], ("online", "maintenance"), "profile")
    size = capacity(data["size"], "size")
    quantum = capacity(data["quantum"], "quantum")
    limit = capacity(data["limit"], "limit")
    need(size <= limit and size % quantum == 0 and limit % quantum == 0, "invalid_geometry")
    need(one(db, "SELECT 1 FROM volumes WHERE pvc=? OR device=?", (pvc, device)) is None, "binding_exists")
    db.execute("INSERT INTO volumes VALUES (?,?,?,?,0,?,?,?)", (pvc, device, profile, size, quantum, limit, driver))
    return {"status": "bound_baseline", "pvc": pvc, "device_size": size, "generation": 0}


def request(db, data):
    fields(data, ("pvc", "request", "target"))
    pvc = identifier(data["pvc"], "pvc")
    request_id = identifier(data["request"], "request")
    target = capacity(data["target"], "target")
    item = volume(db, pvc)
    need(target <= item["limit_size"] and target % item["quantum"] == 0, "target_outside_geometry")
    need(target > item["device_size"], "target_not_growth", device_size=item["device_size"])
    need(one(db, "SELECT 1 FROM grow_requests WHERE request=?", (request_id,)) is None, "grow_request_exists")
    old = one(db, "SELECT * FROM grow_requests WHERE pvc=? AND state='pending'", (pvc,))
    if old:
        need(target > old["target"], "target_not_increasing", pending=old["target"])
        active = one(db, "SELECT attempt FROM device_attempts WHERE request=? AND state IN ('sent','uncertain')",
                     (old["request"],))
        need(active is None, "device_evidence_unsettled", attempt=active["attempt"] if active else None)
        db.execute("UPDATE grow_requests SET state='superseded' WHERE request=?", (old["request"],))
    db.execute("INSERT INTO grow_requests VALUES (?,?,?,'pending')", (request_id, pvc, target))
    return {"status": "growth_requested", "request": request_id, "target": target,
            "superseded": old["request"] if old else None}


def _request(db, name):
    row = one(db, "SELECT * FROM grow_requests WHERE request=?", (name,))
    need(row is not None, "unknown_grow_request", request=name)
    return row


def _attempt(db, name):
    row = one(db, "SELECT * FROM device_attempts WHERE attempt=?", (name,))
    need(row is not None, "unknown_device_attempt", attempt=name)
    return row


def start(db, data):
    fields(data, ("request", "attempt", "driver"), ("previous",))
    request_id = identifier(data["request"], "request")
    attempt_id = identifier(data["attempt"], "attempt")
    driver = identifier(data["driver"], "driver")
    previous = identifier(data["previous"], "previous") if "previous" in data else None
    req = _request(db, request_id)
    vol = volume(db, req["pvc"])
    need(driver == vol["driver"], "wrong_driver")
    need(req["state"] == "pending", "grow_request_closed", state=req["state"])
    need(one(db, "SELECT 1 FROM device_attempts WHERE attempt=?", (attempt_id,)) is None, "device_attempt_exists")
    old = one(db, "SELECT * FROM device_attempts WHERE request=? ORDER BY number DESC LIMIT 1", (request_id,))
    need(previous == (old["attempt"] if old else None), "device_retry_parent_required",
         latest=old["attempt"] if old else None)
    need(not old or old["state"] in ("failed", "partial", "unchanged"), "device_evidence_unsettled",
         attempt=old["attempt"] if old else None)
    index = 1 if old is None else old["number"] + 1
    db.execute("INSERT INTO device_attempts VALUES (?,?,?,?,?,'sent',NULL)",
               (attempt_id, request_id, index, vol["generation"], vol["device_size"]))
    return {"status": "device_resize_sent", "attempt": attempt_id, "target": req["target"],
            "generation": vol["generation"], "number": index, "previous": previous}


def fail(db, data):
    fields(data, ("attempt", "driver", "reason"))
    attempt = _attempt(db, identifier(data["attempt"], "attempt"))
    req = _request(db, attempt["request"])
    vol = volume(db, req["pvc"])
    need(identifier(data["driver"], "driver") == vol["driver"], "wrong_driver")
    reason = choices(data["reason"], ("timeout", "rejected", "busy"), "reason")
    need(attempt["state"] == "sent", "device_attempt_closed", state=attempt["state"])
    state = "uncertain" if reason == "timeout" else "failed"
    db.execute("UPDATE device_attempts SET state=?,failure=? WHERE attempt=?", (state, reason, attempt["attempt"]))
    return {"status": "device_attempt_" + state, "reason": reason, "device_size": vol["device_size"]}


def record(db, data):
    fields(data, ("attempt", "receipt", "driver", "device", "observed"))
    attempt = _attempt(db, identifier(data["attempt"], "attempt"))
    req = _request(db, attempt["request"])
    vol = volume(db, req["pvc"])
    receipt = identifier(data["receipt"], "receipt")
    observed = capacity(data["observed"], "observed")
    need(identifier(data["driver"], "driver") == vol["driver"], "wrong_driver")
    need(identifier(data["device"], "device") == vol["device"], "wrong_device")
    need(attempt["state"] in ("sent", "uncertain") and req["state"] == "pending", "device_attempt_closed")
    need(attempt["generation"] == vol["generation"], "stale_device_generation")
    need(vol["device_size"] <= observed <= vol["limit_size"] and observed % vol["quantum"] == 0,
         "invalid_observed_device_size", current=vol["device_size"])
    need(one(db, "SELECT 1 FROM device_receipts WHERE receipt=?", (receipt,)) is None, "device_receipt_exists")
    state = "satisfied" if observed >= req["target"] else "partial" if observed > vol["device_size"] else "unchanged"
    generation = vol["generation"] + int(observed > vol["device_size"])
    db.execute("INSERT INTO device_receipts VALUES (?,?,?,?,?)", (receipt, attempt["attempt"], observed, generation, state))
    db.execute("UPDATE device_attempts SET state=? WHERE attempt=?", (state, attempt["attempt"]))
    db.execute("UPDATE volumes SET device_size=?,generation=? WHERE pvc=?", (observed, generation, vol["pvc"]))
    if state == "satisfied":
        db.execute("UPDATE grow_requests SET state='satisfied' WHERE request=?", (req["request"],))
    return {"status": "device_" + state, "device_size": observed, "generation": generation, "target": req["target"]}
