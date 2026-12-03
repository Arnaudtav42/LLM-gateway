"""Resolve only the credential explicitly referenced by an authorized target."""

from collections.abc import Callable

from pydantic import SecretStr

from zerocost_gateway.config.registry import Registry, Target
from zerocost_gateway.domain.errors import ZeroCostPolicyError
from zerocost_gateway.security.credentials import resolve_secret


class CredentialManager:
    def __init__(self, registry: Registry, resolver: Callable[[str], str] = resolve_secret):
        self.registry = registry
        self.resolver = resolver

    def resolve(self, target: Target) -> SecretStr:
        if self.registry.get_target(target.id) != target:
            raise ZeroCostPolicyError()
        credential = self.registry.get_credential(target.credential_id)
        account = self.registry.get_account(target.account_id)
        if not (
            credential.enabled
            and account.enabled
            and account.authorization_status == "authorized"
            and credential.account_id == account.id
            and credential.project_id == target.project_id
        ):
            raise ZeroCostPolicyError()
        if target.project_id:
            project = self.registry.get_project(target.project_id)
            if not project.enabled or project.account_id != account.id:
                raise ZeroCostPolicyError()
        return SecretStr(self.resolver(credential.secret_reference))
