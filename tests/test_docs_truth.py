"""Automated checks ensuring user documentation matches the codebase."""

import ast
import glob
import os
import re
from pathlib import Path

import pytest

import core.live
import core.offline
import core.writers
from gui import _build_argparser
from tools.docs_check import _links


DOCS_DIR = os.path.join(os.path.dirname(__file__), "..", "docs")


@pytest.fixture(scope="module")
def docs_by_file() -> dict[str, str]:
    """Returns a dict mapping markdown filename to its content."""
    docs = {}
    for md_path in glob.glob(os.path.join(DOCS_DIR, "*.md")):
        name = os.path.basename(md_path)
        with open(md_path, "r", encoding="utf-8") as f:
            docs[name] = f.read()
    return docs


@pytest.fixture(scope="module")
def user_docs_content(docs_by_file: dict[str, str]) -> str:
    """Concatenates all user-facing documentation for searching facts."""
    excludes = ["CHANGELOG.md", "DECISIONS.md"]
    content = [v for k, v in docs_by_file.items() if k not in excludes]
    return "\n".join(content)


def test_cli_flags_in_docs(user_docs_content: str) -> None:
    """Every user-settable CLI flag must be documented somewhere."""
    p = _build_argparser()
    opts = []
    for action in p._actions:
        if action.dest != "help":
            opts.extend(action.option_strings)
    if p._subparsers is not None:
        for subp in p._subparsers._group_actions[0].choices.values():
            for action in subp._actions:
                if action.dest != "help":
                    opts.extend(action.option_strings)
    
    # Handled completely outside argparse early in gui.py main()
    opts.extend(["--safe-mode"])

    missing = []
    for opt in set(opts):
        if opt not in user_docs_content:
            missing.append(opt)
    assert not missing, f"CLI flags missing from docs: {missing}"


def test_install_doc_default_model_matches_fresh_install(docs_by_file: dict[str, str]) -> None:
    """INSTALL.md must name the model a fresh install actually starts on."""
    from core.config import FRESH_INSTALL_MODEL_SLUG

    install_md = docs_by_file.get("INSTALL.md", "")
    flat = re.sub(r"\s+", " ", install_md)
    assert f"The default model is `{FRESH_INSTALL_MODEL_SLUG}`" in flat, (
        "INSTALL.md troubleshooting must name the fresh-install default "
        f"model ({FRESH_INSTALL_MODEL_SLUG})"
    )
    assert "Skip** to keep the defaults (Large v3 Turbo, about 1.6 GB)" in flat, (
        "INSTALL.md quick start must state the Skip default (large-v3-turbo, ~1.6 GB)"
    )


def test_install_doc_names_the_default_output_formats(docs_by_file: dict[str, str]) -> None:
    """INSTALL.md's "when done" list must match the default output_formats."""
    from core.config import DEFAULT_CONFIG

    install_md = docs_by_file.get("INSTALL.md", "")
    flat = re.sub(r"\s+", " ", install_md)
    count = len(DEFAULT_CONFIG["output_formats"])
    word = {2: "two", 3: "three"}.get(count, str(count))
    assert re.search(rf"\b({count}|{word}) files are written next to your input", flat), (
        f"INSTALL.md must state that {count} files are written by default"
    )
    for fmt in DEFAULT_CONFIG["output_formats"]:
        assert f"`<filename>.{fmt}`" in install_md, (
            f"INSTALL.md must list the default .{fmt} output file"
        )


def test_install_doc_places_download_and_transcribe_button(docs_by_file: dict[str, str]) -> None:
    """INSTALL.md must point at the Download Videos tab button, not Advanced."""
    install_md = docs_by_file.get("INSTALL.md", "")
    flat = re.sub(r"\s+", " ", install_md)
    # Advanced has no control for auto_transcribe_after_download
    # (app/dialogs/advanced.py); the button lives on the Download Videos tab.
    assert "**Download and transcribe** on this tab is pressed" in flat, (
        "INSTALL.md must name the Download Videos tab button"
    )
    assert "enabled in Advanced, the downloaded file is transcribed" not in flat, (
        "INSTALL.md must not claim the auto-transcribe switch is in Advanced"
    )


