import tomllib
from pathlib import Path

import pytest

from yorath.distribution.manifest import load_manifest
from yorath.schema import alembic_head
from yorath.settings import get_settings

ROOT = Path(__file__).resolve().parents[3]


def test_manifest_loads_and_is_pinned():
    m = load_manifest(get_settings().manifest_path)
    assert m.distribution.name == "yorath"
    assert m.images.ollama.startswith("ollama/ollama:0.")
    assert m.images.postgres.startswith("pgvector/pgvector:pg")
    assert m.runtimes.runsc and m.runtimes.codex_cli


@pytest.mark.covers("INV-DIST-1")
def test_schema_version_matches_alembic_head():
    m = load_manifest(get_settings().manifest_path)
    assert alembic_head() == m.distribution.schema_version


def test_hardware_matrix_from_spike():
    m = load_manifest(get_settings().manifest_path)
    assert m.tier_for(vcpu=1, ram_gb=1).local_mode is False
    assert m.tier_for(vcpu=4, ram_gb=8).tier == "minimum"
    assert m.tier_for(vcpu=8, ram_gb=8).tier == "acceptable"
    assert m.tier_for(vcpu=16, ram_gb=16).tier == "recommended"
    # A10: nvidia-smi 23028 MiB, the installer writes whole GiB: 22, not the 24 on the box
    gpu = m.tier_for(vcpu=18, ram_gb=32, vram_gb=22)
    assert gpu.tier == "gpu" and gpu.model == m.models.default_gpu and gpu.reranking
    assert m.tier_for(vcpu=18, ram_gb=32, vram_gb=8).tier == "recommended"  # too little VRAM: CPU
    assert m.ollama.max_loaded_models == 2 and m.ollama.context_length == 4096


def test_journal_retention_from_manifest():
    m = load_manifest(get_settings().manifest_path)
    assert m.journal.trace_retention_days == 30


def test_the_namespace_gateway_image_is_pinned_in_one_place():
    """The manifest names the mitmproxy the gateway image is built on; the defaults of the
    Dockerfile and of Compose, used when the environment is not rendered, say the same."""
    m = load_manifest(ROOT / "distribution.yaml")
    assert (m.namespace_gateway.mitmproxy, m.namespace_gateway.python) == (
        "12.3.1",
        "python:3.13-slim",
    )
    dockerfile = (ROOT / "installer" / "Dockerfile.ns-gateway").read_text()
    assert "ARG YORATH_MITMPROXY_VERSION=12.3.1\n" in dockerfile
    assert "ARG PYTHON_IMAGE=python:3.13-slim\n" in dockerfile
    compose = (ROOT / "installer" / "compose.yaml").read_text()
    assert "YORATH_MITMPROXY_VERSION: ${YORATH_MITMPROXY_VERSION:-12.3.1}" in compose
    assert "PYTHON_IMAGE: ${YORATH_IMAGE_PYTHON_GATEWAY:-python:3.13-slim}" in compose


def test_the_core_does_not_depend_on_mitmproxy():
    """mitmproxy lives in the gateway image only: its dependencies must not enter the core."""
    project = tomllib.loads((ROOT / "core" / "pyproject.toml").read_text())
    names = [
        d.split(">")[0].split("=")[0].split("[")[0] for d in project["project"]["dependencies"]
    ]
    assert "fastapi" in names  # the anchor: the list is read
    assert "mitmproxy" not in names
    assert "mitmproxy" not in (ROOT / "core" / "uv.lock").read_text()
