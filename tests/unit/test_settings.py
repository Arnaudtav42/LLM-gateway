import pytest
from pydantic import ValidationError

from zerocost_gateway.settings import Settings


def test_defaults_disable_live_inference_and_paid_fallback(monkeypatch):
    monkeypatch.delenv("ZEROCOST_LIVE_INFERENCE_ENABLED", raising=False)
    monkeypatch.delenv("ZEROCOST_PAID_FALLBACK_ENABLED", raising=False)
    settings = Settings(_env_file=None)
    assert settings.live_inference_enabled is False
    assert settings.paid_fallback_enabled is False


@pytest.mark.parametrize(
    "values", [{"execution_mode": "unknown"}, {"live_inference_enabled": "not-a-boolean"}]
)
def test_invalid_settings_fail_validation(values):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)