def test_install_doc_otr_import_is_in_the_file_menu(docs_by_file: dict[str, str]) -> None:
    """INSTALL.md's oTranscribe round-trip must end in the File menu item."""
    install_md = docs_by_file.get("INSTALL.md", "")
    flat = re.sub(r"\s+", " ", install_md)
    # The import moved from the Transcribe tab to the menu bar
    # (app/app.py, "Import oTranscribe (.otr) → SRT...").
    assert "**File** menu → **oTranscribe** → **Import oTranscribe (.otr) → SRT...**" in flat, (
        "INSTALL.md must send the .otr import to the File menu item"
    )
    assert "Transcribe** tab → **Import .otr" not in flat, (
        "INSTALL.md must not place the .otr import on the Transcribe tab"
    )


def test_install_doc_does_not_mention_the_retired_zip_mirror(docs_by_file: dict[str, str]) -> None:
    """Model downloads resume from the Hugging Face Hub only; the zip mirror is retired."""
    install_md = docs_by_file.get("INSTALL.md", "")
    flat = re.sub(r"\s+", " ", install_md)
    # core/model_manager.py: the url/md5 zip mirror is retired; its keys are
    # dropped from every catalog entry and never contacted.
    assert "huggingface.co resumes" in flat, (
        "INSTALL.md must say the model download resumes from huggingface.co"
    )
    assert "zip mirror" not in flat, (
        "INSTALL.md must not claim a zip mirror takes part in resuming"
    )


def test_manual_steps_model_section_matches_the_picker(docs_by_file: dict[str, str]) -> None:
    """MANUAL_STEPS.md section D must not claim the model picker is missing."""
    from core.model_manager import _RETIRED_MIRROR_KEYS

    steps_md = docs_by_file.get("MANUAL_STEPS.md", "")
    flat = re.sub(r"\s+", " ", steps_md)
    assert "no UI picker yet" not in flat, (
        "MANUAL_STEPS.md must not claim the Whisper model picker is missing"
    )
    for key in _RETIRED_MIRROR_KEYS:
        assert f"`{key}`" not in flat, (
            f"MANUAL_STEPS.md must not tell readers to set the retired mirror "
            f"key '{key}'"
        )


def test_manual_steps_theme_menu_path_matches_the_menubar(docs_by_file: dict[str, str]) -> None:
    """MANUAL_STEPS.md section E must match the View menu's real structure."""
    steps_md = docs_by_file.get("MANUAL_STEPS.md", "")
    # The Light/Dark/System radio buttons sit directly in the View menu
    # (app/app.py builds menu v); there is no Theme submenu.
    assert "`View → Light / Dark / System`" in steps_md, (
        "MANUAL_STEPS.md must point at the View menu's theme radio buttons"
    )
    assert "View → Theme" not in steps_md, (
        "MANUAL_STEPS.md must not name a Theme submenu"
    )


def test_manual_steps_build_exit_codes_point_at_build_bat(docs_by_file: dict[str, str]) -> None:
    """build.bat's exit codes are documented in its own header, not docs/BUILD.md."""
    steps_md = docs_by_file.get("MANUAL_STEPS.md", "")
    assert "exit codes documented in `build.bat`'s own header" in steps_md, (
        "MANUAL_STEPS.md must point at build.bat's header for the exit codes"
    )
    assert "exit codes documented in `docs/BUILD.md`" not in steps_md, (
        "MANUAL_STEPS.md must not claim docs/BUILD.md documents build.bat's exit codes"
    )


