import json
from pathlib import Path
from typing import Any

import pytest

from screen_classifier import (
    DEFAULT_CONFIG,
    ClassifierConfig,
    ConfigError,
    ScreenClassifierError,
    config_from_dict,
    load_config,
)
from screen_classifier.config import DEFAULT_MODEL_ID, PINNED_REVISION

TWO_CATEGORIES: dict[str, list[str]] = {
    "code": ["a screenshot of source code"],
    "other": ["a blank screen"],
}


# --- valid config -----------------------------------------------------------


def test_default_config_has_the_six_spec_categories_in_order() -> None:
    assert list(DEFAULT_CONFIG.categories) == ["code", "doc", "chat", "email", "web", "other"]
    assert all(DEFAULT_CONFIG.categories.values())


def test_default_config_values_match_the_design() -> None:
    assert DEFAULT_CONFIG.model_id == "google/siglip2-base-patch16-naflex"
    assert DEFAULT_CONFIG.backend == "siglip_zero_shot"
    assert DEFAULT_CONFIG.max_num_patches == 576
    assert DEFAULT_CONFIG.temperature == 1.0
    assert DEFAULT_CONFIG.torch_threads is None
    assert DEFAULT_CONFIG.revision == PINNED_REVISION


def test_new_config_with_no_arguments_equals_the_default() -> None:
    assert ClassifierConfig() == DEFAULT_CONFIG


def test_config_from_dict_overrides_only_given_keys() -> None:
    config = config_from_dict({"temperature": 0.5, "max_num_patches": 256})
    assert config.temperature == 0.5
    assert config.max_num_patches == 256
    assert config.categories == DEFAULT_CONFIG.categories


def test_integer_temperature_is_stored_as_float() -> None:
    config = ClassifierConfig(temperature=2)
    assert config.temperature == 2.0
    assert isinstance(config.temperature, float)


def test_category_order_is_kept() -> None:
    categories = {"other": ["a blank screen"], "chat": ["a chat"], "code": ["some code"]}
    assert list(ClassifierConfig(categories=categories).categories) == ["other", "chat", "code"]


def test_changing_the_input_dict_later_does_not_change_the_config() -> None:
    categories = {key: list(prompts) for key, prompts in TWO_CATEGORIES.items()}
    config = ClassifierConfig(categories=categories)
    categories["code"].append("added later")
    categories["web"] = ["added later"]
    assert config.categories == TWO_CATEGORIES


def test_configs_do_not_share_default_categories() -> None:
    first = ClassifierConfig()
    first.categories["code"].append("added later")
    assert "added later" not in ClassifierConfig().categories["code"]


def test_load_yaml_file(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(
        "temperature: 0.7\n"
        "revision: abc123\n"
        "categories:\n"
        "  code:\n"
        "    - a screenshot of source code\n"
        "  other:\n"
        "    - a blank screen\n",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.temperature == 0.7
    assert config.revision == "abc123"
    assert config.categories == TWO_CATEGORIES


def test_load_yml_file_from_a_string_path(tmp_path: Path) -> None:
    path = tmp_path / "config.yml"
    path.write_text("max_num_patches: 1024\n", encoding="utf-8")
    assert load_config(str(path)).max_num_patches == 1024


def test_load_json_file(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"categories": TWO_CATEGORIES, "torch_threads": 4}))
    config = load_config(path)
    assert config.categories == TWO_CATEGORIES
    assert config.torch_threads == 4


def test_default_model_is_pinned_to_the_tested_commit() -> None:
    assert DEFAULT_MODEL_ID == "google/siglip2-base-patch16-naflex"
    assert PINNED_REVISION == "b53b807d3a2d5e2b3911292f2d69e5341cdc064c"
    assert ClassifierConfig(model_id=DEFAULT_MODEL_ID).revision == PINNED_REVISION


def test_other_model_is_not_pinned() -> None:
    config = ClassifierConfig(model_id="google/siglip2-so400m-patch16-naflex")
    assert config.revision is None


@pytest.mark.parametrize("revision", ["main", "abc123"])
def test_given_revision_wins_over_the_pin(revision: str) -> None:
    assert config_from_dict({"revision": revision}).revision == revision


def test_null_revision_in_a_file_still_pins_the_default_model(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("revision: null\n", encoding="utf-8")
    assert load_config(path).revision == PINNED_REVISION


# --- invalid config ---------------------------------------------------------


def test_config_error_is_a_screen_classifier_error() -> None:
    assert issubclass(ConfigError, ScreenClassifierError)


def test_missing_other_category() -> None:
    with pytest.raises(ConfigError, match="'other'"):
        ClassifierConfig(categories={"code": ["code"], "doc": ["docs"]})


def test_fewer_than_two_categories() -> None:
    with pytest.raises(ConfigError, match="at least 2"):
        ClassifierConfig(categories={"other": ["a blank screen"]})


@pytest.mark.parametrize(
    "prompts",
    [
        pytest.param([], id="empty list"),
        pytest.param(None, id="no value"),
        pytest.param("a screenshot of code", id="string instead of list"),
        pytest.param(["   "], id="blank prompt"),
        pytest.param(["ok", 3], id="prompt is not a string"),
    ],
)
def test_bad_prompts(prompts: Any) -> None:
    with pytest.raises(ConfigError, match="'code'"):
        ClassifierConfig(categories={"code": prompts, "other": ["a blank screen"]})


def test_category_name_must_be_a_string() -> None:
    with pytest.raises(ConfigError, match="category names"):
        ClassifierConfig(categories={1: ["one"], "other": ["a blank screen"]})  # type: ignore[dict-item]


def test_categories_must_be_a_mapping() -> None:
    with pytest.raises(ConfigError, match="mapping"):
        ClassifierConfig(categories=["code", "other"])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "temperature",
    [0, -1.0, float("nan"), float("inf"), True, "1.0", None],
)
def test_bad_temperature(temperature: Any) -> None:
    with pytest.raises(ConfigError, match="temperature"):
        ClassifierConfig(temperature=temperature)


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "576"])
def test_bad_max_num_patches(value: Any) -> None:
    with pytest.raises(ConfigError, match="max_num_patches"):
        ClassifierConfig(max_num_patches=value)


@pytest.mark.parametrize("value", [0, -2, 2.0])
def test_bad_torch_threads(value: Any) -> None:
    with pytest.raises(ConfigError, match="torch_threads"):
        ClassifierConfig(torch_threads=value)


@pytest.mark.parametrize("name", ["model_id", "backend", "revision"])
def test_blank_strings(name: str) -> None:
    with pytest.raises(ConfigError, match=name):
        config_from_dict({name: " "})


def test_unknown_key_is_rejected() -> None:
    with pytest.raises(ConfigError, match="temprature"):
        config_from_dict({"temprature": 0.5})


def test_file_error_names_the_file(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("temperature: 0\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"config\.yaml.*temperature"):
        load_config(path)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "missing.yaml")


def test_unsupported_file_type(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("temperature = 1.0\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"\.yaml, \.yml, or \.json"):
        load_config(path)


@pytest.mark.parametrize(
    ("name", "text"),
    [("bad.yaml", "categories: [unclosed\n"), ("bad.json", "{not json")],
)
def test_file_that_cannot_be_parsed(tmp_path: Path, name: str, text: str) -> None:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="cannot parse"):
        load_config(path)


@pytest.mark.parametrize("text", ["", "- a list\n- not a mapping\n"])
def test_top_level_must_be_a_mapping(tmp_path: Path, text: str) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="top level"):
        load_config(path)
