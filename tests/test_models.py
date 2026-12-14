"""Tests for task 6: Cursor SDK model discovery helper."""

from __future__ import annotations

import pytest
from cursor_sdk import (
    CursorAgentError,
    ModelParameterValue,
    ModelSelection,
    ModelVariant,
    SDKModel,
)

from cyclopsctl.models import (
    COMPOSER_MODEL_ID,
    ModelCapabilities,
    ModelInventory,
    ModelListingError,
    _is_extended_context_param,
    detect_composer,
    detect_fable_high_thinking,
    detect_grok,
    detect_grok_advanced,
    detect_grok_standard,
    detect_neon_high,
    detect_opus_high_thinking,
    detect_opus_max,
    detect_sonnet_max,
    discover_model_capabilities,
    extract_version_tuple,
    fetch_model_inventory,
    format_model_display_name,
    format_models_diagnostic,
    sync_model_generations,
)


def _opus_models() -> list[SDKModel]:
    return [
        SDKModel(
            id="claude-opus-4-8-thinking-high",
            display_name="Opus 4.8 High Thinking",
            variants=(
                ModelVariant(
                    display_name="High thinking",
                    params=(ModelParameterValue(id="reasoning", value="high"),),
                ),
            ),
        ),
        SDKModel(id="composer-2.5", display_name="Composer 2.5"),
    ]


def test_detect_fable_high_thinking_prefers_thinking_high_non_max():
    models = [
        SDKModel(
            id="claude-fable-5",
            display_name="Fable 5",
            variants=(
                ModelVariant(
                    display_name="Default",
                    params=(
                        ModelParameterValue(id="thinking", value="false"),
                        ModelParameterValue(id="context", value="300k"),
                        ModelParameterValue(id="effort", value="medium"),
                    ),
                    is_default=True,
                ),
                ModelVariant(
                    display_name="Max high",
                    params=(
                        ModelParameterValue(id="thinking", value="true"),
                        ModelParameterValue(id="context", value="1m"),
                        ModelParameterValue(id="effort", value="high"),
                    ),
                ),
                ModelVariant(
                    display_name="High thinking",
                    params=(
                        ModelParameterValue(id="thinking", value="true"),
                        ModelParameterValue(id="context", value="300k"),
                        ModelParameterValue(id="effort", value="high"),
                    ),
                ),
            ),
        ),
    ]
    selection = detect_fable_high_thinking(models)
    assert selection is not None
    assert selection.id == "claude-fable-5"
    params = {(p.id, p.value) for p in selection.params}
    assert ("thinking", "true") in params
    assert ("effort", "high") in params
    assert ("context", "300k") in params


def test_detect_fable_prefers_5_1_over_fable_5():
    high_thinking = (
        ModelVariant(
            display_name="High thinking",
            params=(
                ModelParameterValue(id="thinking", value="true"),
                ModelParameterValue(id="context", value="300k"),
                ModelParameterValue(id="effort", value="high"),
            ),
        ),
    )
    models = [
        SDKModel(
            id="claude-fable-5",
            display_name="Fable 5",
            variants=high_thinking,
        ),
        SDKModel(
            id="claude-fable-5-1",
            display_name="Fable 5.1",
            variants=high_thinking,
        ),
    ]
    selection = detect_fable_high_thinking(models)
    assert selection is not None
    assert selection.id == "claude-fable-5-1"


def test_detect_fable_prefers_5_2_over_5_1_thinking():
    models = [
        SDKModel(
            id="claude-fable-5-1-thinking-high",
            display_name="Fable 5.1",
            variants=(
                ModelVariant(
                    display_name="High thinking",
                    params=(
                        ModelParameterValue(id="thinking", value="true"),
                        ModelParameterValue(id="effort", value="high"),
                    ),
                ),
            ),
        ),
        SDKModel(
            id="claude-fable-5-2-high",
            display_name="Fable 5.2",
            variants=(
                ModelVariant(
                    display_name="High",
                    params=(ModelParameterValue(id="effort", value="high"),),
                ),
            ),
        ),
    ]
    selection = detect_fable_high_thinking(models)
    assert selection is not None
    assert selection.id == "claude-fable-5-2-high"
    assert ("effort", "high") in {(p.id, p.value) for p in selection.params}


