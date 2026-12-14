"""Corpus fetch safety: approval required, hashes verified, mismatches rejected (no network)."""

from __future__ import annotations

import hashlib
import io
import json

import pytest

from verified_reply.intake import corpus

GOOD = b"PAR1 tiny fake parquet bytes PAR1"


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _fake_network(payload: bytes, published: bytes, calls: list[str]):
    tree = [{"type": "file", "path": "data/train-00000-of-00001.parquet",
             "size": len(published),
             "lfs": {"oid": hashlib.sha256(published).hexdigest(), "size": len(published)}},
            {"type": "file", "path": "data/README.md", "size": 3}]

    def urlopen(url, timeout=None):
        calls.append(url)
        if "/api/datasets/" in url:
            return _Resp(json.dumps(tree).encode())
        return _Resp(payload)

    return urlopen


def test_refuses_without_approval_and_prints_size_first(monkeypatch, tmp_path):
    calls: list[str] = []
    monkeypatch.setattr(corpus, "urlopen", _fake_network(GOOD, GOOD, calls))
    lines: list[str] = []
    with pytest.raises(corpus.CorpusError, match="--approve-download"):
        corpus.fetch("1k", approve=False, root=tmp_path, out=lines.append)
    assert any("download size" in line for line in lines)
    assert not any("/resolve/" in c for c in calls)
    assert not list(tmp_path.rglob("*.parquet"))


def test_verifies_hashes_and_writes_manifest(monkeypatch, tmp_path):
    calls: list[str] = []
    monkeypatch.setattr(corpus, "urlopen", _fake_network(GOOD, GOOD, calls))
    manifest = corpus.fetch("1k", approve=True, root=tmp_path, out=lambda _m: None)
    spec = corpus.TIERS["1k"]
    assert manifest["revision"] == spec.revision
    assert "CC BY 4.0" in manifest["attribution"] and "Sinabis GmbH" in manifest["attribution"]
    assert manifest["files"] == [{"path": "data/train-00000-of-00001.parquet",
                                  "bytes": len(GOOD),
                                  "sha256": hashlib.sha256(GOOD).hexdigest()}]
    assert any(f"/resolve/{spec.revision}/data/" in c for c in calls)
    assert corpus.verify("1k", tmp_path)["tier"] == "1k"
    (tmp_path / "1k" / "data" / "train-00000-of-00001.parquet").write_bytes(b"tampered")
    with pytest.raises(corpus.CorpusError, match="SHA-256"):
        corpus.verify("1k", tmp_path)


def test_rejects_a_mismatched_file(monkeypatch, tmp_path):
    monkeypatch.setattr(corpus, "urlopen", _fake_network(b"evil bytes!", GOOD, []))
    with pytest.raises(corpus.CorpusError, match="mismatch"):
        corpus.fetch("1k", approve=True, root=tmp_path, out=lambda _m: None)
    assert not list(tmp_path.rglob("*.parquet*"))
    assert not corpus.manifest_path("1k", tmp_path).exists()


def test_cli_refuses_without_approval(monkeypatch, capsys):
    from verified_reply.cli import main

    monkeypatch.setattr(corpus, "urlopen", _fake_network(GOOD, GOOD, []))
    assert main(["corpus", "fetch", "--tier", "1k"]) == 2
    assert "--approve-download" in capsys.readouterr().out


def test_pinned_10k_revision_and_hash():
    spec = corpus.TIERS["10k"]
    assert spec.revision == "4b8e73e28074c94b9c70934501bee1ed8c98e395"
    assert spec.pinned_files[0][2] == (
        "4c016783ff5f69211f869448d8d87f24044e055deed0304d48793401383f4175")
