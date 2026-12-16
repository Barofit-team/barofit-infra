"""Pure preflight checks; never bypass disruption budgets or PVC protections."""


from decimal import Decimal


def cpu_millicores(value):
    value = str(value)
    for suffix, scale in (
        ("n", Decimal("0.000001")),
        ("u", Decimal("0.001")),
        ("m", Decimal(1)),
    ):
        if value.endswith(suffix):
            return Decimal(value[: -len(suffix)]) * scale
    return Decimal(value) * 1000


def memory_bytes(value):
    value = str(value)
    for suffix, scale in (
        ("Ei", 2**60),
        ("Pi", 2**50),
        ("Ti", 2**40),
        ("Gi", 2**30),
        ("Mi", 2**20),
        ("Ki", 2**10),
        ("E", 10**18),
        ("P", 10**15),
        ("T", 10**12),
        ("G", 10**9),
        ("M", 10**6),
        ("k", 10**3),
    ):
        if value.endswith(suffix):
            return Decimal(value[: -len(suffix)]) * scale
    return Decimal(value)


def pod_requests(pod):
    # Conservative: count every init request with regular containers, including native sidecars.
    containers = pod["spec"].get("containers", []) + pod["spec"].get(
        "initContainers", []
    )
    cpu = sum(
        cpu_millicores(c.get("resources", {}).get("requests", {}).get("cpu", "0"))
        for c in containers
    )
    memory = sum(
        memory_bytes(c.get("resources", {}).get("requests", {}).get("memory", "0"))
        for c in containers
    )
    overhead = pod["spec"].get("overhead", {})
    return cpu + cpu_millicores(overhead.get("cpu", "0")), memory + memory_bytes(
        overhead.get("memory", "0")
    )


def check_placement_headroom(other_nodes, pods, moving):
    active = [
        p
        for p in pods["items"]
        if p["status"].get("phase") not in ("Succeeded", "Failed")
    ]
    free = {}
    for n in other_nodes:
        name = n["metadata"]["name"]
        if any(
            t["effect"] in ("NoSchedule", "NoExecute")
            for t in n["spec"].get("taints", [])
        ):
            continue
        bound = [p for p in active if p["spec"].get("nodeName") == name]
        requests = [pod_requests(p) for p in bound]
        free[name] = {
            "cpu": cpu_millicores(n["status"]["allocatable"]["cpu"])
            - sum(r[0] for r in requests),
            "memory": memory_bytes(n["status"]["allocatable"]["memory"])
            - sum(r[1] for r in requests),
            "slots": int(n["status"]["allocatable"]["pods"]) - len(bound),
        }
    placement = []
    # Reserve largest Pods first; an aggregate free-slot count cannot prove feasibility.
    for pod in sorted(moving, key=lambda p: pod_requests(p), reverse=True):
        cpu, memory = pod_requests(pod)
        app = pod["metadata"].get("labels", {}).get("app.kubernetes.io/name")
        forbidden = {
            p["spec"].get("nodeName")
            for p in active
            if app in ("gateway", "workout-service")
            and p["metadata"].get("labels", {}).get("app.kubernetes.io/name") == app
        }
        # Leave room for concurrent controller/core-Pod rescheduling; a best-case packing
        # plan alone failed in the real six-node trial.
        critical = app in ("gateway", "workout-service")
        cpu_buffer = 100 if critical else 0
        memory_buffer = 64 * 2**20 if critical else 0
        slot_buffer = 1 if critical else 0
        fit = [
            name
            for name, f in free.items()
            if name not in forbidden
            and f["slots"] >= 1 + slot_buffer
            and f["cpu"] >= cpu + cpu_buffer
            and f["memory"] >= memory + memory_buffer
        ]
        if not fit:
            raise ValueError(
                "No CPU/memory/slot/anti-affinity headroom for "
                + pod["metadata"]["name"]
                + "; prepare maintenance capacity before cordon"
            )
        selected = max(fit, key=lambda name: free[name]["cpu"])
        free[selected]["cpu"] -= cpu + cpu_buffer
        free[selected]["memory"] -= memory + memory_buffer
        free[selected]["slots"] -= 1 + slot_buffer
        placement.append(
            {
                "pod": pod["metadata"]["name"],
                "candidateNode": selected,
                "cpuMillicores": float(cpu),
                "memoryBytes": int(memory),
            }
        )
    return placement


