from __future__ import annotations

import time

import pytest

from soundboard import triggers
from soundboard.auth import LOGIN, SESSION, Signer
from soundboard.config import Config, ConfigError
from soundboard.store import DuplicateTrigger, SoundStore
from soundboard.triggers import TriggerIndex


def add(store: SoundStore, sound_id: str, trigger: str, mode: str = "exact"):
    store.path(sound_id).write_bytes(b"ogg")
    return store.add(
        sound_id=sound_id,
        name=trigger.title(),
        trigger=trigger,
        trigger_key=triggers.validate(trigger, mode),
        match_mode=mode,
        duration_ms=1000,
        size_bytes=3,
        uploader_id="1",
        uploader_name="Test",
    )


# --- mots déclencheurs ---


def test_normalize_ignores_case_accents_and_spacing():
    assert triggers.normalize("  PÉPITE   d'Or ") == "pepite d'or"


@pytest.mark.parametrize("bad", ["", "a", "!!", "x" * 41])
def test_validate_rejects(bad):
    with pytest.raises(triggers.TriggerError):
        triggers.validate(bad, "exact")


def test_index_exact_only_matches_whole_message():
    index = TriggerIndex([("bruh", "exact", "A")])
    assert index.match("bruh") == "A"
    assert index.match("gros bruh") is None


def test_index_contains_matches_whole_words_only():
    index = TriggerIndex([("gg", "contains", "A"), ("pas la", "contains", "B")])
    assert index.match("allez gg les gars") == "A"
    assert index.match("ggwp") is None
    assert index.match("mais t'es pas la ?") == "B"


def test_index_prefers_exact_then_earliest():
    index = TriggerIndex([("gg", "contains", "A"), ("nul", "contains", "B"), ("gg nul", "exact", "C")])
    assert index.match("gg nul") == "C"
    assert index.match("trop nul mais gg") == "B"


# --- jetons ---


def test_token_roundtrip_and_kind_separation():
    signer = Signer(b"k" * 32)
    token = signer.issue(LOGIN, 60, uid="42", name="Laël")
    assert signer.verify(token, LOGIN)["uid"] == "42"
    assert signer.verify(token, SESSION) is None


def test_token_rejects_tampering_expiry_and_other_key():
    signer = Signer(b"k" * 32)
    token = signer.issue(LOGIN, 60, uid="42", name="x")
    body, signature = token.split(".")
    assert signer.verify(f"{body}x.{signature}", LOGIN) is None
    assert Signer(b"z" * 32).verify(token, LOGIN) is None
    assert signer.verify(signer.issue(LOGIN, -1, uid="42", name="x"), LOGIN) is None
    for junk in ("", ".", "abc", "a.b.c"):
        assert signer.verify(junk, LOGIN) is None


def test_login_url_fits_discord_button_limit():
    signer = Signer(b"k" * 32)
    url = signer.login_url("https://audiobot.zeppelinlg.com", uid="9" * 20, name="🎧" * 40)
    assert len(url) <= 512
    assert time.time() < signer.verify(url.split("token=")[1], LOGIN)["exp"]


# --- configuration ---


def test_config_requires_token(tmp_path):
    with pytest.raises(ConfigError):
        Config.from_env({"SOUNDBOARD_DATA_DIR": str(tmp_path)})
    assert Config.from_env({"SOUNDBOARD_DATA_DIR": str(tmp_path)}, require_token=False)


def test_config_secret_key_is_stable(tmp_path):
    env = {"SOUNDBOARD_DATA_DIR": str(tmp_path)}
    first = Config.from_env(env, require_token=False).secret_key
    assert Config.from_env(env, require_token=False).secret_key == first


def test_config_guild_allowlist(tmp_path):
    env = {"SOUNDBOARD_DATA_DIR": str(tmp_path), "SOUNDBOARD_GUILD_IDS": "12, 34"}
    config = Config.from_env(env, require_token=False)
    assert config.guild_allowed(12) and not config.guild_allowed(99)
    with pytest.raises(ConfigError):
        Config.from_env({**env, "SOUNDBOARD_GUILD_IDS": "abc"}, require_token=False)


# --- bibliothèque ---


def test_store_persists_and_matches(config, store):
    add(store, "a" * 12, "Pépite")
    assert store.match("pepite").name == "Pépite"
    store.record_play("a" * 12)
    assert store.match("pepite").play_count == 1
    store.close()

    reopened = SoundStore(config.db_path, config.sounds_dir)
    assert reopened.get("a" * 12).play_count == 1
    reopened.close()


def test_store_refuses_duplicate_trigger(store):
    add(store, "a" * 12, "bruh")
    with pytest.raises(DuplicateTrigger):
        add(store, "b" * 12, "BRUH")
    assert store.trigger_taken("bruh") and not store.trigger_taken("bruh", except_id="a" * 12)


def test_store_update_and_delete(store):
    add(store, "a" * 12, "bruh")
    store.update("a" * 12, name="Nouveau", trigger="wow", trigger_key="wow", match_mode="contains")
    assert store.match("bruh") is None
    assert store.match("oh wow !").name == "Nouveau"
    assert store.delete("a" * 12) and not store.path("a" * 12).exists()
    assert store.match("wow") is None and not store.delete("a" * 12)


def test_store_removes_orphan_files(config, store):
    store.close()
    orphan = config.sounds_dir / "orphelin.ogg"
    orphan.write_bytes(b"x")
    SoundStore(config.db_path, config.sounds_dir).close()
    assert not orphan.exists()
