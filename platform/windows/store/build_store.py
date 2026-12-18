"""Freeze, stage and pack a CPU-only Store build from a committed checkout."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tomllib

from build_msix import _identity, pack_msix, stage_package
from build_payload import _hash, build_payload
from make_assets import make_assets


def verify_inputs(snapshot: Path, inventory: dict[str, str]) -> None:
    """Check the published stage against the build's frozen model pins and notices."""
    manifest = json.loads((snapshot / "core/model_manifest.json").read_text(encoding="utf-8"))
    pins = manifest["Systran/faster-whisper-tiny"]["files"]
    expected = {"app/store-tiny/" + name: pin["sha256"] for name, pin in pins.items()}
    expected["app/COPYING.GPLv3.txt"] = _hash(snapshot / "platform/windows/store/COPYING.GPLv3.txt")
    for name, digest in expected.items():
        if inventory.get(name) != digest:
            raise ValueError(f"Missing or incorrect Store input: {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--makeappx", type=Path, required=True)
    parser.add_argument("--sdk-version", help="Default: SDK directory above x64")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--identity")
    parser.add_argument("--publisher")
    parser.add_argument("--publisher-display-name")
    parser.add_argument("--test-unsigned", action="store_true",
                        help="Use only the isolated test identity and unsigned-test OID")
    parser.add_argument("--test-version", help="Also pack this lower version for upgrade testing")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[3]
    output = args.output_dir.resolve()
    if output.is_relative_to(repo):
        parser.error("Select a new output directory outside the source tree")
    sdk = args.makeappx.resolve(strict=True)
    with (repo / "pyproject.toml").open("rb") as stream:
        version = tomllib.load(stream)["project"]["version"] + ".0"
    supplied = args.identity, args.publisher, args.publisher_display_name
    if args.test_unsigned:
        if any(item is not None for item in supplied):
            parser.error("Do not pass Partner Center identity fields for an unsigned test")
        # Match the isolated example identity used by the packaging contract tests.
        identity, publisher, label = "Example.Whisper", "CN=Example", "Example"
    else:
        if args.test_version or not all(item and item.strip() for item in supplied):
            parser.error("Supply all three Partner Center fields and no test version")
        identity, publisher, label = supplied
    versions = [version]
    if args.test_version:
        _identity(identity, publisher, args.test_version, True)
        if tuple(map(int, args.test_version.split("."))) >= tuple(map(int, version.split("."))):
            parser.error("The upgrade fixture must have a lower version")
        versions.insert(0, args.test_version)
    _identity(identity, publisher, version, args.test_unsigned)
    output.mkdir(parents=True)
    build_payload(repo_root=repo, python=Path(sys.executable), build_dir=output / "record",
                  dist_dir=output / "dist", work_dir=output / "work", makeappx=sdk,
                  sdk_version=args.sdk_version or sdk.parent.parent.name, download_policy="omit")
    logos = output / "logos"
    snapshot = output / "record/source-snapshot"
    make_assets(snapshot / "assets/whisper.png", logos)
    for package_version in versions:
        stage = output / ("stage-" + package_version)
        inventory = stage_package(
            payload=output / "dist/WhisperTranscriberSuite", assets=logos, destination=stage,
            identity=identity, publisher=publisher, publisher_display_name=label,
            version=package_version, download_policy="omit", test_unsigned=args.test_unsigned,
        )
        verify_inputs(snapshot, inventory)
        suffix = "-TestUnsigned" if args.test_unsigned else ""
        package = output / f"WhisperTranscriberSuite-{package_version}-x64{suffix}.msix"
        pack_msix(stage, package, sdk)
        print(package)


if __name__ == "__main__":
    main()
