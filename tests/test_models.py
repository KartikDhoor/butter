"""Tests for the model registry, downloader, and `butter model` (Session 7.13)."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from butter.cli import handle_model_cli, main
from butter.providers.models import (
    ChecksumError,
    DiskSpaceError,
    DownloadError,
    DownloadPlan,
    GGUFSanityError,
    ModelEntry,
    ModelError,
    ModelRegistry,
    RegistryError,
    check_disk_space,
    destination_name,
    download_file,
    format_model_table,
    gguf_header_ok,
    parse_model_spec,
    plan_download,
    prepare_repo_plan,
    register_downloaded,
    resolve_repo_file,
    sanitize_component,
    sha256_file,
    suggest_models,
)

PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def _isolate_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test away from the real ~/.butter registry and models folder."""
    monkeypatch.setattr(
        "butter.providers.models.default_registry_path", lambda: tmp_path / "models.toml"
    )
    monkeypatch.setattr(
        "butter.providers.models.default_models_dir", lambda: tmp_path / "models"
    )


def _resolver(_host: str) -> tuple[str, ...]:
    return (PUBLIC_IP,)


def gguf_bytes(size: int = 4096, version: int = 3) -> bytes:
    """Build a plausible GGUF byte string of an exact size."""
    header = b"GGUF" + struct.pack("<I", version) + b"\x00" * 16
    return header + b"\x00" * max(0, size - len(header))


class ModelServer:
    """Mock httpx transport that mimics a Range-capable model host."""

    def __init__(
        self,
        payload: bytes,
        *,
        declared_size: int | None = None,
        redirect_to: str | None = None,
        content_disposition: str | None = None,
        etag: str = "",
        ignore_range: bool = False,
    ) -> None:
        self.payload = payload
        self.declared_size = len(payload) if declared_size is None else declared_size
        self.redirect_to = redirect_to
        self.content_disposition = content_disposition
        self.etag = etag
        self.ignore_range = ignore_range
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.redirect_to and request.url.path == "/start.gguf":
            return httpx.Response(302, headers={"location": self.redirect_to})
        headers: dict[str, str] = {"content-length": str(self.declared_size)}
        if self.etag:
            headers["x-linked-etag"] = self.etag
        if self.content_disposition:
            headers["content-disposition"] = self.content_disposition
        if request.method == "HEAD":
            return httpx.Response(200, headers=headers)
        range_header = request.headers.get("range")
        if range_header and not self.ignore_range:
            start = int(range_header.split("=")[1].rstrip("-"))
            body = self.payload[start:]
            headers["content-range"] = f"bytes {start}-{len(self.payload) - 1}/{len(self.payload)}"
            headers["content-length"] = str(len(body))
            return httpx.Response(206, content=body, headers=headers)
        if self.declared_size != len(self.payload) and not range_header:
            body = self.payload[: self.declared_size]
            return httpx.Response(200, content=body, headers=headers)
        return httpx.Response(200, content=self.payload, headers=headers)

    def client(self) -> httpx.Client:
        return httpx.Client(
            transport=httpx.MockTransport(self.handler),
            follow_redirects=False,
            timeout=5,
        )


def _plan(tmp_path: Path, payload: bytes, **kwargs: Any) -> tuple[DownloadPlan, ModelServer]:
    server = ModelServer(payload, **kwargs)
    plan = plan_download(
        "https://models.test/file.gguf",
        dest=tmp_path / "models" / "demo.gguf",
        client=server.client(),
        resolver=_resolver,
    )
    return plan, server


def _registry(tmp_path: Path) -> ModelRegistry:
    return ModelRegistry(path=tmp_path / "models.toml", models_dir=tmp_path / "models")


def _config(tmp_path: Path, *, offline: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        llama_models_dir=str(tmp_path / "models"),
        llama_vram_mb=0,
        llama_binary="auto",
        llama_attach="",
        offline=offline,
        no_web=False,
    )


# -- specs, names, GGUF -------------------------------------------------------


