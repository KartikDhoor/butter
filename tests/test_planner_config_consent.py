"""Planner config, consent, mode, and key tests (Session 8.1)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from butter.config import ButterConfig, load_config
from butter.planner.config import (
    PlannerConfig,
    PlannerConfigError,
    planner_config_from,
    resolve_planner_model,
)
from butter.planner.consent import (
    CONSENT_CATEGORIES,
    CONSENT_RELPATH,
    ConsentError,
    consent_explanation,
    has_consent,
    load_consent,
    model_family,
    revoke_consent,
    save_consent,
)
from butter.planner.provider import planner_needs_key
from butter.providers.keys import resolve_api_key
from butter.session.audit import REDACTED, mask_secrets


def _write_config(root: Path, text: str) -> None:
    (root / ".butter").mkdir(parents=True, exist_ok=True)
    (root / ".butter" / "config.toml").write_text(text, encoding="utf-8")


def test_planner_section_merges_into_butter_config(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        "[planner]\n"
        'provider = "deepseek"\n'
        'model = "deepseek-chat"\n'
        "max_plan_tokens = 2500\n"
        "max_task_tokens = 12000\n"
        'review = "final"\n'
        'mode = "always"\n'
        'approve = "never"\n'
        "confirm_send = false\n",
    )
    loaded = load_config(workspace_root=tmp_path, env={})

    assert loaded.config.planner_mode == "always"
    assert loaded.config.planner_approve == "never"
    assert loaded.config.planner_review == "final"
    assert loaded.config.planner_max_plan_tokens == 2500
    assert loaded.config.planner_max_task_tokens == 12000
    assert loaded.config.planner_confirm_send is False
    assert loaded.sources["planner_mode"].startswith("project")


def test_planner_defaults_are_off(tmp_path: Path) -> None:
    loaded = load_config(workspace_root=tmp_path, env={})
    planner = planner_config_from(loaded.config)

    assert planner.mode == "off"
    assert planner.enabled is False
    assert planner.approve == "ask"
    assert planner.max_plan_tokens == 4000
    assert planner.provider == "deepseek"
    assert planner.model == "deepseek-chat"


def test_env_override_sets_planner_mode(tmp_path: Path) -> None:
    loaded = load_config(
        workspace_root=tmp_path, env={"BUTTER_PLANNER_MODE": "auto"}
    )
    assert loaded.config.planner_mode == "auto"
    assert loaded.sources["planner_mode"].startswith("env")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("[planner]\nmode = \"sometimes\"\n", "planner.mode"),
        ("[planner]\napprove = \"maybe\"\n", "planner.approve"),
        ("[planner]\nreview = \"every\"\n", "planner.review"),
        ("[planner]\nmax_plan_tokens = 0\n", "planner.max_plan_tokens"),
        ("[planner]\nmax_task_tokens = -5\n", "planner.max_task_tokens"),
    ],
)
def test_invalid_planner_values_raise(tmp_path: Path, text: str, expected: str) -> None:
    _write_config(tmp_path, text)
    with pytest.raises(ValueError, match=expected):
        load_config(workspace_root=tmp_path, env={})


def test_planner_config_from_rejects_bad_object() -> None:
    config = ButterConfig(planner_mode="sideways")
    with pytest.raises(PlannerConfigError):
        planner_config_from(config)


def test_planner_model_defaults_to_provider_model() -> None:
    assert resolve_planner_model("deepseek", "") == "deepseek-chat"
    assert resolve_planner_model("deepseek", "deepseek-reasoner") == "deepseek-reasoner"
    assert PlannerConfig(provider="deepseek").model == "deepseek-chat"


def test_consent_lifecycle(tmp_path: Path) -> None:
    assert load_consent(tmp_path) is None
    assert has_consent(tmp_path, "deepseek", "deepseek-chat") is False

    record = save_consent(
        tmp_path, "deepseek", "deepseek-chat", today=date(2027, 4, 12)
    )

    assert record.family == "deepseek"
    assert record.granted_on == "2027-04-12"
    assert (tmp_path / CONSENT_RELPATH).is_file()
    assert has_consent(tmp_path, "deepseek", "deepseek-reasoner") is True
    assert has_consent(tmp_path, "openai", "deepseek-chat") is False

    assert revoke_consent(tmp_path) is True
    assert revoke_consent(tmp_path) is False
    assert load_consent(tmp_path) is None


def test_consent_rejects_malformed_file(tmp_path: Path) -> None:
    path = tmp_path / CONSENT_RELPATH
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(ConsentError):
        load_consent(tmp_path)
    assert has_consent(tmp_path, "deepseek", "deepseek-chat") is False


def test_consent_requires_explicit_yes(tmp_path: Path) -> None:
    path = tmp_path / CONSENT_RELPATH
    path.parent.mkdir(parents=True)
    path.write_text('{"provider": "deepseek", "model": "deepseek-chat"}', encoding="utf-8")

    with pytest.raises(ConsentError, match="no recorded yes"):
        load_consent(tmp_path)


def test_consent_incomplete_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / CONSENT_RELPATH
    path.parent.mkdir(parents=True)
    path.write_text(
        '{"consent": true, "provider": "deepseek", "granted_on": "2027-04-12"}',
        encoding="utf-8",
    )
    with pytest.raises(ConsentError, match="incomplete"):
        load_consent(tmp_path)


def test_model_family_strips_variants() -> None:
    assert model_family("deepseek-chat") == "deepseek"
    assert model_family("Qwen2.5-Coder:7B") == "qwen2"
    assert model_family("") == "unknown"


def test_consent_explanation_names_categories_and_never_sent() -> None:
    text = consent_explanation("deepseek", "deepseek-chat")
    for category in CONSENT_CATEGORIES:
        assert category in text
    assert "never sends" in text
    assert "private" in text
    assert ".env" in text


def test_planner_key_resolution_and_masking() -> None:
    fake_key = "sk-planner-canary-1234567890"
    resolved = resolve_api_key("deepseek", env={"DEEPSEEK_API_KEY": fake_key})
    assert resolved.api_key == fake_key
    assert resolved.source.startswith("env")

    masked = mask_secrets(f"Authorization used {fake_key} here")
    assert fake_key not in masked
    assert REDACTED in masked


def test_planner_needs_key_only_for_cloud_providers() -> None:
    assert planner_needs_key(PlannerConfig(provider="deepseek")) is True
    assert planner_needs_key(PlannerConfig(provider="ollama")) is False
