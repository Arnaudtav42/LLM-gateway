"""Read-only local operator commands; no provider credentials are resolved."""

import argparse
import json
import sys
from datetime import datetime, timezone

from zerocost_gateway.config.registry import load_config
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import GatewayError
from zerocost_gateway.quotas.manager import manager_for, target_scopes
from zerocost_gateway.settings import Settings


def main():
    parser = argparse.ArgumentParser(description="ZeroCost local operator tools")
    parser.add_argument("group", choices=["quotas", "routing"])
    parser.add_argument("action", choices=["status", "inspect"])
    parser.add_argument("alias", nargs="?")
    parser.add_argument("--max-tokens", type=int, default=16)
    parser.add_argument("--owner-local", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    try:
        registry = load_config(settings.registry_file) if settings.registry_file else None
        manager = manager_for(settings, registry, read_only=True)
        if args.group == "routing":
            if args.action != "inspect" or not args.alias or registry is None:
                raise ValueError
            from zerocost_gateway.routing.planner import RoutingPlanner
            from zerocost_gateway.routing.scoring import RoutingStats

            virtual = registry.get_virtual_model(args.alias)
            if not virtual.enabled:
                raise ValueError
            request = CompletionRequest(
                model=virtual.id,
                messages=[{"role": "user", "content": "example"}],
                max_tokens=args.max_tokens,
            )
            decision = RoutingPlanner(settings, registry, manager, RoutingStats()).evaluate(
                virtual, request, "inspection", owner_attested_local=args.owner_local
            )
            ranked = {
                item.candidate.public_alias: index + 1
                for index, item in enumerate(decision.ordered_candidates)
            }
            entries = []
            for item in decision.evaluations:
                quota = []
                if item.quota_snapshot:
                    quota = [
                        {
                            k: entry[k]
                            for k in (
                                "metric",
                                "capacity",
                                "remaining",
                                "required",
                                "cooldown_until",
                            )
                        }
                        for entry in item.quota_snapshot["limits"]
                    ]
                entries.append(
                    {
                        "alias": item.candidate.public_alias,
                        "eligible": item.eligible,
                        "reasons": item.exclusion_reasons,
                        "security_reason": item.security_reason,
                        "quota": quota,
                        "components": item.score_components,
                        "score": item.final_score,
                        "rank": ranked.get(item.candidate.public_alias),
                    }
                )
            print(
                json.dumps(
                    {
                        "label": "read-only local snapshot; no availability guarantee",
                        "requested_alias": virtual.id,
                        "strategy": decision.applied_strategy,
                        "predicted_alias": decision.ordered_candidates[0].candidate.public_alias
                        if decision.ordered_candidates
                        else None,
                        "candidates": entries,
                    },
                    indent=2,
                )
            )
            return
        if args.action != "status" or args.alias:
            raise ValueError
        targets = registry.config.targets if registry else (None,)
        snapshots = []
        for target in targets:
            if target is not None and not target.enabled:
                continue
            alias = target.public_model_alias if target else settings.public_model
            if not alias:
                continue
            scopes, verified = target_scopes(registry, target, settings)
            request = CompletionRequest(
                model=alias, messages=[{"role": "user", "content": "x"}], max_tokens=1
            )
            snapshot = manager.availability(
                target.id if target else alias, scopes, verified, request
            )
            snapshot["target_id"] = alias
            # Internal limit IDs can reveal organizational information; show metric only.
            for entry in snapshot["limits"]:
                entry.pop("limit_id")
            snapshot.pop("exhausted_limits")
            snapshots.append(snapshot)
        print(
            json.dumps(
                {
                    "label": "local accounting only; not provider remaining quota",
                    # M08.3: the instant these figures describe (UTC); per-limit times are
                    # UTC ISO 8601 too (``reset_at`` for fixed and calendar windows,
                    # ``earliest_release_at``/``full_release_at`` for rolling windows).
                    "as_of": datetime.now(timezone.utc).isoformat(),
                    "models": snapshots,
                },
                indent=2,
            )
        )
    except (GatewayError, ValueError, OSError):
        sys.exit("Quota status unavailable; check local configuration and database.")


if __name__ == "__main__":
    main()
