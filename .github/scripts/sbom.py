"""Finish and check the CycloneDX SBOM make_sbom.sh writes for loupe's Python package.

Usage: sbom.py finish SBOM, then sbom.py check SBOM

cyclonedx-py lists the wheel it was given, loupe-scan, as a file on the machine that built it, by its path and with no
package URL. finish names it as PyPI does, as the release uploads that wheel there: the package URL
pkg:pypi/loupe-scan@VERSION, and its page on PyPI in place of the path, keeping the wheel's SHA-256. check fails
unless the SBOM is CycloneDX 1.6 with no time or serial number, listing loupe-scan at the package's version and each
package .github/action-requirements.txt pins at the version it pins, setuptools aside, as it builds loupe and isn't
installed with it, and nothing else, each with its package URL, and loupe-scan depending on packages it lists.
"""

from __future__ import annotations

import json
import re
import runpy
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
LOCK = ROOT / ".github" / "action-requirements.txt"
PINNED = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", re.MULTILINE)


def normalized(name: str) -> str:
    """A package's name as PyPI compares names."""
    return re.sub(r"[-_.]+", "-", name).lower()


def package_version() -> str:
    version: str = runpy.run_path(str(ROOT / "src" / "loupe_scan" / "_version.py"))["__version__"]
    return version


def finish(bom: dict[str, Any], version: str) -> dict[str, Any]:
    """bom with loupe-scan named as PyPI names it. Raises ValueError unless it lists loupe-scan at version once."""
    found = [component for component in bom["components"] if normalized(component["name"]) == "loupe-scan"]
    if len(found) != 1 or found[0]["version"] != version:
        raise ValueError(f"the SBOM should list loupe-scan {version} once")
    (loupe,) = found
    loupe["purl"] = f"pkg:pypi/loupe-scan@{version}"
    for reference in loupe.get("externalReferences", []):
        if reference.get("type") == "distribution" and str(reference.get("url", "")).startswith("file:"):
            reference["url"] = f"https://pypi.org/project/loupe-scan/{version}/"
            reference["comment"] = "The wheel the release uploads to PyPI"
    return bom


def problems(bom: dict[str, Any], lock: str, version: str) -> list[str]:
    """What's wrong with bom, given the text of the lock and the package's version."""
    found = []
    if bom.get("bomFormat") != "CycloneDX" or bom.get("specVersion") != "1.6":
        found.append("it isn't a CycloneDX 1.6 SBOM")
    if "serialNumber" in bom or "timestamp" in bom.get("metadata", {}):
        found.append("it holds a serial number or a time, so it isn't the same each time")
    expected = {normalized(name): pin for name, pin in PINNED.findall(lock)}
    expected.pop("setuptools", None)
    expected["loupe-scan"] = version
    listed = {}
    for component in bom.get("components", []):
        name = normalized(component["name"])
        listed[name] = component["version"]
        if component.get("purl") != f"pkg:pypi/{name}@{component['version']}":
            found.append(f"{name}'s package URL is {component.get('purl')}")
        for reference in component.get("externalReferences", []):
            if str(reference.get("url", "")).startswith("file:"):
                found.append(f"{name} names a file on the machine that built the SBOM")
    if listed != expected:
        found.append(
            f"it lists {sorted(listed.items())}, where the lock and the package give {sorted(expected.items())}"
        )
    references = {component["bom-ref"] for component in bom.get("components", [])}
    depends = [
        entry.get("dependsOn", []) for entry in bom.get("dependencies", []) if entry["ref"] == f"loupe-scan=={version}"
    ]
    if len(depends) != 1 or not depends[0] or not set(depends[0]) <= references:
        found.append("loupe-scan doesn't depend on packages the SBOM lists")
    return found


def main(arguments: list[str]) -> int:
    if len(arguments) != 2 or arguments[0] not in ("finish", "check"):
        print(__doc__, file=sys.stderr)
        return 2
    command, name = arguments
    path = Path(name)
    bom = json.loads(path.read_text(encoding="utf-8"))
    version = package_version()
    if command == "finish":
        path.write_text(json.dumps(finish(bom, version), indent=2) + "\n", encoding="utf-8")
        return 0
    found = problems(bom, LOCK.read_text(encoding="utf-8"), version)
    for problem in found:
        print(problem, file=sys.stderr)
    if not found:
        print(f"The SBOM lists loupe-scan {version} and the packages the lock pins for it.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
