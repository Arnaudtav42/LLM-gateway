"""Deterministic weighted scoring of candidates that already passed mandatory checks."""

import threading

PRESETS = {
    "balanced": {
        "priority": 0.3,
        "quota": 0.3,
        "latency": 0.15,
        "reliability": 0.15,
        "quality": 0.1,
    },
    "latency": {
        "priority": 0.1,
        "quota": 0.15,
        "latency": 0.6,
        "reliability": 0.1,
        "quality": 0.05,
    },
    "quality": {
        "priority": 0.15,
        "quota": 0.15,
        "latency": 0.05,
        "reliability": 0.1,
        "quality": 0.55,
    },
    "quota_preserving": {
        "priority": 0.1,
        "quota": 0.65,
        "latency": 0.05,
        "reliability": 0.1,
        "quality": 0.1,
    },
}


class RoutingStats:
    """Bounded process-local observations; EWMA latency and capped outcome counts."""

    def __init__(self):
        self._data = {}
        self._lock = threading.Lock()

    def observe(self, target_id, success, latency):
        with self._lock:
            if target_id not in self._data and len(self._data) >= 1024:
                return
            item = self._data.setdefault(target_id, {"success": 0, "failure": 0, "latency": None})
            key = "success" if success else "failure"
            item[key] = min(item[key] + 1, 1000)
            item["latency"] = (
                latency if item["latency"] is None else 0.2 * latency + 0.8 * item["latency"]
            )

    def get(self, target_id):
        with self._lock:
            return dict(self._data.get(target_id, {}))


def score(candidate, snapshot, strategy, weights, observation):
    limits = snapshot["limits"]
    quota = min(
        max(0.0, min(1.0, (x["remaining"] - x["required"]) / x["capacity"])) for x in limits
    )
    latency = observation.get("latency")
    components = {
        "priority": candidate.priority / 100,
        "quota": quota,
        "latency": 0.5 if latency is None else 1 / (1 + max(0, latency)),
        "reliability": (observation.get("success", 0) + 1)
        / (observation.get("success", 0) + observation.get("failure", 0) + 2),
        "quality": candidate.quality_preference
        if candidate.quality_preference is not None
        else 0.5,
    }
    factors = weights.model_dump() if weights is not None else PRESETS[strategy]
    total = sum(factors.values())
    return components, sum(components[k] * factors[k] for k in components) / total