def test_sample_clip_doc_matches_the_installers(docs_by_file: dict[str, str]) -> None:
    """Only installer.iss names the clip; the embed installer packs the whole tree."""
    clip_md = docs_by_file.get("SAMPLE_CLIP.md", "")
    flat = re.sub(r"\s+", " ", clip_md)
    # installer_embed.iss copies embed_build\* wholesale (its comment says so);
    # only installer.iss lists assets\sample_clip.mp3 by name.
    assert "`installer.iss` lists it by name" in flat, (
        "SAMPLE_CLIP.md must say only installer.iss names the clip"
    )
    assert "`installer.iss` and `installer_embed.iss` list it by name" not in flat, (
        "SAMPLE_CLIP.md must not claim installer_embed.iss lists the clip by name"
    )


def test_build_doc_method_a_output_matches_the_spec(docs_by_file: dict[str, str]) -> None:
    """BUILD.md must name the output file the onefile spec actually writes."""
    build_md = docs_by_file.get("BUILD.md", "")
    spec = (
        Path(__file__).resolve().parent.parent
        / "whisper_project_onefile.spec"
    ).read_text(encoding="utf-8")
    m = re.search(r"name='([^']+Portable)'", spec)
    assert m is not None, "onefile spec must still name its exe"
    exe_name = m.group(1)
    assert exe_name in build_md, (
        f"BUILD.md must name the spec's actual output file {exe_name}"
    )
    assert "dist\\WhisperTranscriberSuite-vX.Y.Z-Portable.exe" not in build_md, (
        "BUILD.md must not promise a version-derived onefile name"
    )


def test_build_doc_macos_workflow_triggers_match_the_workflow_file(docs_by_file: dict[str, str]) -> None:
    """BUILD.md must describe macos-app.yml's real triggers."""
    build_md = docs_by_file.get("BUILD.md", "")
    flat = re.sub(r"\s+", " ", build_md)
    workflow = (
        Path(__file__).resolve().parent.parent / ".github" / "workflows" / "macos-app.yml"
    ).read_text(encoding="utf-8")
    assert "workflow_dispatch" in workflow and re.search(r"push:\s*\n\s*branches:", workflow), (
        "macos-app.yml is expected to allow dispatch and branch pushes"
    )
    assert "is `workflow_dispatch`-only" not in flat, (
        "BUILD.md must not claim macos-app.yml only runs on manual dispatch"
    )
    assert "runs on manual dispatch or a push to its own build branches" in flat, (
        "BUILD.md must state macos-app.yml's dispatch + branch-push triggers"
    )


def test_cloud_stt_doc_labels_match_the_advanced_dialog(docs_by_file: dict[str, str]) -> None:
    """CLOUD_STT.md's setup steps must name the real box title and dropdown entry."""
    from core.backends.availability import engine_choices

    cloud_md = docs_by_file.get("CLOUD_STT.md", "")
    flat = re.sub(r"\s+", " ", cloud_md)
    gemini_label = next(label for label, value in engine_choices(False)
                        if value == "cloud_stt")
    assert "Cloud Speech-to-Text (Gemini)" in flat, (
        "CLOUD_STT.md must name the Advanced dialog's Gemini box title"
    )
    assert gemini_label in flat, (
        "CLOUD_STT.md must name the Backend dropdown's human label for cloud_stt"
    )
    assert "dropdown to `cloud_stt`" not in flat, (
        "CLOUD_STT.md must not present the internal value as a dropdown choice"
    )


def test_cloud_stt_docs_do_not_claim_a_shown_gemini_minute_cap(docs_by_file: dict[str, str]) -> None:
    """No Gemini free-minutes figure is displayed anywhere in the Advanced dialog."""
    for name in ("CLOUD_STT.md", "CONFIG.md"):
        flat = re.sub(r"\s+", " ", docs_by_file.get(name, ""))
        assert "figure shown in the Advanced dialog" not in flat, (
            f"{name} must not claim cloud_stt_free_minutes_cap is shown in the UI"
        )
    flat = re.sub(r"\s+", " ", docs_by_file.get("CLOUD_STT.md", ""))
    assert "Cloud minutes used so far" in flat, (
        "CLOUD_STT.md must describe the actual minutes label"
    )


