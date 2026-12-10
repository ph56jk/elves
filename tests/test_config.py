import os
import stat

from elves.config import Settings, load_settings, require_archil_key, require_disk_id, update_env_disk_id
import pytest

from elves.config import ConfigError


def test_effort_settings_default_to_medium_and_are_read_from_env(tmp_path, monkeypatch):
    for var in ("ELVES_SANTA_EFFORT", "ELVES_ELF_EFFORT"):
        monkeypatch.delenv(var, raising=False)
    assert (Settings().elves_santa_effort, Settings().elves_elf_effort) == ("medium", "medium")
    env = tmp_path / ".env"
    env.write_text("ELVES_SANTA_EFFORT=High\nELVES_ELF_EFFORT=low\n", encoding="utf-8")
    s = load_settings(env)
    assert (s.elves_santa_effort, s.elves_elf_effort) == ("high", "low")
    monkeypatch.setenv("ELVES_ELF_EFFORT", "max")  # the process environment wins, as for every setting
    assert load_settings(env).elves_elf_effort == "max"
    assert "elves_elf_effort='max'" in repr(load_settings(env))


def test_effort_settings_reject_unknown_levels(tmp_path, monkeypatch):
    monkeypatch.delenv("ELVES_SANTA_EFFORT", raising=False)
    env = tmp_path / ".env"
    env.write_text("ELVES_SANTA_EFFORT=turbo\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="ELVES_SANTA_EFFORT must be one of low, medium, high, xhigh, max"):
        load_settings(env)


def test_settings_repr_redacts_key():
    s = Settings(archil_api_key="key-supersecret")
    assert "supersecret" not in repr(s)
    assert "supersecret" not in str(s)
    assert "<set>" in repr(s)


def test_load_settings_reads_env_file(tmp_path, monkeypatch):
    for var in (
        "ARCHIL_API_KEY",
        "ARCHIL_REGION",
        "ELVES_DISK_ID",
        "ELVES_MODEL",
        "ELVES_SANTA_MODEL",
        "ELVES_SANTA_EFFORT",
        "ELVES_ELF_EFFORT",
    ):
        monkeypatch.delenv(var, raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "ARCHIL_API_KEY=key-abc\n"
        "ARCHIL_REGION=aws-eu-west-1\n"
        "ELVES_DISK_ID=\n"
        "ELVES_MODEL=haiku\n"
        "ELVES_SANTA_EFFORT=max\n"
        "ELVES_ELF_EFFORT=low\n"
    )
    s = load_settings(env)
    assert s.archil_api_key == "key-abc"
    assert s.archil_region == "aws-eu-west-1"
    assert s.elves_disk_id is None
    assert s.elves_model == "haiku"
    assert s.elves_santa_model == "opus"
    assert s.elves_santa_effort == "max"
    assert s.elves_elf_effort == "low"


def test_effort_settings_default_to_medium_and_appear_in_repr(tmp_path, monkeypatch):
    monkeypatch.delenv("ELVES_SANTA_EFFORT", raising=False)
    monkeypatch.delenv("ELVES_ELF_EFFORT", raising=False)

    settings = load_settings(tmp_path / "missing.env")

    assert settings.elves_santa_effort == "medium"
    assert settings.elves_elf_effort == "medium"
    assert "elves_santa_effort='medium'" in repr(settings)
    assert "elves_elf_effort='medium'" in repr(settings)


def test_load_settings_strips_and_lowercases_process_effort_values(tmp_path, monkeypatch):
    monkeypatch.setenv("ELVES_SANTA_EFFORT", " HIGH ")
    monkeypatch.setenv("ELVES_ELF_EFFORT", "XHigh")

    settings = load_settings(tmp_path / "missing.env")

    assert settings.elves_santa_effort == "high"
    assert settings.elves_elf_effort == "xhigh"


@pytest.mark.parametrize("var", ("ELVES_SANTA_EFFORT", "ELVES_ELF_EFFORT"))
def test_load_settings_rejects_invalid_non_empty_effort(tmp_path, monkeypatch, var):
    monkeypatch.setenv(var, "extreme")

    with pytest.raises(ConfigError, match=var):
        load_settings(tmp_path / "missing.env")


@pytest.mark.parametrize("var", ("ELVES_SANTA_EFFORT", "ELVES_ELF_EFFORT"))
def test_load_settings_treats_blank_effort_as_unset(tmp_path, monkeypatch, var):
    monkeypatch.setenv(var, "   ")

    settings = load_settings(tmp_path / "missing.env")

    assert settings.elves_santa_effort == "medium"
    assert settings.elves_elf_effort == "medium"



def test_capacity_settings_default_and_appear_in_repr(tmp_path, monkeypatch):
    monkeypatch.delenv("ELVES_MAX_BRAINS", raising=False)
    monkeypatch.delenv("ELVES_STALL_TIMEOUT", raising=False)

    settings = load_settings(tmp_path / "missing.env")

    assert settings.elves_max_brains == 8
    assert settings.elves_stall_timeout_seconds == 300
    assert "elves_max_brains=8" in repr(settings)
    assert "elves_stall_timeout_seconds=300" in repr(settings)


def test_load_settings_reads_capacity_overrides(tmp_path, monkeypatch):
    monkeypatch.delenv("ELVES_MAX_BRAINS", raising=False)
    monkeypatch.delenv("ELVES_STALL_TIMEOUT", raising=False)
    env = tmp_path / ".env"
    env.write_text("ELVES_MAX_BRAINS=3\nELVES_STALL_TIMEOUT=45\n", encoding="utf-8")

    settings = load_settings(env)

    assert settings.elves_max_brains == 3
    assert settings.elves_stall_timeout_seconds == 45


@pytest.mark.parametrize(
    ("var", "value"),
    (
        ("ELVES_MAX_BRAINS", "0"),
        ("ELVES_MAX_BRAINS", "many"),
        ("ELVES_STALL_TIMEOUT", "29"),
        ("ELVES_STALL_TIMEOUT", "soon"),
    ),
)
def test_load_settings_rejects_invalid_capacity_values(tmp_path, monkeypatch, var, value):
    monkeypatch.delenv("ELVES_MAX_BRAINS", raising=False)
    monkeypatch.delenv("ELVES_STALL_TIMEOUT", raising=False)
    monkeypatch.setenv(var, value)

    with pytest.raises(ConfigError, match=var):
        load_settings(tmp_path / "missing.env")


def test_load_settings_accepts_capacity_lower_bounds(tmp_path, monkeypatch):
    monkeypatch.setenv("ELVES_MAX_BRAINS", " 1 ")
    monkeypatch.setenv("ELVES_STALL_TIMEOUT", " 30 ")

    settings = load_settings(tmp_path / "missing.env")

    assert settings.elves_max_brains == 1
    assert settings.elves_stall_timeout_seconds == 30


def test_require_helpers():
    with pytest.raises(ConfigError):
        require_archil_key(Settings())
    with pytest.raises(ConfigError):
        require_disk_id(Settings())
    assert require_disk_id(Settings(elves_disk_id="dsk-1")) == "dsk-1"


def _env(tmp_path, content: bytes, mode=0o600):
    p = tmp_path / ".env"
    p.write_bytes(content)
    os.chmod(p, mode)
    return p


def test_update_replaces_blank_line_only(tmp_path):
    p = _env(tmp_path, b"A=1\nELVES_DISK_ID=\nB=two words\n")
    update_env_disk_id(p, "dsk-9")
    assert p.read_bytes() == b"A=1\nELVES_DISK_ID=dsk-9\nB=two words\n"


def test_update_replaces_existing_value(tmp_path):
    p = _env(tmp_path, b"ELVES_DISK_ID=dsk-old\nX=y\n")
    update_env_disk_id(p, "dsk-new")
    assert p.read_bytes() == b"ELVES_DISK_ID=dsk-new\nX=y\n"


def test_update_appends_when_missing_and_handles_no_trailing_newline(tmp_path):
    p = _env(tmp_path, b"A=1")
    update_env_disk_id(p, "dsk-1")
    assert p.read_bytes() == b"A=1\nELVES_DISK_ID=dsk-1\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode bits are not enforced on Windows")
def test_update_preserves_permissions_and_crlf(tmp_path):
    p = _env(tmp_path, b"A=1\r\nELVES_DISK_ID=\r\n", mode=0o600)
    update_env_disk_id(p, "dsk-2")
    assert p.read_bytes() == b"A=1\r\nELVES_DISK_ID=dsk-2\r\n"
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert not (tmp_path / ".env.tmp").exists()


def test_update_does_not_touch_similar_keys(tmp_path):
    p = _env(tmp_path, b"MY_ELVES_DISK_ID=keep\nELVES_DISK_ID=\n")
    update_env_disk_id(p, "dsk-3")
    assert p.read_bytes() == b"MY_ELVES_DISK_ID=keep\nELVES_DISK_ID=dsk-3\n"


def test_empty_shell_variable_does_not_hide_the_env_file_value(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("ARCHIL_API_KEY=key-from-file\nARCHIL_REGION=aws-eu-west-1\n")
    monkeypatch.setenv("ARCHIL_API_KEY", "")
    monkeypatch.setenv("ARCHIL_REGION", "  ")
    s = load_settings(env)
    assert s.archil_api_key == "key-from-file"
    assert s.archil_region == "aws-eu-west-1"
