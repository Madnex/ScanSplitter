import pytest

from scansplitter import gridzoom_presets


@pytest.fixture(autouse=True)
def _no_live_openrouter_pricing(monkeypatch):
    """Never hit openrouter.ai/api/v1/models from tests: use the static price table."""
    def offline():
        raise OSError("offline in tests")

    gridzoom_presets.reset_pricing_cache()
    monkeypatch.setattr(gridzoom_presets, "_fetch_models", offline)
    yield
    gridzoom_presets.reset_pricing_cache()