def preflight(node, nodes, pods, resources):
    if node["spec"].get("unschedulable"):
        raise ValueError("Target already cordoned; refusing to assume ownership")
    if not any(
        c["type"] == "Ready" and c["status"] == "True"
        for c in node["status"]["conditions"]
    ):
        raise ValueError("Target node is not Ready")
    target = node["metadata"]["name"]
    on_node = [
        x
        for x in pods["items"]
        if x["spec"].get("nodeName") == target
        and x["status"].get("phase") not in ("Succeeded", "Failed")
    ]
    if any(
        "persistentVolumeClaim" in v
        for p in on_node
        for v in p["spec"].get("volumes", [])
    ):
        raise ValueError("Target has PVC-backed pods; choose another node")
    if any(
        p["metadata"]["labels"].get("barofit.io/purpose") == "availability-verification"
        for p in on_node
    ):
        raise ValueError("Never drain the load generator node")
    if not any(
        p["metadata"]["namespace"] == "barofit"
        and p["metadata"]["labels"].get("app.kubernetes.io/name") == "workout-service"
        for p in on_node
    ):
        raise ValueError(
            "Target must host a stable Workout pod to exercise real WS reconnection"
        )
    deployments = {
        x["metadata"]["name"]: x
        for x in resources["items"]
        if x["kind"] == "Deployment"
    }
    for name in [
        "gateway",
        "identity-service",
        "routine-service",
        "workout-service",
        "analytics-service",
        "report-service",
        "coach-service",
    ]:
        if deployments[name].get("status", {}).get("readyReplicas", 0) < 2:
            raise ValueError("Stable replicas not ready: " + name)
    budgets = {
        x["metadata"]["name"]: x
        for x in resources["items"]
        if x["kind"] == "PodDisruptionBudget"
    }
    if not all(
        n in budgets
        for n in [
            "gateway",
            "identity-service",
            "routine-service",
            "workout-service",
            "analytics-service",
            "report-service",
            "coach-service",
        ]
    ):
        raise ValueError("All seven stable PDBs must be installed")
    for name in ["gateway", "workout-service"]:
        if budgets[name].get("status", {}).get("disruptionsAllowed", 0) < 1:
            raise ValueError("No permitted disruption: " + name)
    others = [
        n
        for n in nodes["items"]
        if n["metadata"]["name"] != target
        and not n["spec"].get("unschedulable")
        and any(
            c["type"] == "Ready" and c["status"] == "True"
            for c in n["status"]["conditions"]
        )
    ]
    other_names = {n["metadata"]["name"] for n in others}
    slots = sum(int(n["status"]["allocatable"]["pods"]) for n in others)
    occupied = sum(
        p["spec"].get("nodeName") in other_names
        and p["status"].get("phase") not in ("Succeeded", "Failed")
        for p in pods["items"]
    )
    moving = [
        p
        for p in on_node
        if not any(
            o["kind"] == "DaemonSet" for o in p["metadata"].get("ownerReferences", [])
        )
        and "kubernetes.io/config.mirror" not in p["metadata"].get("annotations", {})
    ]
    if slots - occupied < len(moving):
        raise ValueError(
            "Insufficient remaining pod slots; prepare capacity before cordon"
        )
    placement = check_placement_headroom(others, pods, moving)
    return {
        "placementFeasibility": placement,
        "target": target,
        "movingPods": len(moving),
        "freeSlotsElsewhere": slots - occupied,
        "readyNodesElsewhere": len(others),
        "pvcPodsOnTarget": 0,
    }
