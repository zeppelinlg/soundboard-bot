from __future__ import annotations

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from soundboard.auth import LOGIN, SESSION
from soundboard.link import PlayOutcome, VoicePresence
from soundboard.web import SESSION_COOKIE, create_app

from .conftest import make_tone

CSRF = {"X-Requested-With": "soundboard"}


class FakeBot:
    def __init__(self) -> None:
        self.presence: VoicePresence | None = None
        self.played: list[tuple[str, str]] = []
        self.outcome = PlayOutcome.OK
        self.changes = 0

    def status(self):
        return {"ready": True, "name": "Bot", "guilds": ["Serveur"]}

    def voice_of(self, user_id):
        return self.presence

    def play_for(self, sound, user_id):
        self.played.append((sound.id, user_id))
        return self.outcome

    def stop_for(self, user_id):
        return True

    def sounds_changed(self):
        self.changes += 1


@pytest.fixture
def bot() -> FakeBot:
    return FakeBot()


@pytest.fixture
async def anonymous(config, store, signer, bot):
    client = TestClient(TestServer(create_app(config, store, signer, bot)))
    await client.start_server()
    yield client
    await client.close()


@pytest.fixture
async def client(anonymous, signer):
    token = signer.issue(LOGIN, 60, uid="42", name="Laël")
    response = await anonymous.get("/auth", params={"token": token}, allow_redirects=False)
    assert response.status == 302
    return anonymous


async def upload(client, path, **fields):
    form = aiohttp.FormData()
    for key, value in {"name": "Note", "trigger": "bruh", "match_mode": "exact", **fields}.items():
        form.add_field(key, value)
    form.add_field("file", path.read_bytes(), filename=path.name)
    return await client.post("/api/sounds", data=form, headers=CSRF)


# --- accès ---


async def test_anonymous_gets_login_page_and_no_api(anonymous):
    page = await anonymous.get("/")
    assert page.status == 200 and "/soundboard" in await page.text()
    assert (await anonymous.get("/api/state")).status == 401
    assert (await anonymous.get(f"/api/sounds/{'a' * 12}/audio")).status == 401
    assert (await anonymous.get("/healthz")).status == 200


async def test_login_link_opens_a_session(anonymous, signer):
    token = signer.issue(LOGIN, 60, uid="42", name="Laël")
    response = await anonymous.get("/auth", params={"token": token}, allow_redirects=False)
    cookie = response.cookies[SESSION_COOKIE]
    assert cookie["httponly"] and cookie["samesite"] == "Lax"
    state = await (await anonymous.get("/api/state")).json()
    assert state["user"] == {"id": "42", "name": "Laël"}
    assert "Ajouter un son" in await (await anonymous.get("/")).text()


async def test_bad_or_wrong_kind_token_is_refused(anonymous, signer):
    for token in ("n'importe quoi", signer.issue(SESSION, 60, uid="42", name="x")):
        response = await anonymous.get("/auth", params={"token": token}, allow_redirects=False)
        assert response.status == 403 and SESSION_COOKIE not in response.cookies


async def test_writes_require_csrf_header(client):
    assert (await client.post("/api/stop")).status == 403
    assert (await client.post("/api/stop", headers=CSRF)).status == 200


async def test_security_headers(client):
    response = await client.get("/")
    assert "default-src 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["Referrer-Policy"] == "no-referrer"


async def test_logout(client):
    await client.post("/api/logout", headers=CSRF)
    assert (await client.get("/api/state")).status == 401


# --- sons ---


async def test_upload_then_play_preview_edit_delete(client, bot, store, tone):
    created = await upload(client, tone, name="  Ma   note ", trigger="Pépite")
    assert created.status == 201
    sound = await created.json()
    assert sound["name"] == "Ma note" and sound["uploader_name"] == "Laël"
    assert "trigger_key" not in sound
    assert store.match("pepite").id == sound["id"]

    audio_response = await client.get(f"/api/sounds/{sound['id']}/audio")
    assert audio_response.headers["Content-Type"] == "audio/ogg"
    assert (await audio_response.read())[:4] == b"OggS"

    assert (await client.post(f"/api/sounds/{sound['id']}/play", headers=CSRF)).status == 200
    assert bot.played == [(sound["id"], "42")]

    edited = await client.patch(
        f"/api/sounds/{sound['id']}",
        json={"name": "Autre", "trigger": "gg", "match_mode": "contains"},
        headers=CSRF,
    )
    assert (await edited.json())["match_mode"] == "contains"
    assert store.match("allez gg").name == "Autre"

    assert (await client.delete(f"/api/sounds/{sound['id']}", headers=CSRF)).status == 204
    assert (await client.get(f"/api/sounds/{sound['id']}/audio")).status == 404
    assert (await (await client.get("/api/state")).json())["sounds"] == []
    assert bot.changes == 3  # ajout, modification, suppression : les panneaux suivent


