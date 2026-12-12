import pytest

from jarvis_core.cli import parse_args
from jarvis_core.config import DEFAULT_ALLOWED_ORIGINS, Config, ConfigError, load_config, repo_root


def write(tmp_path, text, name="jarvis.toml"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_defaults_without_file(tmp_path):
    cfg = Config()
    assert cfg.port == 8765 and cfg.llm == "openai"
    assert "JARVIS" in cfg.resolved_system_prompt()


def test_toml_then_local_then_env(tmp_path):
    p = write(tmp_path, '[core]\nport = 9000\n[llm]\nmax_tokens = 100\nurl = "http://a/v1"\n'
                        '[llama_server]\nmodel = "ignored-by-core.gguf"\n')
    write(tmp_path, "[llm]\nmax_tokens = 222\n", "jarvis.local.toml")
    cfg = load_config(p, env={"JARVIS_LLM_URL": "http://env/v1"})
    assert cfg.port == 9000
    assert cfg.llm_max_tokens == 222  # local overrides base
    assert cfg.llm_url == "http://env/v1"  # env overrides file
    assert len(cfg.sources) == 2


def test_unknown_key_is_an_error(tmp_path):
    with pytest.raises(ConfigError, match="unknown setting"):
        load_config(write(tmp_path, "[llm]\nmax_tokenz = 1\n"), env={})


def test_bad_type_is_an_error(tmp_path):
    with pytest.raises(ConfigError, match="port"):
        load_config(write(tmp_path, '[core]\nport = "x"\n'), env={})
    with pytest.raises(ConfigError, match="inject_time"):
        load_config(write(tmp_path, '[assistant]\ninject_time = "maybe"\n'), env={})


def test_extra_origins_extend_defaults(tmp_path):
    cfg = load_config(write(tmp_path, '[core]\nextra_allowed_origins = ["https://x.test"]\n'), env={})
    assert cfg.allowed_origins == DEFAULT_ALLOWED_ORIGINS + ("https://x.test",)


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml", env={})


def test_cli_flags_override_file_only_when_given(tmp_path):
    p = write(tmp_path, "[llm]\nmax_tokens = 123\ntemperature = 0.1\n")
    cfg = parse_args(["--config", str(p), "--temperature", "0.9"])
    assert cfg.llm_max_tokens == 123 and cfg.llm_temperature == 0.9
    assert parse_args(["--config", str(p), "--demo"]).llm == "mock"


def test_repo_config_file_is_valid():
    path = repo_root() / "config" / "jarvis.toml"
    cfg = load_config(path, env={})
    assert cfg.port == 8765


def test_missing_voice_extra_gives_install_hint(monkeypatch):
    import builtins

    from jarvis_core.backends import build_engines

    from .conftest import fast_config

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name in ("sherpa_onnx", "sounddevice"):
            raise ImportError(f"No module named {name!r}")
        return real_import(name, *args, **kwargs)

    import sys

    for mod in ("jarvis_core.backends.sherpa", "jarvis_core.backends.sounddev", "sherpa_onnx", "sounddevice"):
        monkeypatch.delitem(sys.modules, mod, raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ValueError, match=r"voice' extra"):
        build_engines(fast_config(tts="kokoro"))


def test_engine_start_failure_exits_cleanly(tmp_path, caplog):
    from jarvis_core.cli import main

    p = write(tmp_path, f'[tts]\nengine = "kokoro"\nmodel_dir = "{(tmp_path / "missing").as_posix()}"\n'
                        '[llm]\nbackend = "mock"\n[core]\nport = 0\n')
    assert main(["--config", str(p)]) == 1
    assert "Kokoro model dir not found" in caplog.text


def test_profiles_overlay_and_selection(tmp_path, monkeypatch):
    from jarvis_core.config import read_toml_layers

    p = write(tmp_path, '[llm]\nmax_tokens = 400\n[llama_server]\nmodel = "big.gguf"\n'
                        '[profiles.small]\nllama_server.model = "small.gguf"\nllm.max_tokens = 200\n')
    data, _, name = read_toml_layers(p, env={})
    assert name == "" and data["llama_server"]["model"] == "big.gguf" and "profiles" not in data
    data, _, name = read_toml_layers(p, "small", env={})
    assert name == "small" and data["llama_server"]["model"] == "small.gguf"
    assert load_config(p, env={"JARVIS_PROFILE": "small"}).llm_max_tokens == 200
    with pytest.raises(ConfigError, match="unknown profile 'nope'.*small"):
        load_config(p, env={}, profile="nope")


def test_repo_low_memory_profile_selects_0_8b():
    from jarvis_core.config import read_toml_layers

    data, _, _ = read_toml_layers(repo_root() / "config" / "jarvis.toml", "low-memory", env={})
    assert data["llama_server"]["model"].endswith("Qwen3.5-0.8B-Q4_K_M.gguf")


def test_console_help_is_cp1252_safe():
    """--help must not crash on a default Windows console code page."""
    from jarvis_core import cli, launcher

    for mod in (cli, launcher):
        (mod.__doc__ or "").encode("cp1252")
