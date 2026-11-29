"""Separate controller, node, and rollout command interfaces."""

from . import controller, mounts, resize, rollout

COMMANDS = {
    "volume-register": controller.register,
    "grow-request": controller.request,
    "device-start": controller.start,
    "device-fail": controller.fail,
    "device-record": controller.record,
    "node-register": mounts.register,
    "mount-attach": mounts.attach,
    "mount-detach": mounts.detach,
    "mount-mode": mounts.set_mode,
    "filesystem-baseline": mounts.baseline,
    "filesystem-start": resize.start,
    "filesystem-fail": resize.fail,
    "filesystem-observe": resize.observe,
    "workload-register": rollout.register,
    "plan-authorize": rollout.authorize,
    "route-assess": rollout.assess,
    "route-activate": rollout.activate,
    "route-inspect": rollout.inspect,
    "window-open": rollout.open_window,
    "window-close": rollout.close_window,
}
PROJECTIONS = (
    "volumes", "grow_requests", "device_attempts", "device_receipts", "node_profiles", "mounts",
    "filesystem_attempts", "node_receipts", "rollout_workloads", "rollout_plans", "plan_nodes",
    "readiness_checks", "route_receipts", "maintenance_windows", "window_targets",
)
