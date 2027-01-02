import base64

import pytest

from app.cisza_bridge import CiszaBridge, CiszaBridgeError, create_envelope


def test_cisza_bridge_accepts_only_opaque_ciphertext():
    ciphertext = base64.b64encode(b"authenticated-ciphertext").decode()
    envelope = create_envelope(conversation_id="c-1", recipient_key_id="key-1", ciphertext_b64=ciphertext)
    result = CiszaBridge().handoff(envelope)
    assert result["accepted"] is True
    assert result["delivered"] is False
    assert result["plaintext_retained"] is False


def test_cisza_bridge_reports_source_and_build_boundaries():
    capabilities = CiszaBridge().capabilities()
    assert capabilities["base_product"] == "SimpleX Chat"
    assert capabilities["source_complete"] is True
    assert capabilities["source_file_count"] == 6268
    assert capabilities["native_artifacts_present"] is False
    assert capabilities["apk_built"] is False
    assert capabilities["requires_real_simplex_adapter"] is True


def test_plaintext_and_invalid_base64_are_rejected():
    with pytest.raises(CiszaBridgeError):
        create_envelope(conversation_id="c", recipient_key_id="k", ciphertext_b64="not base64 plaintext")
    with pytest.raises(CiszaBridgeError):
        create_envelope(conversation_id="c", recipient_key_id="k", ciphertext_b64=base64.b64encode(b"short").decode())
