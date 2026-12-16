"""Pure preflight checks; never bypass disruption budgets or PVC protections."""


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
    return {
        "target": target,
        "movingPods": len(moving),
        "freeSlotsElsewhere": slots - occupied,
        "readyNodesElsewhere": len(others),
        "pvcPodsOnTarget": 0,
    }