def test_cloud_stt_google_doc_bucket_field_is_always_visible(docs_by_file: dict[str, str]) -> None:
    """The Cloud Storage bucket entry is always shown; batch mode only greys it out."""
    doc_md = docs_by_file.get("CLOUD_STT_GOOGLE.md", "")
    flat = re.sub(r"\s+", " ", doc_md)
    # app/dialogs/advanced.py grids the bucket entry unconditionally and
    # _refresh_gcloud_dynamic only toggles state normal/disabled.
    assert "the bucket entry is greyed out while batch mode is off" in flat, (
        "CLOUD_STT_GOOGLE.md must describe the greyed-out state"
    )
    assert "field, which only appears when batch mode is on" not in flat, (
        "CLOUD_STT_GOOGLE.md must not claim the bucket field is conditionally shown"
    )


def test_tutorial_names_the_published_release_assets(docs_by_file: dict[str, str]) -> None:
    """The tutorial must name the artifacts check_public_release.py accepts."""
    from tools.check_public_release import ASSET

    tut_md = docs_by_file.get("INSTALL_AND_USE.md") or ""
    if not tut_md:
        tut_path = Path(__file__).resolve().parent.parent / "docs" / "tutorial" / "INSTALL_AND_USE.md"
        tut_md = tut_path.read_text(encoding="utf-8")
    flat = re.sub(r"\s+", " ", tut_md)
    assert "WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe" in flat, (
        "tutorial must name the published Windows installer asset"
    )
    assert "WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip" in flat, (
        "tutorial must name the published Portable zip asset"
    )
    assert "Setup-Standard" not in flat, (
        "no released artifact is named Setup-Standard"
    )
    # sanity: the patterns really allow the names the doc pins
    assert ASSET.match("WhisperTranscriberSuite-Installer-Windows-v2.5.0.exe")


def test_tutorial_default_formats_match_config(docs_by_file: dict[str, str]) -> None:
    """The tutorial's default formats line must match DEFAULT_CONFIG."""
    from core.config import DEFAULT_CONFIG

    tut_path = Path(__file__).resolve().parent.parent / "docs" / "tutorial" / "INSTALL_AND_USE.md"
    flat = re.sub(r"\s+", " ", tut_path.read_text(encoding="utf-8"))
    expected = "` + `".join(DEFAULT_CONFIG["output_formats"])
    assert f"Default is `{expected}`." in flat, (
        "tutorial must state the DEFAULT_CONFIG output_formats as the default"
    )


def test_release_process_doc_version_sources_are_honest(docs_by_file: dict[str, str]) -> None:
    """RELEASE_PROCESS.md must not claim the root specs derive a version."""
    rel_md = docs_by_file.get("RELEASE_PROCESS.md", "")
    flat = re.sub(r"\s+", " ", rel_md)
    # The Windows specs use fixed output names; the macOS spec reads the version
    # (core.__version__, whisper_project_mac.spec:87).
    assert "derive their version from these sources" not in flat, (
        "RELEASE_PROCESS.md must not claim the root PyInstaller specs derive "
        "the version"
    )
    assert "specs read the version from `pyproject.toml` automatically" not in flat, (
        "RELEASE_PROCESS.md must not claim the specs read pyproject.toml"
    )


def test_release_process_doc_points_at_real_migration_code(docs_by_file: dict[str, str]) -> None:
    """RELEASE_PROCESS.md must point at the installer's real migration code."""
    installer = (
        Path(__file__).resolve().parent.parent / "installer_embed.iss"
    ).read_text(encoding="utf-8")
    rel_md = docs_by_file.get("RELEASE_PROCESS.md", "")
    flat = re.sub(r"\s+", " ", rel_md)
    assert "MigrateOldAppData" not in installer, (
        "assumption check: the installer must not gain a MigrateOldAppData "
        "function (then this doc pointer could return)"
    )
    assert "`MigrateOldAppData`" not in flat, (
        "RELEASE_PROCESS.md must not cite a nonexistent MigrateOldAppData"
    )
    assert "`core.config.migrate_legacy_app_data`" in flat, (
        "RELEASE_PROCESS.md must point at the real migration helpers"
    )


