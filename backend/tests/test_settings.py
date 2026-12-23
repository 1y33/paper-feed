import pytest

from paperfeed.settings import load_settings


def test_defaults(tmp_path):
    settings = load_settings({})
    assert settings.min_score == 10
    assert settings.backfill_since == 2023
    assert settings.fetch_interval_hours == 3.0
    assert settings.policy_file is None


def test_legacy_env_names_and_paths(tmp_path):
    settings = load_settings({"DATA_DIR": str(tmp_path), "MIN_SCORE": "25", "FETCH_INTERVAL_HOURS": "0.5"})
    assert settings.data_dir == tmp_path
    assert settings.db_path == tmp_path / "papers.db"
    assert settings.thumbs_dir == tmp_path / "thumbs"
    assert settings.min_score == 25
    assert settings.fetch_interval_hours == 0.5


def test_prefixed_names_win():
    settings = load_settings({"MIN_SCORE": "25", "PAPERFEED_MIN_SCORE": "40"})
    assert settings.min_score == 40


def test_invalid_values_fail_fast():
    with pytest.raises(ValueError, match="MIN_SCORE"):
        load_settings({"MIN_SCORE": "many"})
    with pytest.raises(ValueError, match="FETCH_INTERVAL_HOURS"):
        load_settings({"FETCH_INTERVAL_HOURS": "0"})
    with pytest.raises(ValueError, match="THUMB_WORKERS"):
        load_settings({"THUMB_WORKERS": "0"})


def test_policy_file_is_loaded_from_env(tmp_path):
    policy_file = tmp_path / "policy.toml"
    settings = load_settings({"POLICY_FILE": str(policy_file)})
    assert settings.policy_file == policy_file