def test_detect_fable_excludes_max_mode():
    models = [
        SDKModel(id="claude-fable-5-max", display_name="Fable 5 Max"),
        SDKModel(
            id="claude-fable-5",
            display_name="Fable 5",
            variants=(
                ModelVariant(
                    display_name="High",
                    params=(
                        ModelParameterValue(id="thinking", value="true"),
                        ModelParameterValue(id="context", value="300k"),
                        ModelParameterValue(id="effort", value="high"),
                    ),
                ),
            ),
        ),
    ]
    selection = detect_fable_high_thinking(models)
    assert selection is not None
    assert selection.id == "claude-fable-5"


def test_detect_opus_prefers_high_thinking_over_fast():
    models = [
        SDKModel(
            id="claude-opus-4-8-fast",
            display_name="Opus Fast",
        ),
        SDKModel(
            id="claude-opus-4-8-thinking-high",
            display_name="Opus High Thinking",
            variants=(
                ModelVariant(
                    display_name="High",
                    params=(ModelParameterValue(id="reasoning", value="high"),),
                ),
            ),
        ),
    ]
    selection = detect_opus_high_thinking(models)
    assert selection is not None
    assert selection.id == "claude-opus-4-8-thinking-high"


def test_detect_opus_excludes_max_mode():
    models = [
        SDKModel(
            id="claude-opus-4-8-max",
            display_name="Opus 4.8 Max",
        ),
        SDKModel(
            id="claude-opus-4-8-thinking-high",
            display_name="Opus High Thinking",
            variants=(
                ModelVariant(
                    display_name="High",
                    params=(ModelParameterValue(id="reasoning", value="high"),),
                ),
            ),
        ),
    ]
    selection = detect_opus_high_thinking(models)
    assert selection is not None
    assert selection.id == "claude-opus-4-8-thinking-high"


def test_detect_opus_max_prefers_context_variant_over_legacy_id():
    models = [
        SDKModel(
            id="claude-opus-4-8",
            display_name="Claude Opus 4.8",
            variants=(
                ModelVariant(
                    display_name="Max Mode",
                    params=(
                        ModelParameterValue(id="context", value="1m"),
                        ModelParameterValue(id="thinking", value="true"),
                        ModelParameterValue(id="effort", value="xhigh"),
                    ),
                ),
            ),
        ),
        SDKModel(id="claude-opus-4-8-max", display_name="Opus 4.8 Max"),
    ]
    selection = detect_opus_max(models)
    assert selection is not None
    assert selection.id == "claude-opus-4-8"
    assert selection.params == (
        ModelParameterValue(id="context", value="1m"),
        ModelParameterValue(id="thinking", value="true"),
        ModelParameterValue(id="effort", value="xhigh"),
    )


def test_detect_opus_max_falls_back_to_legacy_max_id():
    models = [
        SDKModel(id="claude-opus-4-8-max", display_name="Opus 4.8 Max"),
        SDKModel(id="claude-opus-4-8-thinking-high", display_name="Opus High Thinking"),
    ]
    selection = detect_opus_max(models)
    assert selection is not None
    assert selection.id == "claude-opus-4-8-max"
    assert selection.params == ()


