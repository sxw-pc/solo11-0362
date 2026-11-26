"""Grow an existing device, reconcile node outcomes, and activate a ready pair."""

from .audit import demo_outputs
from .store import dispatch, one
from .validation import need

PVC = "data"
VOLUME = {"pvc": PVC, "device": "disk", "driver": "driver", "size": 100, "quantum": 10, "limit": 500}
NODES = {"a": "east", "b": "east", "c": "west"}


def addresses(node, session=1):
    return {"pvc": PVC, "node": node, "agent": f"agent-{node}", "session": session}


def attach(call, node, observed=None, generation=0, session=1, mode="live"):
    args = addresses(node, session)
    result = call("mount-attach", mode=mode, **{key: value for key, value in args.items() if key != "session"})
    if observed is not None:
        call("filesystem-baseline", **args, receipt=f"baseline-{node}-{session}", observed=observed, generation=generation)
    return result


def setup(call, profile="online", nodes=NODES):
    call("volume-register", profile=profile, **VOLUME)
    for node, zone in nodes.items():
        call("node-register", node=node, zone=zone, agent=f"agent-{node}", capability="online")
        attach(call, node, observed=100)
    call("workload-register", workload="app", pvc=PVC, steward="owner")


def plan(call, mode="spread", epoch=0, minimum=180, name="growth"):
    location = {"anchor": "east"} if mode == "resident" else {}
    return call("plan-authorize", workload="app", steward="owner", plan=name, base=epoch, minimum=minimum,
                placement=mode, cardinality=2, nodes=list(NODES), **location)


def start_device(call, attempt="grow-1", request="r1", target=200):
    call("grow-request", pvc=PVC, request=request, target=target)
    return call("device-start", request=request, attempt=attempt, driver="driver")


def record_device(call, attempt, size, receipt=None):
    return call("device-record", attempt=attempt, receipt=receipt or f"receipt-{attempt}", driver="driver", device="disk", observed=size)


def start_fs(call, node, attempt, size, session=1, **extra):
    return call("filesystem-start", **addresses(node, session), attempt=attempt, target=size, **extra)


def observe_fs(call, node, attempt, size, generation=1, evidence="completion", receipt=None):
    return call("filesystem-observe", agent=f"agent-{node}", attempt=attempt, receipt=receipt or f"receipt-{attempt}",
                observed=size, generation=generation, evidence=evidence)


def assess(call, check, name="growth"):
    return call("route-assess", workload="app", plan=name, check=check)


def activate(call, check):
    return call("route-activate", workload="app", steward="owner", check=check)


def demo(db):
    need(one(db, "SELECT last_seq FROM command_tip WHERE singleton=1")["last_seq"] == 0, "demo_requires_empty_ledger")
    serial = 0

    def call(kind, **data):
        nonlocal serial
        serial += 1
        return dispatch(db, f"demo-{serial:03}", kind, data)

    setup(call)
    plan(call)
    start_device(call)
    call("device-fail", attempt="grow-1", driver="driver", reason="timeout")
    call("device-start", request="r1", attempt="premature", driver="driver", previous="grow-1")
    record_device(call, "grow-1", 150)
    call("device-start", request="r1", attempt="grow-2", driver="driver", previous="grow-1")
    record_device(call, "grow-2", 200)
    assess(call, "device-only")
    start_fs(call, "a", "a-try1", 200)
    call("filesystem-fail", attempt="a-try1", agent="agent-a", reason="timeout")
    observe_fs(call, "a", "a-try1", 150, generation=2, evidence="probe")
    start_fs(call, "a", "a-try2", 200, previous="a-try1")
    observe_fs(call, "a", "a-try2", 200, generation=2)
    start_fs(call, "c", "c-try1", 200)
    observe_fs(call, "c", "c-try1", 190, generation=2)
    assess(call, "ready")
    activate(call, "ready")
    call("mount-detach", **addresses("c"))
    call("route-inspect", workload="app")
    attach(call, "c", observed=195, generation=2, session=2)
    assess(call, "replacement")
    activate(call, "replacement")
    call("route-inspect", workload="app")
    return {"commands": serial, "outcomes": demo_outputs(db)}