def test_parse_model_spec_forms() -> None:
    """Repo, repo:quant, and URL specs split as the plan describes."""
    assert parse_model_spec("Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:Q4_K_M") == (
        "repo",
        "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF\x00Q4_K_M",
    )
    assert parse_model_spec("org/model") == ("repo", "org/model\x00")
    assert parse_model_spec("https://example.com/a.gguf") == (
        "url",
        "https://example.com/a.gguf",
    )
    # A colon that is not a quant stays part of the repo text.
    assert parse_model_spec("org/model:main") == ("repo", "org/model:main\x00")
    with pytest.raises(ModelError):
        parse_model_spec("  ")


def test_destination_names_ignore_traversal_and_server_names(tmp_path: Path) -> None:
    """Bad repo and file names cannot escape the models folder."""
    assert sanitize_component("../../evil") == "evil"
    assert sanitize_component("C:\\Windows\\system32") == "C-Windows-system32"
    assert sanitize_component("...") == "model"
    name = destination_name("org/../../../etc/passwd", "Q4_K_M", "../../evil.gguf")
    assert name == "passwd-q4_k_m.gguf"
    assert "/" not in name and "\\" not in name
    dest = tmp_path / "models" / name
    assert dest.resolve().is_relative_to((tmp_path / "models").resolve())


def test_gguf_header_check_accepts_magic_and_version(tmp_path: Path) -> None:
    """A GGUF magic with version 1-3 passes; text or truncation fails."""
    good = tmp_path / "good.gguf"
    good.write_bytes(gguf_bytes(64))
    assert gguf_header_ok(good) is True
    text = tmp_path / "text.gguf"
    text.write_bytes(b"not a model at all")
    assert gguf_header_ok(text) is False
    assert gguf_header_ok(tmp_path / "missing.gguf") is False


# -- registry -----------------------------------------------------------------


def test_registry_round_trip(tmp_path: Path) -> None:
    """models.toml round-trips all fields and stays hand-editable TOML."""
    registry = _registry(tmp_path)
    entry = ModelEntry(
        name="qwen-7b-q4",
        path=(tmp_path / "models" / "qwen.gguf").as_posix(),
        repo="org/model",
        file="qwen-q4.gguf",
        quant="Q4_K_M",
        size_bytes=123,
        sha256="ab" * 32,
        ctx=8192,
        ngl=20,
        tool_call_ok="native",
        tokens_per_s=6.2,
        last_used="2027-04-01",
    )
    registry.add(entry)
    assert registry.path.is_file()
    raw = registry.path.read_text(encoding="utf-8")
    assert "[models.qwen-7b-q4]" in raw
    reloaded = ModelRegistry(path=registry.path, models_dir=registry.models_dir)
    loaded = reloaded.get("QWEN-7B-Q4")
    assert loaded is not None
    assert loaded.quant == "Q4_K_M"
    assert loaded.ngl == 20
    assert loaded.tokens_per_s == 6.2

    with pytest.raises(RegistryError):
        registry.add(entry)
    registry.add(entry, replace=True)
    registry.update("qwen-7b-q4", ngl=24)
    assert registry.get("qwen-7b-q4").ngl == 24  # type: ignore[union-attr]
    registry.mark_used("qwen-7b-q4")
    assert registry.get("qwen-7b-q4").last_used  # type: ignore[union-attr]
    assert registry.remove("qwen-7b-q4") is not None
    assert registry.entries() == []
    with pytest.raises(RegistryError):
        registry.update("missing", ngl=1)


def test_registry_scan_adds_only_new_gguf_files(tmp_path: Path) -> None:
    """Scan registers GGUF files once and skips other files."""
    models = tmp_path / "models"
    (models / "nested").mkdir(parents=True)
    (models / "a.gguf").write_bytes(gguf_bytes(64))
    (models / "nested" / "b.gguf").write_bytes(gguf_bytes(64))
    (models / "notes.txt").write_text("x", encoding="utf-8")
    registry = _registry(tmp_path)
    added = registry.scan()
    assert sorted(entry.name for entry in added) == ["a", "b"]
    assert registry.scan() == []
    assert len(registry.entries()) == 2


