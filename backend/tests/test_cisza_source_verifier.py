from pathlib import Path

from scripts.verify_cisza_source import verify


def test_verifier_accepts_complete_source_fixture(tmp_path: Path):
    required = (
        ".gitmodules",
        "apps/multiplatform/gradlew",
        "apps/multiplatform/gradle/wrapper/gradle-wrapper.jar",
        "apps/multiplatform/settings.gradle.kts",
        "apps/multiplatform/android/build.gradle.kts",
        "simplex-chat.cabal",
    )
    for relative in required:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("source", encoding="utf-8")
    # Keep the fixture small while testing the structural failure path.
    result = verify(tmp_path)
    assert result["required_files_missing"] == []
    assert result["native_artifacts_present"] is False
    assert result["source_complete"] is False
