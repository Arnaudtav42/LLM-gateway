"""Resolve every representable provider-defined scope for an explicit target."""


def resolve_scopes(registry, target):
    found = set(target.quota_scope_ids)
    expected = {
        "account": target.account_id,
        "project": target.project_id,
        "credential": target.credential_id,
        "model": target.model_id,
        "shared_model_group": target.model_id,
    }
    for scope in registry.config.quota_scopes:
        if scope.provider_id != target.provider_id:
            continue
        if scope.scope_type == "provider":
            found.add(scope.id)
        elif scope.scope_type in expected and expected[scope.scope_type] in scope.entity_ids:
            found.add(scope.id)
    return tuple(sorted(found))