def test_format_model_table_shows_required_columns(tmp_path: Path) -> None:
    """The list shows name, quant, size, last used, and tool-call status."""
    entry = ModelEntry(
        name="m",
        path=(tmp_path / "m.gguf").as_posix(),
        quant="Q4_K_M",
        size_bytes=4_000_000_000,
        last_used="2027-04-01",
    )
    table = format_model_table([entry])
    assert "Name" in table and "Quant" in table and "Last used" in table
    assert "Q4_K_M" in table and "4.00 GB" in table and "missing" in table
    assert "No models registered" in format_model_table([])


def test_suggestions_are_bundled_static_toml() -> None:
    """The curated list ships with the package and brackets by VRAM."""
    small = suggest_models(4096)
    assert small and all(int(item["max_vram_mb"]) >= 4096 for item in small)
    assert any(item["quant"] == "Q4_K_M" for item in small)
    assert suggest_models(0)


# -- Hugging Face resolution --------------------------------------------------


def test_resolve_repo_file_picks_quant_and_published_sha() -> None:
    """The repo listing selects the matching GGUF and its LFS SHA-256."""
    sha = "c" * 64

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/models/org/model"
        token = request.headers.get("authorization")
        assert token in (None, "Bearer token123")
        return httpx.Response(
            200,
            json={
                "siblings": [
                    {"rfilename": "model-Q8_0.gguf"},
                    {
                        "rfilename": "model-Q4_K_M.gguf",
                        "lfs": {"sha256": sha, "size": 4096},
                    },
                ]
            },
        )

    client = httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=False, timeout=5
    )
    selected = resolve_repo_file(
        "org/model", "q4_k_m", client=client, resolver=_resolver, token="token123"
    )
    assert selected.filename == "model-Q4_K_M.gguf"
    assert selected.sha256 == sha
    assert selected.size_bytes == 4096
    assert selected.quant == "q4_k_m"
    assert selected.url.endswith("/resolve/main/model-Q4_K_M.gguf")

    with pytest.raises(DownloadError) as err:
        resolve_repo_file("org/model", "Q2_K", client=client, resolver=_resolver)
    assert "Available" in str(err.value) and "Q4_K_M" in str(err.value)


