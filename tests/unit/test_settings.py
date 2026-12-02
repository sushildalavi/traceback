from tracebackEngine.settings import InferenceSettings, Settings


def test_snake_case_environment_variables_reach_camel_case_fields(monkeypatch):
    monkeypatch.setenv("TRACEBACK_ENABLE_LAB_CONTROLS", "true")
    monkeypatch.setenv("TRACEBACK_DATABASE_URL", "postgresql+psycopg://x@h/db")
    monkeypatch.setenv("TRACEBACK_LLM_MIN_FREE_MEMORY_GB", "2")
    assert Settings().enableLabControls is True
    assert Settings().databaseUrl.endswith("@h/db")
    assert InferenceSettings().minFreeMemoryGb == 2.0


def test_defaults_keep_lab_controls_off(monkeypatch):
    monkeypatch.delenv("TRACEBACK_ENABLE_LAB_CONTROLS", raising=False)
    assert Settings(_env_file=None).enableLabControls is False