def test_release_process_step8_lists_the_published_assets(docs_by_file: dict[str, str]) -> None:
    """Step 8 must list the one installer exe and the portable zip, not three exes."""
    rel_md = docs_by_file.get("RELEASE_PROCESS.md", "")
    flat = re.sub(r"\s+", " ", rel_md)
    assert "* Three `*.exe` files" not in flat, (
        "Step 8 must not tell the maintainer to upload three exe files"
    )
    assert "One `WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe`" in flat, (
        "Step 8 must list the published installer asset"
    )


def test_speed_meter_doc_does_not_describe_a_wizard_benchmark(docs_by_file: dict[str, str]) -> None:
    """The hardware wizard has no speed benchmark, so SPEED_METER.md must not cite one."""
    wizard = (
        Path(__file__).resolve().parent.parent / "app" / "widgets" / "hardware_wizard.py"
    ).read_text(encoding="utf-8")
    assert "no speed benchmark" in wizard, (
        "assumption check: the wizard must still document that it has no benchmark"
    )
    flat = re.sub(r"\s+", " ", docs_by_file.get("SPEED_METER.md", ""))
    assert "wizard's benchmark" not in flat, (
        "SPEED_METER.md must not reference a hardware-wizard benchmark that does not exist"
    )
    assert "The hardware wizard runs no speed benchmark" in flat, (
        "SPEED_METER.md must state the wizard has no benchmark"
    )


def test_mcp_docs_describe_the_configurable_gpu_temperature_limit(docs_by_file: dict[str, str]) -> None:
    from core.server.mcp_control import SAFE_KEYS

    doc = docs_by_file["AI_ASSISTANTS.md"]
    for key in SAFE_KEYS:
        if key.startswith("gpu_temperature_limit_"):
            assert f"`{key}`" in doc
    assert "The temperature limit paces transcription on supported NVIDIA GPUs" in doc


def test_formats_in_docs(user_docs_content: str) -> None:
    """Every standard writer format must appear in the docs."""
    formats = core.writers.supported_formats()
    formats = [f for f in formats if f != "smtv_docx"]
    missing = []
    for fmt in formats:
        variations = [fmt, fmt.replace("_", " "), fmt.replace("_", "")]
        found = False
        for var in variations:
            if re.search(r'\b' + re.escape(var) + r'\b', user_docs_content, re.IGNORECASE):
                found = True
                break
        if not found:
            missing.append(fmt)
    assert not missing, f"Output formats missing from docs: {missing}"


def test_shortcuts_in_docs(user_docs_content: str) -> None:
    """Every bound keyboard shortcut must be documented."""
    # Statically extract shortcuts bound via shortcuts.bind_shortcut in app/
    app_dir = os.path.join(os.path.dirname(__file__), "..", "app")
    bound_keys = set()
    for root, _, files in os.walk(app_dir):
        for file in files:
            if not file.endswith(".py"):
                continue
            filepath = os.path.join(root, file)
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()
            tree = ast.parse(content, filename=filepath)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Attribute) and node.func.attr == 'bind_shortcut':
                        if (len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
                                and isinstance(node.args[1].value, str)):
                            bound_keys.add(node.args[1].value)

    # Some keys map directly to characters, some to names like "Return", "Escape".
    # Check if a known representation exists in the docs.
    # We will assume a case-insensitive check of common patterns (Ctrl+O, Esc, etc.)
    missing = []
    for key in bound_keys:
        if len(key) == 1:
            pattern = rf"(Ctrl\+{key.upper()}|Cmd\+{key.upper()})"
        elif key == "Return":
            pattern = r"(Ctrl\+Enter|Cmd\+Enter)"
        elif key == "Escape":
            pattern = r"(Esc|Escape)"
        else:
            pattern = key
            
        if not re.search(pattern, user_docs_content, re.IGNORECASE):
            missing.append(key)
            
    assert not missing, f"Bound shortcuts missing from docs: {missing}"