def test_resolve_repo_file_requires_quant_when_ambiguous() -> None:
    """Several GGUF files without a quant name the available quants."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "siblings": [
                    {"rfilename": "m-Q4_K_M.gguf"},
                    {"rfilename": "m-Q8_0.gguf"},
                ]
            },
        )

    client = httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=False, timeout=5
    )
    with pytest.raises(DownloadError) as err:
        resolve_repo_file("org/model", "", client=client, resolver=_resolver)
    assert "repo:quant" in str(err.value)


def test_prepare_repo_plan_uses_generated_destination(tmp_path: Path) -> None:
    """A repo plan always writes to a Butter-generated path inside models_dir."""
    payload = gguf_bytes(2048)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/models/"):
            return httpx.Response(
                200,
                json={
                    "siblings": [
                        {
                            "rfilename": "model-Q4_K_M.gguf",
                            "lfs": {
                                "sha256": hashlib.sha256(payload).hexdigest(),
                                "size": len(payload),
                            },
                        }
                    ]
                },
            )
        headers = {"content-length": str(len(payload))}
        if request.method == "HEAD":
            return httpx.Response(200, headers=headers)
        return httpx.Response(200, content=payload, headers=headers)

    client = httpx.Client(
        transport=httpx.MockTransport(handler), follow_redirects=False, timeout=5
    )
    plan = prepare_repo_plan(
        "org/model", "Q4_K_M", registry=_registry(tmp_path), client=client, resolver=_resolver
    )
    assert plan.dest == tmp_path / "models" / "model-Q4_K_M.gguf"
    assert plan.sha256 == hashlib.sha256(payload).hexdigest()


# -- download planning and safety --------------------------------------------


def test_plan_download_follows_https_redirect_and_reads_size(tmp_path: Path) -> None:
    """A 302 chain is followed and the final size is used."""
    payload = gguf_bytes(3000)
    server = ModelServer(payload, redirect_to="https://cdn.test/file.gguf")
    plan = plan_download(
        "https://models.test/start.gguf",
        dest=tmp_path / "models" / "x.gguf",
        client=server.client(),
        resolver=_resolver,
    )
    assert plan.size_bytes == 3000
    assert plan.final_url.endswith("/file.gguf")


def test_plan_download_refuses_private_redirect_target(tmp_path: Path) -> None:
    """A redirect to a private address is refused before any request to it."""
    server = ModelServer(gguf_bytes(100), redirect_to="https://127.0.0.1/file.gguf")
    with pytest.raises(DownloadError) as err:
        plan_download(
            "https://models.test/start.gguf",
            dest=tmp_path / "x.gguf",
            client=server.client(),
            resolver=_resolver,
        )
    assert "private or local" in str(err.value)


@pytest.mark.parametrize(
    "url",
    ["http://models.test/file.gguf", "file:///tmp/x.gguf", "https://user:pw@models.test/x.gguf"],
)
def test_plan_download_refuses_unsafe_urls(tmp_path: Path, url: str) -> None:
    """Only https without embedded credentials is accepted."""
    server = ModelServer(gguf_bytes(100))
    with pytest.raises(DownloadError):
        plan_download(
            url, dest=tmp_path / "x.gguf", client=server.client(), resolver=_resolver
        )


def test_check_disk_space_refuses_below_factor() -> None:
    """Free space must cover the file plus 20%."""
    plan = DownloadPlan(
        url="https://x/y.gguf",
        final_url="https://x/y.gguf",
        filename="y.gguf",
        dest=Path("y.gguf"),
        size_bytes=1000,
    )
    with pytest.raises(DiskSpaceError):
        check_disk_space(plan, free_bytes=1199)
    check_disk_space(plan, free_bytes=1200)


# -- download -----------------------------------------------------------------


def test_download_writes_file_verifies_and_ignores_content_disposition(
    tmp_path: Path,
) -> None:
    """The destination comes from Butter, not from Content-Disposition or the server."""
    payload = gguf_bytes(5000)
    plan, server = _plan(
        tmp_path,
        payload,
        content_disposition='attachment; filename="../../evil.gguf"',
        etag=hashlib.sha256(payload).hexdigest(),
    )
    seen: list[tuple[int, int]] = []
    dest = download_file(
        plan,
        client=server.client(),
        resolver=_resolver,
        progress=lambda done, total: seen.append((done, total)),
    )
    assert dest == tmp_path / "models" / "demo.gguf"
    assert dest.read_bytes() == payload
    assert not list(dest.parent.glob("*../*"))
    assert seen and seen[-1] == (len(payload), len(payload))


def test_download_resumes_with_range_and_part_file(tmp_path: Path) -> None:
    """A `.part` file resumes with a Range request and keeps the prefix."""
    payload = gguf_bytes(6000)
    plan, server = _plan(tmp_path, payload)
    plan.dest.parent.mkdir(parents=True)
    part = plan.dest.with_name(plan.dest.name + ".part")
    part.write_bytes(payload[:1000])
    download_file(plan, client=server.client(), resolver=_resolver)
    get_requests = [r for r in server.requests if r.method == "GET"]
    assert get_requests[0].headers.get("range") == "bytes=1000-"
    assert plan.dest.read_bytes() == payload


def test_download_restarts_when_server_ignores_range(tmp_path: Path) -> None:
    """A 200 reply to a Range request rewrites the file from byte zero."""
    payload = gguf_bytes(6000)
    plan, server = _plan(tmp_path, payload, ignore_range=True)
    plan.dest.parent.mkdir(parents=True)
    part = plan.dest.with_name(plan.dest.name + ".part")
    part.write_bytes(payload[:1000])
    download_file(plan, client=server.client(), resolver=_resolver)
    assert plan.dest.read_bytes() == payload


def test_download_checksum_mismatch_removes_file(tmp_path: Path) -> None:
    """A wrong SHA-256 leaves no model file and no `.part` file behind."""
    plan, server = _plan(tmp_path, gguf_bytes(2000))
    plan.sha256 = "d" * 64
    with pytest.raises(ChecksumError):
        download_file(plan, client=server.client(), resolver=_resolver)
    assert not plan.dest.exists()
    assert not plan.dest.with_name(plan.dest.name + ".part").exists()


def test_download_truncated_file_is_removed(tmp_path: Path) -> None:
    """A size mismatch is an error and no file is registered."""
    payload = gguf_bytes(2000)
    plan, server = _plan(tmp_path, payload, declared_size=4000)
    with pytest.raises(DownloadError) as err:
        download_file(plan, client=server.client(), resolver=_resolver)
    assert "incomplete" in str(err.value).lower()
    assert not plan.dest.exists()


def test_download_non_gguf_file_is_removed(tmp_path: Path) -> None:
    """A complete but non-GGUF download is rejected and removed."""
    payload = b"this is not a model" * 200
    plan, server = _plan(tmp_path, payload)
    with pytest.raises(GGUFSanityError):
        download_file(plan, client=server.client(), resolver=_resolver)
    assert not plan.dest.exists()
    assert not plan.dest.with_name(plan.dest.name + ".part").exists()


def test_download_can_be_cancelled(tmp_path: Path) -> None:
    """The cancel callback stops the download and removes the partial file."""
    plan, server = _plan(tmp_path, gguf_bytes(20000))
    with pytest.raises(DownloadError) as err:
        download_file(
            plan,
            client=server.client(),
            resolver=_resolver,
            cancel=lambda: True,
        )
    assert "cancelled" in str(err.value).lower()
    assert not plan.dest.with_name(plan.dest.name + ".part").exists()


def test_register_downloaded_writes_registry_entry(tmp_path: Path) -> None:
    """Registering stores size, checksum, and a last-used date."""
    payload = gguf_bytes(4096)
    plan, server = _plan(tmp_path, payload)
    dest = download_file(plan, client=server.client(), resolver=_resolver)
    registry = _registry(tmp_path)
    entry = register_downloaded(plan, registry)
    assert entry.path == dest.resolve().as_posix()
    assert entry.size_bytes == 4096
    assert entry.sha256 == sha256_file(dest)
    assert entry.last_used
    assert entry.tool_call_ok == ""
    assert registry.get("demo") is not None


# -- CLI ----------------------------------------------------------------------


def test_model_cli_pull_list_info_rm(tmp_path: Path) -> None:
    """`butter model` pulls, lists, shows info, and removes a model with its file."""
    payload = gguf_bytes(4096)
    server = ModelServer(payload)
    out_path = tmp_path / "out.txt"
    with out_path.open("w", encoding="utf-8") as out:

        def run(args: list[str]) -> int:
            return handle_model_cli(
                args,
                _config(tmp_path),
                tmp_path,
                output=out,
                input_fn=lambda _prompt: "y",
                client=server.client(),
                resolver=_resolver,
            )

        assert run(["pull", "https://models.test/demo.gguf"]) == 0
        assert run(["list"]) == 0
        assert run(["info", "demo"]) == 0
        assert run(["rm", "demo"]) == 0
        assert run(["list"]) == 0
    text = out_path.read_text(encoding="utf-8")
    assert "model download (NETWORK action)" in text
    assert "destination:" in text
    assert "Registered 'demo'" in text
    assert "ngl" in text
    assert "Removed 'demo': deleted the GGUF file" in text
    assert "No models registered" in text
    assert not (tmp_path / "models" / "demo.gguf").exists()


def test_model_cli_pull_cancel_writes_nothing(tmp_path: Path) -> None:
    """A refused prompt downloads nothing and registers nothing."""
    server = ModelServer(gguf_bytes(2048))
    out_path = tmp_path / "out.txt"
    with out_path.open("w", encoding="utf-8") as out:
        code = handle_model_cli(
            ["pull", "https://models.test/file.gguf"],
            _config(tmp_path),
            tmp_path,
            output=out,
            input_fn=lambda _prompt: "n",
            client=server.client(),
            resolver=_resolver,
        )
    assert code == 1
    assert "cancelled" in out_path.read_text(encoding="utf-8")
    assert not (tmp_path / "models" / "demo.gguf").exists()


def test_model_cli_pull_refused_when_offline(tmp_path: Path) -> None:
    """--offline refuses the pull before any network request."""
    server = ModelServer(gguf_bytes(2048))
    out_path = tmp_path / "out.txt"
    with out_path.open("w", encoding="utf-8") as out:
        code = handle_model_cli(
            ["pull", "https://models.test/file.gguf"],
            _config(tmp_path, offline=True),
            tmp_path,
            output=out,
            input_fn=lambda _prompt: "y",
            client=server.client(),
            resolver=_resolver,
        )
    assert code == 2
    assert "--offline" in out_path.read_text(encoding="utf-8")
    assert server.requests == []


def test_model_cli_pull_refused_when_no_web(tmp_path: Path) -> None:
    """--no-web also refuses a model download before any request."""
    server = ModelServer(gguf_bytes(2048))
    config = _config(tmp_path)
    config.no_web = True
    out_path = tmp_path / "out.txt"
    with out_path.open("w", encoding="utf-8") as out:
        code = handle_model_cli(
            ["pull", "https://models.test/file.gguf"],
            config,
            tmp_path,
            output=out,
            input_fn=lambda _prompt: "y",
            client=server.client(),
            resolver=_resolver,
        )
    assert code == 1
    assert "--no-web" in out_path.read_text(encoding="utf-8")
    assert server.requests == []


def test_model_cli_scan_and_suggest(tmp_path: Path) -> None:
    """`scan` registers local GGUFs and `suggest` prints the bundled list."""
    models = tmp_path / "models"
    models.mkdir()
    (models / "local.gguf").write_bytes(gguf_bytes(256))
    out_path = tmp_path / "out.txt"
    with out_path.open("w", encoding="utf-8") as out:
        assert handle_model_cli(["scan"], _config(tmp_path), tmp_path, output=out) == 0
        assert handle_model_cli(["suggest"], _config(tmp_path), tmp_path, output=out) == 0
    text = out_path.read_text(encoding="utf-8")
    assert "Added 'local'" in text
    assert "qwen2.5-coder" in text
    assert (tmp_path / "models.toml").is_file()


def test_model_cli_usage_and_unknown_command(tmp_path: Path) -> None:
    """No command and an unknown command both print usage and return 2."""
    out_path = tmp_path / "out.txt"
    with out_path.open("w", encoding="utf-8") as out:
        assert handle_model_cli([], _config(tmp_path), tmp_path, output=out) == 2
        assert handle_model_cli(["nope"], _config(tmp_path), tmp_path, output=out) == 2
    assert "Usage: butter model" in out_path.read_text(encoding="utf-8")


def test_main_model_pull_offline_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`butter model pull` under --offline exits 2 with a clear line."""
    ws = tmp_path / "ws"
    ws.mkdir()
    code = main(
        [
            "--workspace",
            str(ws),
            "--offline",
            "--models-dir",
            str(tmp_path / "models"),
            "model",
            "pull",
            "org/model:Q4_K_M",
        ]
    )
    out = capsys.readouterr().out
    assert code == 2
    assert "--offline" in out


def test_main_model_list_uses_models_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`butter model list` works without a provider and shows the folder."""
    ws = tmp_path / "ws"
    ws.mkdir()
    models = tmp_path / "models"
    models.mkdir()
    code = main(
        ["--workspace", str(ws), "--models-dir", str(models), "model", "list"]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "No models registered" in out or "Name" in out
    assert models.as_posix() in out
