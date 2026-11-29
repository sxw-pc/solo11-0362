CREATE TABLE volumes (
    pvc TEXT PRIMARY KEY, device TEXT NOT NULL UNIQUE, profile TEXT NOT NULL,
    device_size INTEGER NOT NULL, generation INTEGER NOT NULL, quantum INTEGER NOT NULL,
    limit_size INTEGER NOT NULL, driver TEXT NOT NULL
);
CREATE TABLE grow_requests (
    request TEXT PRIMARY KEY, pvc TEXT NOT NULL REFERENCES volumes(pvc), target INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','satisfied','superseded'))
);
CREATE UNIQUE INDEX active_grow ON grow_requests(pvc) WHERE state='pending';
CREATE TABLE device_attempts (
    attempt TEXT PRIMARY KEY, request TEXT NOT NULL REFERENCES grow_requests(request),
    number INTEGER NOT NULL, generation INTEGER NOT NULL, start_size INTEGER NOT NULL, state TEXT NOT NULL,
    failure TEXT, UNIQUE(request,number)
);
CREATE TABLE device_receipts (
    receipt TEXT PRIMARY KEY, attempt TEXT NOT NULL UNIQUE REFERENCES device_attempts(attempt),
    observed_size INTEGER NOT NULL, generation INTEGER NOT NULL, disposition TEXT NOT NULL
);
CREATE TABLE node_profiles (
    node TEXT PRIMARY KEY, zone TEXT NOT NULL, agent TEXT NOT NULL, capability TEXT NOT NULL
);
CREATE TABLE mounts (
    pvc TEXT NOT NULL REFERENCES volumes(pvc), node TEXT NOT NULL REFERENCES node_profiles(node),
    session INTEGER NOT NULL, mode TEXT NOT NULL, state TEXT NOT NULL, effective INTEGER,
    PRIMARY KEY(pvc,node,session)
);
CREATE UNIQUE INDEX live_mount ON mounts(pvc,node) WHERE state='attached';
CREATE TABLE filesystem_attempts (
    attempt TEXT PRIMARY KEY, pvc TEXT NOT NULL, node TEXT NOT NULL, session INTEGER NOT NULL,
    generation INTEGER NOT NULL, target INTEGER NOT NULL, effective_before INTEGER NOT NULL,
    state TEXT NOT NULL, failure TEXT, previous TEXT REFERENCES filesystem_attempts(attempt),
    FOREIGN KEY(pvc,node,session) REFERENCES mounts(pvc,node,session)
);
CREATE UNIQUE INDEX unsettled_fs ON filesystem_attempts(pvc,node,session) WHERE state IN ('dispatched','uncertain');
CREATE TABLE node_receipts (
    receipt TEXT PRIMARY KEY, pvc TEXT NOT NULL, node TEXT NOT NULL, session INTEGER NOT NULL,
    attempt TEXT UNIQUE REFERENCES filesystem_attempts(attempt), effective INTEGER NOT NULL, generation INTEGER NOT NULL,
    disposition TEXT NOT NULL, FOREIGN KEY(pvc,node,session) REFERENCES mounts(pvc,node,session)
);
CREATE TABLE rollout_workloads (
    workload TEXT PRIMARY KEY, pvc TEXT NOT NULL REFERENCES volumes(pvc), steward TEXT NOT NULL,
    active_check TEXT, plan_epoch INTEGER NOT NULL
);
CREATE TABLE rollout_plans (
    workload TEXT NOT NULL REFERENCES rollout_workloads(workload), plan TEXT NOT NULL, epoch INTEGER NOT NULL,
    minimum INTEGER NOT NULL, placement TEXT NOT NULL, anchor TEXT, cardinality INTEGER NOT NULL,
    PRIMARY KEY(workload,plan), UNIQUE(workload,epoch)
);
CREATE TABLE plan_nodes (
    workload TEXT NOT NULL, plan TEXT NOT NULL, node TEXT NOT NULL REFERENCES node_profiles(node),
    priority INTEGER NOT NULL, PRIMARY KEY(workload,plan,node), UNIQUE(workload,plan,priority),
    FOREIGN KEY(workload,plan) REFERENCES rollout_plans(workload,plan)
);
CREATE TABLE readiness_checks (
    check_id TEXT PRIMARY KEY, workload TEXT NOT NULL, plan TEXT NOT NULL, state TEXT NOT NULL, evidence TEXT NOT NULL,
    FOREIGN KEY(workload,plan) REFERENCES rollout_plans(workload,plan)
);
CREATE TABLE route_receipts (
    check_id TEXT PRIMARY KEY REFERENCES readiness_checks(check_id), previous TEXT REFERENCES readiness_checks(check_id),
    evidence TEXT NOT NULL
);
CREATE TABLE maintenance_windows (
    window_id TEXT PRIMARY KEY, workload TEXT NOT NULL, plan TEXT NOT NULL, state TEXT NOT NULL,
    takeover_check TEXT REFERENCES readiness_checks(check_id),
    FOREIGN KEY(workload,plan) REFERENCES rollout_plans(workload,plan)
);
CREATE UNIQUE INDEX open_window ON maintenance_windows(workload) WHERE state='open';
CREATE TABLE window_targets (
    window_id TEXT NOT NULL REFERENCES maintenance_windows(window_id), node TEXT NOT NULL,
    target_size INTEGER NOT NULL, PRIMARY KEY(window_id,node)
);
