from pathlib import Path

import pytest

from procore_harness.config import ConfigError, Settings, load_settings

SECRET = "s3cr3t-value-do-not-leak"


def good_env(**overrides: str) -> dict[str, str]:
    env = {
        "PROCORE_CLIENT_ID": "client-id",
        "PROCORE_CLIENT_SECRET": SECRET,
        "PROCORE_COMPANY_ID": "1",
        "PROCORE_PROJECT_ID": "2",
        "PROCORE_API_BASE": "https://sandbox.procore.com",
        "PROCORE_AUTH_BASE": "https://login-sandbox.procore.com",
    }
    env.update(overrides)
    return env


def test_valid_load_with_default_model() -> None:
    s = load_settings(good_env())
    assert s.api_base == "https://sandbox.procore.com"
    assert s.auth_base == "https://login-sandbox.procore.com"
    assert s.model == "gpt-6.2-sol"
    assert s.project_id == "2"


def test_model_override_and_trailing_slash() -> None:
    s = load_settings(
        good_env(PROCORE_HARNESS_MODEL="other", PROCORE_API_BASE="https://sandbox.procore.com/")
    )
    assert s.model == "other"
    assert s.api_base == "https://sandbox.procore.com"


@pytest.mark.parametrize(
    "bad",
    [
        "https://api.procore.com",
        "https://login.procore.com",
        "https://sandbox.procore.com.example.com",
        "https://evilsandbox.procore.com",
        "https://login-sandbox.procore.com",
        "http://sandbox.procore.com",
        "https://sandbox.procore.com@evil.example.com",
        "https://evil.example.com@sandbox.procore.com",
        "https://user:pw@sandbox.procore.com",
        "https://sandbox.procore.com:8443",
        "sandbox.procore.com",
        "https://",
        "https://[bad",
    ],
)
def test_bad_api_base_rejected(bad: str) -> None:
    with pytest.raises(ConfigError) as exc:
        load_settings(good_env(PROCORE_API_BASE=bad))
    assert "PROCORE_API_BASE" in str(exc.value)
    assert "sandbox.procore.com" in str(exc.value)


@pytest.mark.parametrize(
    "bad",
    [
        "https://login.procore.com",
        "https://login-sandbox.procore.com.example.com",
        "http://login-sandbox.procore.com",
        "https://login-sandbox.procore.com@evil.example.com",
        "https://sandbox.procore.com",
    ],
)
def test_bad_auth_base_rejected(bad: str) -> None:
    with pytest.raises(ConfigError) as exc:
        load_settings(good_env(PROCORE_AUTH_BASE=bad))
    assert "PROCORE_AUTH_BASE" in str(exc.value)
    assert "login-sandbox.procore.com" in str(exc.value)


@pytest.mark.parametrize(
    "name",
    [
        "PROCORE_CLIENT_ID",
        "PROCORE_CLIENT_SECRET",
        "PROCORE_COMPANY_ID",
        "PROCORE_PROJECT_ID",
        "PROCORE_API_BASE",
        "PROCORE_AUTH_BASE",
    ],
)
def test_missing_or_empty_value_rejected(name: str) -> None:
    env = good_env()
    del env[name]
    with pytest.raises(ConfigError, match=name):
        load_settings(env)
    with pytest.raises(ConfigError, match=name):
        load_settings(good_env(**{name: "  "}))


def test_secret_never_in_repr_or_errors() -> None:
    s = load_settings(good_env())
    assert SECRET not in repr(s)
    assert "client-id" not in repr(s)
    with pytest.raises(ConfigError) as exc:
        load_settings(good_env(PROCORE_API_BASE="https://api.procore.com"))
    assert SECRET not in str(exc.value)


def test_settings_are_immutable() -> None:
    s = load_settings(good_env())
    with pytest.raises(AttributeError):
        s.model = "x"  # type: ignore[misc]
    assert isinstance(s, Settings)


def test_env_file_loaded_and_process_env_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("\n".join(f"{k}={v}" for k, v in good_env().items()) + "\n")
    for key in good_env():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("PROCORE_HARNESS_MODEL", raising=False)
    assert load_settings(env_file=env_file).company_id == "1"
    monkeypatch.setenv("PROCORE_COMPANY_ID", "99")
    assert load_settings(env_file=env_file).company_id == "99"


def test_env_file_cannot_smuggle_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            f"{k}={v}" for k, v in good_env(PROCORE_API_BASE="https://api.procore.com").items()
        )
    )
    for key in good_env():
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ConfigError, match="PROCORE_API_BASE"):
        load_settings(env_file=env_file)


def test_a_project_id_argument_replaces_the_environment_variable_and_makes_it_optional() -> None:
    env = {k: v for k, v in good_env().items() if k != "PROCORE_PROJECT_ID"}
    assert load_settings(env, project_id="9").project_id == "9"
    assert load_settings(good_env(), project_id="9").project_id == "9"
    with pytest.raises(ConfigError, match="PROCORE_PROJECT_ID"):
        load_settings(env)