def test_detect_sonnet_max_prefers_context_variant():
    models = [
        SDKModel(
            id="claude-sonnet-4-6",
            display_name="Claude Sonnet 4.6",
            variants=(
                ModelVariant(
                    display_name="Default",
                    params=(),
                    is_default=True,
                ),
                ModelVariant(
                    display_name="Max Mode",
                    params=(ModelParameterValue(id="context", value="1m"),),
                ),
            ),
        ),
        SDKModel(id="claude-sonnet-4-6-max", display_name="Sonnet Max"),
    ]
    selection = detect_sonnet_max(models)
    assert selection is not None
    assert selection.id == "claude-sonnet-4-6"
    assert selection.params == (ModelParameterValue(id="context", value="1m"),)


def test_detect_sonnet_max_falls_back_to_legacy_max_id():
    models = [
        SDKModel(id="claude-sonnet-4-6", display_name="Sonnet"),
        SDKModel(id="claude-sonnet-4-6-max", display_name="Sonnet Max"),
    ]
    selection = detect_sonnet_max(models)
    assert selection is not None
    assert selection.id == "claude-sonnet-4-6-max"


def test_detect_sonnet_max_accepts_max_toggle_param():
    models = [
        SDKModel(
            id="claude-sonnet-4-6",
            display_name="Claude Sonnet 4.6",
            variants=(
                ModelVariant(
                    display_name="Extended",
                    params=(ModelParameterValue(id="max", value="true"),),
                ),
            ),
        ),
    ]
    selection = detect_sonnet_max(models)
    assert selection is not None
    assert selection.id == "claude-sonnet-4-6"
    assert selection.params == (ModelParameterValue(id="max", value="true"),)


def test_detect_opus_from_variant_params_when_names_differ():
    """Account may expose non-standard display names; params should win."""
    models = [
        SDKModel(
            id="claude-opus-4-8",
            display_name="Premium Reasoning",
            variants=(
                ModelVariant(
                    display_name="Deep analysis",
                    params=(ModelParameterValue(id="thinking", value="high"),),
                ),
            ),
        ),
    ]
    selection = detect_opus_high_thinking(models)
    assert selection is not None
    assert selection.id == "claude-opus-4-8"
    assert selection.params == (ModelParameterValue(id="thinking", value="high"),)


def test_detect_opus_returns_none_when_no_opus_models():
    models = [
        SDKModel(id="composer-2.5", display_name="Composer 2.5"),
        SDKModel(id="gpt-4", display_name="GPT-4"),
    ]
    assert detect_opus_high_thinking(models) is None


def test_detect_composer_from_listings():
    models = [
        SDKModel(id="composer-2.5", display_name="Composer 2.5"),
        SDKModel(id="other-model", display_name="Other"),
    ]
    assert detect_composer(models).id == "composer-2.5"


def test_detect_composer_falls_back_when_missing():
    models = [SDKModel(id="gpt-4", display_name="GPT-4")]
    assert detect_composer(models).id == COMPOSER_MODEL_ID


def test_discover_model_capabilities_from_models():
    caps = discover_model_capabilities(_opus_models())
    assert caps.opus_available is True
    assert caps.opus is not None
    assert caps.opus.id == "claude-opus-4-8-thinking-high"
    assert caps.composer.id == COMPOSER_MODEL_ID


def test_discover_model_capabilities_without_opus():
    models = [SDKModel(id="composer-2.5", display_name="Composer 2.5")]
    caps = discover_model_capabilities(models)
    assert caps.opus_available is False
    assert caps.opus is None
    assert caps.composer.id == COMPOSER_MODEL_ID


def test_discover_model_capabilities_uses_injected_list_fn():
    called: list[str] = []

    def fake_list(**kwargs: object) -> list[SDKModel]:
        called.append("list")
        if kwargs.get("api_key") == "test-key":
            called.append("api_key")
        return _opus_models()

    caps = discover_model_capabilities(list_models=fake_list, api_key="test-key")

    assert called == ["list", "api_key"]
    assert caps.opus_available is True
    assert isinstance(caps, ModelCapabilities)


def test_fetch_model_inventory_uses_injected_list_fn():
    inventory = fetch_model_inventory(list_models=lambda **_kw: _opus_models())
    assert len(inventory.models) == 2
    assert inventory.capabilities.opus_available is True