def test_offline_behaviour_in_docs(user_docs_content: str) -> None:
    """Offline behaviour test domains/IPs from core/offline.py must be documented."""
    check_items = [core.offline.SELF_TEST_ADDRESS, core.offline.SELF_TEST_NAME]
    missing = []
    for item in check_items:
        if item not in user_docs_content:
            missing.append(item)
    assert not missing, f"Offline behaviour items missing from docs: {missing}"


def test_live_chunk_lengths_in_docs(docs_by_file: dict[str, str]) -> None:
    """The default min/max chunk lengths from SegmenterConfig must be accurately reflected in LIVE.md."""
    cfg = core.live.SegmenterConfig()
    live_md = docs_by_file.get("LIVE.md", "")
    
    max_chunk_pattern = rf"\b{int(cfg.max_chunk_s)}\s*s\b"
    min_chunk_pattern = rf"\b{int(cfg.min_chunk_s)}\s*-\s*{int(cfg.max_chunk_s)}\s*s\b"
    
    found_max = bool(re.search(max_chunk_pattern, live_md))
    found_min_max = bool(re.search(min_chunk_pattern, live_md))
    
    assert found_max and found_min_max, f"Chunk lengths {cfg.min_chunk_s} and {cfg.max_chunk_s} missing or incorrectly documented in LIVE.md"


def _slug(heading: str) -> str:
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def _anchors(markdown: str) -> set[str]:
    return {_slug(m.group(1)) for m in re.finditer(r"^#+ (.+)$", markdown, re.M)}


def test_relative_links_and_anchors_between_docs(docs_by_file: dict[str, str]) -> None:
    """Every relative link in the documentation must resolve to a valid file and anchor."""
    for filename, content in docs_by_file.items():
        if filename in ("CHANGELOG.md", "DECISIONS.md"):
            continue
            
        for target in _links(content):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            path, _, anchor = target.partition("#")
            
            if not path:
                # Same file anchor
                own_anchors = _anchors(content)
                assert anchor in own_anchors, f"Broken link in {filename}: #{anchor}"
                continue
                
            # Path resolution
            # If path points to ../core or similar, just skip or resolve relative to docs
            target_path = os.path.normpath(os.path.join(DOCS_DIR, *path.split("/")))
            assert os.path.exists(target_path), f"Broken link in {filename}: {target} -> {target_path} not found"
            
            if anchor and target_path.endswith(".md"):
                with open(target_path, "r", encoding="utf-8") as tf:
                    target_content = tf.read()
                target_anchors = _anchors(target_content)
                assert anchor in target_anchors, f"Broken link anchor in {filename}: {target} -> #{anchor} not found in {path}"



def test_config_output_formats_complete(docs_by_file: dict[str, str]) -> None:
    """CONFIG.md's output_formats row must explicitly name all standard formats."""
    config_md = docs_by_file.get("CONFIG.md", "")
    # Find the output_formats row description cell
    m = re.search(r'\| `output_formats` \| array of strings \| .*? \| Subset of ([^|]+) \|', config_md)
    assert m is not None, "Could not find output_formats row in CONFIG.md"
    
    subset_text = m.group(1)
    
    formats = core.writers.supported_formats()
    formats = [f for f in formats if f != "smtv_docx"]
    
    missing = []
    for fmt in formats:
        # express_scribe is often written with a space
        variations = [fmt, fmt.replace("_", " ")]
        found = False
        for var in variations:
            if re.search(r'\b' + re.escape(var) + r'\b', subset_text, re.IGNORECASE):
                found = True
                break
        if not found:
            missing.append(fmt)
            
    assert not missing, f"Formats missing from CONFIG.md output_formats row: {missing}"
