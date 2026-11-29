"""Node identities, mount epochs, and effective capacity observations."""

from . import controller
from .store import one
from .validation import choices, fields, identifier, need, number

MODES = ("live", "quiesced")


def node(db, name):
    row = one(db, "SELECT * FROM node_profiles WHERE node=?", (name,))
    need(row is not None, "unknown_node", node=name)
    return row


def register(db, data):
    fields(data, ("node", "zone", "agent", "capability"))
    name = identifier(data["node"], "node")
    zone = identifier(data["zone"], "zone")
    agent = identifier(data["agent"], "agent")
    capability = choices(data["capability"], ("online", "offline"), "capability")
    need(one(db, "SELECT 1 FROM node_profiles WHERE node=?", (name,)) is None, "node_exists")
    db.execute("INSERT INTO node_profiles VALUES (?,?,?,?)", (name, zone, agent, capability))
    return {"status": "node_registered", "node": name, "zone": zone}


def active(db, pvc, host):
    return one(db, "SELECT * FROM mounts WHERE pvc=? AND node=? AND state='attached'", (pvc, host))


def current_observation(db, pvc, host):
    """Live effective size observed in the currently attached session, or None.

    A detached mount or a fresh attachment without its own receipt never counts:
    evidence left behind by an earlier session must not close a maintenance window.
    """
    mount = active(db, pvc, host)
    if mount is None or mount["mode"] != "live":
        return None
    receipt = one(db, "SELECT effective FROM node_receipts WHERE pvc=? AND node=? AND session=? "
                      "ORDER BY rowid DESC LIMIT 1", key_of(mount))
    if receipt is None:
        return None
    return {"session": mount["session"], "effective": receipt["effective"]}


def require_active(db, pvc, host, session):
    mount = active(db, pvc, host)
    need(mount is not None and mount["session"] == session, "stale_mount_session",
         active=mount["session"] if mount else None)
    return mount


def addressed(db, data):
    pvc = identifier(data["pvc"], "pvc")
    host = identifier(data["node"], "node")
    agent = identifier(data["agent"], "agent")
    vol = controller.volume(db, pvc)
    profile = node(db, host)
    need(profile["agent"] == agent, "wrong_node_agent", node=host)
    return vol, profile


def attach(db, data):
    fields(data, ("pvc", "node", "agent", "mode"))
    vol, host = addressed(db, data)
    mode = choices(data["mode"], MODES, "mode")
    key = (vol["pvc"], host["node"])
    need(active(db, *key) is None, "mount_still_attached")
    generation = one(db, "SELECT COALESCE(MAX(session),0) AS last FROM mounts WHERE pvc=? AND node=?", key)["last"] + 1
    db.execute("INSERT INTO mounts VALUES (?,?,?,?,'attached',NULL)", (*key, generation, mode))
    return {"status": "mount_attached", "node": host["node"], "session": generation, "effective": None}


def key_of(mount):
    return mount["pvc"], mount["node"], mount["session"]


def context(db, data):
    vol, host = addressed(db, data)
    mount = require_active(db, vol["pvc"], host["node"], number(data["session"], "session", 1))
    return vol, host, mount


def detach(db, data):
    fields(data, ("pvc", "node", "agent", "session"))
    _, _, mount = context(db, data)
    key = key_of(mount)
    db.execute("UPDATE mounts SET state='detached' WHERE pvc=? AND node=? AND session=?", key)
    closed = db.execute("UPDATE filesystem_attempts SET state='abandoned' WHERE pvc=? AND node=? AND session=? "
                        "AND state IN ('dispatched','uncertain')", key)
    return {"status": "mount_detached", "session": mount["session"], "abandoned_attempts": closed.rowcount}


def set_mode(db, data):
    fields(data, ("pvc", "node", "agent", "session", "mode"))
    _, _, mount = context(db, data)
    mode = choices(data["mode"], MODES, "mode")
    key = key_of(mount)
    need(one(db, "SELECT attempt FROM filesystem_attempts WHERE pvc=? AND node=? AND session=? "
                 "AND state IN ('dispatched','uncertain')", key) is None, "filesystem_evidence_unsettled")
    db.execute("UPDATE mounts SET mode=? WHERE pvc=? AND node=? AND session=?", (mode, *key))
    return {"status": "mount_mode_set", "mode": mode, "session": mount["session"]}


def applied_receipt(db, vol, mount, receipt, observed, disposition, attempt=None):
    need(one(db, "SELECT 1 FROM node_receipts WHERE receipt=?", (receipt,)) is None, "node_receipt_exists")
    low = mount["effective"] or 1
    need(low <= observed <= vol["device_size"], "invalid_observed_filesystem_size",
         minimum=low, device_size=vol["device_size"])
    key = key_of(mount)
    db.execute("INSERT INTO node_receipts VALUES (?,?,?,?,?,?,?,?)", (receipt, *key, attempt, observed, vol["generation"], disposition))
    db.execute("UPDATE mounts SET effective=? WHERE pvc=? AND node=? AND session=?", (observed, *key))


def baseline(db, data):
    fields(data, ("pvc", "node", "agent", "session", "receipt", "observed", "generation"))
    vol, _, mount = context(db, data)
    receipt = identifier(data["receipt"], "receipt")
    need(mount["effective"] is None, "baseline_already_present")
    need(number(data["generation"], "generation") == vol["generation"], "stale_device_generation")
    observed = controller.capacity(data["observed"], "observed")
    applied_receipt(db, vol, mount, receipt, observed, "baseline")
    return {"status": "filesystem_baseline", "session": mount["session"], "effective": observed}
