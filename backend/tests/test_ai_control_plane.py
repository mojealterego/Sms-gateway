from pathlib import Path

import pytest

from app.ai_control_plane import AIControlPlaneError, choose_model, safe_model_path, validate_hf_model


def test_huggingface_gguf_contract_is_strict():
    repo, filename, revision = validate_hf_model("TheBloke/Model-GGUF", "nested/model.Q4_K_M.gguf", "main")
    assert (repo, filename, revision) == ("TheBloke/Model-GGUF", "nested/model.Q4_K_M.gguf", "main")
    with pytest.raises(AIControlPlaneError):
        validate_hf_model("TheBloke/Model-GGUF", "../escape.gguf", "main")
    with pytest.raises(AIControlPlaneError):
        validate_hf_model("TheBloke/Model-GGUF", "model.bin", "main")


def test_model_router_requires_ready_gguf_and_prefers_task():
    models = [
        {"model_id": "fallback", "status": "READY", "format": "GGUF", "tasks": ["general"], "priority": 100},
        {"model_id": "coder", "status": "READY", "format": "GGUF", "tasks": ["code"], "priority": 1},
        {"model_id": "broken", "status": "FAILED", "format": "GGUF", "tasks": ["code"], "priority": 1000},
    ]
    assert choose_model(models, task="code")["model_id"] == "coder"
    with pytest.raises(AIControlPlaneError):
        choose_model([], task="general")


def test_model_path_cannot_escape_storage_root():
    with pytest.raises(AIControlPlaneError):
        safe_model_path("00000000-0000-0000-0000-000000000000", "../../escape.gguf")