async def test_play_reports_why_it_cannot(client, bot, tone):
    sound = await (await upload(client, tone)).json()
    bot.outcome = PlayOutcome.NOT_IN_VOICE
    response = await client.post(f"/api/sounds/{sound['id']}/play", headers=CSRF)
    assert response.status == 409
    assert (await response.json())["code"] == "not_in_voice"


async def test_state_reports_voice_presence(client, bot):
    bot.presence = VoicePresence(guild="Serveur", channel="Général")
    state = await (await client.get("/api/state")).json()
    assert state["voice"] == {"guild": "Serveur", "channel": "Général"}


async def test_upload_refusals_leave_nothing_behind(client, config, tone, tmp_path):
    assert (await upload(client, tone)).status == 201

    duplicate = await upload(client, tone, trigger="BRUH")
    assert duplicate.status == 409 and (await duplicate.json())["code"] == "trigger"
    assert (await upload(client, tone, trigger="Stop")).status == 409
    assert (await upload(client, tone, trigger="x")).status == 400
    assert (await upload(client, tone, trigger="ok", name="")).status == 400

    garbage = tmp_path / "faux.mp3"
    garbage.write_bytes(b"pas un son" * 50)
    assert (await upload(client, garbage, trigger="faux")).status == 422

    long = make_tone(tmp_path / "long.mp3", 8)
    too_long = await upload(client, long, trigger="long")
    assert too_long.status == 422 and "trop long" in (await too_long.json())["error"]

    heavy = tmp_path / "lourd.wav"
    heavy.write_bytes(b"\0" * (config.max_upload_bytes + 1))
    assert (await upload(client, heavy, trigger="lourd")).status == 413

    assert len(list(config.sounds_dir.iterdir())) == 1
    assert list(config.tmp_dir.iterdir()) == []


async def test_unknown_sound(client):
    assert (await client.post(f"/api/sounds/{'f' * 12}/play", headers=CSRF)).status == 404
    assert (await client.delete("/api/sounds/../../etc", headers=CSRF)).status == 404


async def test_discreet_sound_is_hidden_from_designated_person(anonymous, signer, config, store, tone):
    object.__setattr__(config, "discreet_user_ids", frozenset({900}))

    async def login(uid):
        anonymous.session.cookie_jar.clear()
        token = signer.issue(LOGIN, 60, uid=uid, name="x")
        await anonymous.get("/auth", params={"token": token}, allow_redirects=False)

    await login("42")
    created = await (await upload(anonymous, tone, trigger="secret", discreet="1")).json()
    assert created["discreet"] is True
    state = await (await anonymous.get("/api/state")).json()
    assert state["can_mark_discreet"] and [s["id"] for s in state["sounds"]] == [created["id"]]

    await login("900")
    state = await (await anonymous.get("/api/state")).json()
    assert state["sounds"] == [] and state["can_mark_discreet"] is False
    for method, path in (("get", "/audio"), ("post", "/play"), ("delete", ""), ("patch", "")):
        call = getattr(anonymous, method)
        response = await call(f"/api/sounds/{created['id']}{path}", headers=CSRF, json={})
        assert response.status == 404, (method, path)
    # Elle ne peut pas non plus marquer un son comme discret.
    own = await (await upload(anonymous, tone, trigger="autre", discreet="1")).json()
    assert own["discreet"] is False

    await login("42")
    shown = await anonymous.patch(
        f"/api/sounds/{created['id']}", json={"discreet": False}, headers=CSRF
    )
    assert (await shown.json())["discreet"] is False


def test_database_from_before_discreet_sounds_is_migrated(config):
    import sqlite3

    from soundboard.store import SoundStore

    config.sounds_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(config.db_path)
    db.execute(
        "CREATE TABLE sounds (id TEXT PRIMARY KEY, name TEXT NOT NULL, trigger_word TEXT NOT NULL,"
        " trigger_key TEXT NOT NULL UNIQUE, match_mode TEXT NOT NULL, duration_ms INTEGER NOT NULL,"
        " size_bytes INTEGER NOT NULL, uploader_id TEXT NOT NULL, uploader_name TEXT NOT NULL,"
        " created_at TEXT NOT NULL, play_count INTEGER NOT NULL DEFAULT 0, last_played_at TEXT)"
    )
    db.execute(
        "INSERT INTO sounds VALUES ('aaaaaaaaaaaa','Vieux','vieux','vieux','exact',"
        "1000,3,'1','x','2026',0,NULL)"
    )
    db.commit()
    db.close()
    (config.sounds_dir / "aaaaaaaaaaaa.ogg").write_bytes(b"ogg")
    store = SoundStore(config.db_path, config.sounds_dir)
    assert store.get("aaaaaaaaaaaa").discreet is False
    assert store.set_discreet("aaaaaaaaaaaa", True).discreet is True
    store.close()