def test_list_cursor_models_wraps_missing_get_blocking():
    from cyclopsctl.models import _list_cursor_models

    def boom(**_kwargs: object) -> list[SDKModel]:
        raise AttributeError("module 'os' has no attribute 'get_blocking'")

    with pytest.raises(ModelListingError, match="get_blocking"):
        _list_cursor_models(list_models=boom)


def test_fetch_model_inventory_raises_on_cursor_error():
    def failing_list(**_kwargs: object) -> list[SDKModel]:
        raise CursorAgentError("auth failed", is_retryable=False)

    with pytest.raises(ModelListingError, match="Cursor.models.list\\(\\) failed"):
        fetch_model_inventory(list_models=failing_list)


def test_format_models_diagnostic_lists_inventory_and_routes():
    inventory = fetch_model_inventory(list_models=lambda **_kw: _opus_models())
    report = format_models_diagnostic(inventory)

    assert "Cursor model inventory (2 models)" in report
    assert "composer-2.5" in report
    assert "claude-opus-4-8-thinking-high" in report
    assert "reasoning=high" in report
    assert "Composer (complexity 1-5):" in report
    assert "Grok (complexity 6-8):" in report
    assert "Fable high-thinking (complexity 9-10):" in report
    assert "Opus route available: yes" in report

    composer_pos = report.index("Composer (complexity 1-5):")
    grok_pos = report.index("Grok (complexity 6-8):")
    inventory_pos = report.index("Model ID")
    assert inventory_pos < composer_pos < grok_pos


def test_format_models_diagnostic_shows_fallback_when_frontier_missing():
    models = [SDKModel(id="composer-2.5", display_name="Composer 2.5")]
    inventory = fetch_model_inventory(list_models=lambda **_kw: models)
    report = format_models_diagnostic(inventory)

    assert "Grok route available: no" in report
    assert "Fable route available: no" in report
    assert "Fallback for complexity 9-10:" in report
    assert "composer-2.5" in report


