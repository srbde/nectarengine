"""Test configuration ensuring local sources are importable."""

import sys

import httpcore2
import httpx2

sys.modules["httpcore"] = httpcore2
sys.modules["httpx"] = httpx2

from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = PROJECT_ROOT / "src"

if SRC_PATH.exists():
    sys.path.insert(0, str(SRC_PATH))


def pytest_collection_modifyitems(config, items):
    offline_files = {
        "test_utils.py",
        "test_nodeslist_cache.py",
        "test_find_many.py",
    }

    for item in items:
        module_path = item.fspath
        if module_path:
            filename = Path(module_path).name

            is_offline = filename in offline_files

            if not is_offline:
                item.add_marker(pytest.mark.network)
                item.add_marker(pytest.mark.vcr)


@pytest.fixture(autouse=True)
def _skip_unrecorded_beacon_lookups(request, monkeypatch):
    """Avoid unrecorded beacon.peakd.com lookups when replaying legacy VCR cassettes.

    Tests whose cassettes were recorded before beacon discovery (or offline tests)
    only contain sidechain RPC interactions against the default endpoint. Returning
    ``[]`` from ``Nodes.beacon`` / ``Nodes.beacon_history`` lets ``Api`` fall back to
    its default URLs without failing VCR playback or depending on local cache state.
    """
    from nectarengine.nodeslist import Nodes

    module_stem = Path(str(request.node.fspath)).stem
    cls_name = request.cls.__name__ if request.cls is not None else None
    cassette_name = (
        f"{cls_name}.{request.node.name}.yaml" if cls_name else f"{request.node.name}.yaml"
    )
    cassette_path = PROJECT_ROOT / "tests" / "cassettes" / module_stem / cassette_name

    if module_stem in {"test_nodeslist", "test_nodeslist_cache"}:
        return

    has_recorded_beacon = cassette_path.exists() and "beacon.peakd.com" in cassette_path.read_text(
        encoding="utf-8", errors="ignore"
    )
    if not has_recorded_beacon:
        monkeypatch.setattr(Nodes, "beacon", lambda self, *a, **kw: [])
        monkeypatch.setattr(Nodes, "beacon_history", lambda self, *a, **kw: [])