def test_detect_grok_prefers_standard_high_effort_not_fast():
    models = [
        SDKModel(
            id="grok-4.6",
            display_name="Cursor Grok 4.6",
            variants=(
                ModelVariant(
                    display_name="Fast high",
                    params=(
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="true"),
                    ),
                    is_default=True,
                ),
                ModelVariant(
                    display_name="Standard high",
                    params=(
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
            ),
        ),
    ]
    selection = detect_grok(models, grok_tier="standard")
    assert selection is not None
    assert selection.id == "grok-4.6"
    assert ("fast", "false") in {(p.id, p.value) for p in selection.params}
    assert ("effort", "high") in {(p.id, p.value) for p in selection.params}

    fast = detect_grok(models, grok_tier="fast")
    assert fast is not None
    assert ("fast", "true") in {(p.id, p.value) for p in fast.params}


def test_detect_grok_prefers_4_7_over_older_versions():
    standard_high = (
        ModelVariant(
            display_name="Standard high",
            params=(
                ModelParameterValue(id="effort", value="high"),
                ModelParameterValue(id="fast", value="false"),
            ),
        ),
    )
    models = [
        SDKModel(id="grok-4.5", display_name="Cursor Grok 4.5", variants=standard_high),
        SDKModel(id="grok-4.6", display_name="Cursor Grok 4.6", variants=standard_high),
        SDKModel(id="grok-4.7", display_name="Cursor Grok 4.7", variants=standard_high),
    ]
    selection = detect_grok(models, grok_tier="standard")
    assert selection is not None
    assert selection.id == "grok-4.7"


def test_detect_grok_parse_prefers_extra_high_not_fast():
    models = [
        SDKModel(
            id="grok-4.7",
            display_name="Cursor Grok 4.7",
            variants=(
                ModelVariant(
                    display_name="Fast extra high",
                    params=(
                        ModelParameterValue(id="effort", value="xhigh"),
                        ModelParameterValue(id="fast", value="true"),
                    ),
                    is_default=True,
                ),
                ModelVariant(
                    display_name="Standard high",
                    params=(
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
                ModelVariant(
                    display_name="Standard extra high",
                    params=(
                        ModelParameterValue(id="effort", value="extra-high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
            ),
        ),
    ]
    standard = detect_grok(models, grok_tier="standard")
    assert standard is not None
    assert ("effort", "high") in {(p.id, p.value) for p in standard.params}
    assert ("fast", "false") in {(p.id, p.value) for p in standard.params}

    parse = detect_grok(models, grok_tier="standard", prefer_effort="xhigh")
    assert parse is not None
    assert parse.id == "grok-4.7"
    assert ("effort", "extra-high") in {(p.id, p.value) for p in parse.params}
    assert ("fast", "false") in {(p.id, p.value) for p in parse.params}


def test_detect_grok_extra_high_falls_back_to_high_not_fast():
    models = [
        SDKModel(
            id="grok-4.7",
            display_name="Cursor Grok 4.7",
            variants=(
                ModelVariant(
                    display_name="Standard high",
                    params=(
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
            ),
        ),
    ]
    selection = detect_grok(models, grok_tier="standard", prefer_effort="xhigh")
    assert selection is not None
    assert ("effort", "high") in {(p.id, p.value) for p in selection.params}
    assert ("fast", "false") in {(p.id, p.value) for p in selection.params}


def test_discover_model_capabilities_graceful_when_preset_names_differ():
    """Non-standard Opus naming still resolves via id/variant heuristics."""
    models = [
        SDKModel(
            id="claude-opus-4.8-thinking-high",
            display_name="Claude Opus (extended)",
            variants=(
                ModelVariant(
                    display_name="Reasoning effort",
                    params=(
                        ModelParameterValue(id="reasoning_effort", value="high"),
                    ),
                ),
            ),
        ),
    ]
    caps = discover_model_capabilities(models)
    assert caps.opus_available is True
    assert caps.opus is not None
    assert caps.opus.id == "claude-opus-4.8-thinking-high"


def test_extract_version_tuple_reads_dotted_and_hyphen_runs():
    assert extract_version_tuple("grok-4.7") == (4, 7)
    assert extract_version_tuple("grok-4-8") == (4, 8)
    assert extract_version_tuple("claude-opus-5-5") == (5, 5)
    assert extract_version_tuple("gemini-4-neon") == (4,)
    assert extract_version_tuple("composer-2.5") == (2, 5)


def test_detect_grok_prefers_4_8_over_4_7():
    standard_high = (
        ModelVariant(
            display_name="Standard high",
            params=(
                ModelParameterValue(id="effort", value="high"),
                ModelParameterValue(id="fast", value="false"),
            ),
        ),
    )
    models = [
        SDKModel(id="grok-4.7", display_name="Cursor Grok 4.7", variants=standard_high),
        SDKModel(id="grok-4.8", display_name="Cursor Grok 4.8", variants=standard_high),
    ]
    selection = detect_grok(models, grok_tier="standard")
    assert selection is not None
    assert selection.id == "grok-4.8"


def test_detect_grok_prefers_stable_over_newer_preview():
    standard_high = (
        ModelVariant(
            display_name="Standard high",
            params=(
                ModelParameterValue(id="effort", value="high"),
                ModelParameterValue(id="fast", value="false"),
            ),
        ),
    )
    models = [
        SDKModel(id="grok-4.7", display_name="Cursor Grok 4.7", variants=standard_high),
        SDKModel(
            id="grok-4.9-preview",
            display_name="Cursor Grok 4.9 Preview",
            variants=standard_high,
        ),
    ]
    selection = detect_grok(models, grok_tier="standard")
    assert selection is not None
    assert selection.id == "grok-4.7"


def test_detect_fable_prefers_5_3_over_5_2():
    high = (
        ModelVariant(
            display_name="High",
            params=(ModelParameterValue(id="effort", value="high"),),
        ),
    )
    models = [
        SDKModel(id="claude-fable-5-2-high", display_name="Fable 5.2", variants=high),
        SDKModel(id="claude-fable-5-3-high", display_name="Fable 5.3", variants=high),
    ]
    selection = detect_fable_high_thinking(models)
    assert selection is not None
    assert selection.id == "claude-fable-5-3-high"


def test_detect_neon_ignores_carbon_even_when_newer():
    high = (
        ModelVariant(
            display_name="High",
            params=(ModelParameterValue(id="effort", value="high"),),
        ),
    )
    models = [
        SDKModel(id="gemini-5-carbon", display_name="Gemini 5 Carbon", variants=high),
        SDKModel(id="gemini-4-neon", display_name="Gemini 4 Neon", variants=high),
    ]
    selection = detect_neon_high(models)
    assert selection is not None
    assert selection.id == "gemini-4-neon"


def test_is_extended_context_param_500k():
    assert _is_extended_context_param(ModelParameterValue(id="context", value="500k"))
    assert _is_extended_context_param(ModelParameterValue(id="context", value="512k"))
    assert _is_extended_context_param(ModelParameterValue(id="context", value="1024k"))
    assert _is_extended_context_param(ModelParameterValue(id="context", value="2m"))
    assert not _is_extended_context_param(ModelParameterValue(id="context", value="128k"))
    assert not _is_extended_context_param(ModelParameterValue(id="context", value="32k"))


def test_detect_grok_advanced_prefers_500k_xhigh():
    models = [
        SDKModel(
            id="grok-4.7",
            display_name="Cursor Grok 4.7",
            variants=(
                ModelVariant(
                    display_name="Standard high",
                    params=(
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
                ModelVariant(
                    display_name="Extended extra high",
                    params=(
                        ModelParameterValue(id="context", value="500k"),
                        ModelParameterValue(id="effort", value="xhigh"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
            ),
        ),
    ]
    selection = detect_grok_advanced(models)
    assert selection is not None
    params = {(p.id, p.value) for p in selection.params}
    assert ("context", "500k") in params
    assert ("effort", "xhigh") in params


def test_detect_grok_advanced_prefers_non_fast():
    models = [
        SDKModel(
            id="grok-4.7",
            display_name="Cursor Grok 4.7",
            variants=(
                ModelVariant(
                    display_name="500k xhigh fast",
                    params=(
                        ModelParameterValue(id="context", value="500k"),
                        ModelParameterValue(id="effort", value="xhigh"),
                        ModelParameterValue(id="fast", value="true"),
                    ),
                ),
                ModelVariant(
                    display_name="500k xhigh",
                    params=(
                        ModelParameterValue(id="context", value="500k"),
                        ModelParameterValue(id="effort", value="xhigh"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
            ),
        ),
    ]
    selection = detect_grok_advanced(models)
    assert selection is not None
    assert ("fast", "false") in {(p.id, p.value) for p in selection.params}


def test_detect_grok_advanced_fallback_no_extended_context():
    models = [
        SDKModel(
            id="grok-4.7",
            display_name="Cursor Grok 4.7",
            variants=(
                ModelVariant(
                    display_name="Standard medium",
                    params=(
                        ModelParameterValue(id="effort", value="medium"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
                ModelVariant(
                    display_name="Standard high",
                    params=(
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
            ),
        ),
    ]
    selection = detect_grok_advanced(models)
    assert selection is not None
    assert ("effort", "high") in {(p.id, p.value) for p in selection.params}


def test_detect_grok_standard_avoids_500k():
    models = [
        SDKModel(
            id="grok-4.7",
            display_name="Cursor Grok 4.7",
            variants=(
                ModelVariant(
                    display_name="Standard high",
                    params=(
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
                ModelVariant(
                    display_name="500k high",
                    params=(
                        ModelParameterValue(id="context", value="500k"),
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
            ),
        ),
    ]
    selection = detect_grok_standard(models)
    assert selection is not None
    params = {(p.id, p.value) for p in selection.params}
    assert ("context", "500k") not in params
    assert ("effort", "high") in params


def test_model_capabilities_has_grok_advanced():
    models = [
        SDKModel(
            id="grok-4.7",
            display_name="Cursor Grok 4.7",
            variants=(
                ModelVariant(
                    display_name="500k xhigh",
                    params=(
                        ModelParameterValue(id="context", value="500k"),
                        ModelParameterValue(id="effort", value="xhigh"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
                ModelVariant(
                    display_name="Standard high",
                    params=(
                        ModelParameterValue(id="effort", value="high"),
                        ModelParameterValue(id="fast", value="false"),
                    ),
                ),
            ),
        ),
        SDKModel(id="composer-2.5", display_name="Composer 2.5"),
    ]
    caps = discover_model_capabilities(models)
    assert caps.grok_advanced is not None
    assert ("context", "500k") in {(p.id, p.value) for p in caps.grok_advanced.params}


def test_format_model_display_name_fast():
    selection = ModelSelection(
        id="composer-2.5",
        params=(ModelParameterValue(id="fast", value="true"),),
    )
    assert format_model_display_name(selection) == "composer-2.5-fast"


def test_format_model_display_name_already_fast_suffix():
    selection = ModelSelection(
        id="composer-2.5-fast",
        params=(ModelParameterValue(id="fast", value="true"),),
    )
    assert format_model_display_name(selection) == "composer-2.5-fast"
    assert "composer-2.5-fast-fast" not in format_model_display_name(selection)


def test_format_model_display_name_grok_advanced():
    selection = ModelSelection(
        id="grok-4.7",
        params=(
            ModelParameterValue(id="context", value="500k"),
            ModelParameterValue(id="effort", value="xhigh"),
        ),
    )
    assert format_model_display_name(selection) == "grok-4.7 (500k, xhigh)"


def test_format_model_display_name_fast_grok():
    selection = ModelSelection(
        id="grok-4.7",
        params=(
            ModelParameterValue(id="effort", value="high"),
            ModelParameterValue(id="fast", value="true"),
        ),
    )
    assert format_model_display_name(selection) == "grok-4.7-fast"


def test_format_model_display_name_plain():
    selection = ModelSelection(id="composer-2.5", params=())
    assert format_model_display_name(selection) == "composer-2.5"


def test_format_models_diagnostic_includes_tier_mappings():
    caps = ModelCapabilities(
        composer=ModelSelection(id="composer-2.5"),
        composer_standard=ModelSelection(id="composer-2.5"),
        opus_available=False,
        grok_available=True,
        grok=ModelSelection(id="grok-4.7"),
        grok_standard=ModelSelection(id="grok-4.7"),
        fable_available=True,
        fable=ModelSelection(id="claude-fable-5-2-high"),
    )
    inventory = ModelInventory(models=(), capabilities=caps)
    report = format_models_diagnostic(inventory)
    assert "Tier mappings" in report
    assert "low" in report
    assert "medium" in report
    assert "high" in report
    assert "composer-2.5" in report
    assert "grok-4.7" in report


def test_sync_model_generations_notices_a_newer_grok(tmp_path):
    older = [SDKModel(id="grok-4.7", display_name="Grok 4.7")]
    assert sync_model_generations(tmp_path, older) == []
    newer = [SDKModel(id="grok-4.8", display_name="Grok 4.8")]
    notices = sync_model_generations(tmp_path, newer)
    assert any("Grok 4.8 is available (was 4.7)" in line for line in notices)
