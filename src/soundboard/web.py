"""Interface web : pages statiques et API JSON, servies dans la boucle d'événements du bot.

Accès : le bot remet un lien personnel (`/soundboard` sur Discord) qui pose un cookie de
session signé. Toute l'API exige cette session ; les requêtes qui modifient quelque chose
exigent en plus un en-tête que seul le JavaScript de la page peut poser (anti-CSRF).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from pathlib import Path
from typing import Any

from aiohttp import BodyPartReader, web

from . import audio, triggers
from .auth import LOGIN, SESSION, SESSION_TTL_S, Signer
from .config import Config
from .link import PLAY_ERRORS, BotLink, PlayOutcome
from .store import NAME_MAX_LENGTH, DuplicateTrigger, SoundStore, new_sound_id

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
SESSION_COOKIE = "soundboard_session"
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "soundboard"
SOUND_ID = r"{id:[0-9a-f]{12}}"

CONFIG = web.AppKey("config", Config)
STORE = web.AppKey("store", SoundStore)
SIGNER = web.AppKey("signer", Signer)
BOT = web.AppKey("bot", BotLink)
STOP_KEY = web.AppKey("stop_key", str)
PAGES = web.AppKey("pages", dict[str, str])
USER = web.RequestKey("user", dict)
# Une conversion charge un cœur : on n'en mène pas plus de deux de front.
TRANSCODE_SLOTS = web.AppKey("transcode_slots", asyncio.Semaphore)

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "media-src 'self' blob:; connect-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # Le lien de connexion porte un jeton dans son URL : il ne doit fuiter par aucun Referer.
    "Referrer-Policy": "no-referrer",
}

LINK_EXPIRED = (
    '<p class="notice" role="alert">Ce lien de connexion a expiré ou n\'est pas valide. '
    "Demandes-en un nouveau.</p>"
)


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


# --- middlewares --------------------------------------------------------------------------


def _harden(request: web.Request, headers: Any) -> None:
    for name, value in SECURITY_HEADERS.items():
        headers.setdefault(name, value)
    if request.path.startswith("/static/"):
        headers.setdefault("Cache-Control", "no-cache")


@web.middleware
async def security_headers(request: web.Request, handler: Any) -> web.StreamResponse:
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        _harden(request, exc.headers)
        raise
    _harden(request, response.headers)
    return response


@web.middleware
async def api_errors(request: web.Request, handler: Any) -> web.StreamResponse:
    try:
        return await handler(request)
    except ApiError as exc:
        return web.json_response({"error": exc.message, "code": exc.code}, status=exc.status)
    except web.HTTPException as exc:
        if request.path.startswith("/api/") and exc.status >= 400:
            return web.json_response({"error": exc.reason, "code": "http"}, status=exc.status)
        raise


@web.middleware
async def authentication(request: web.Request, handler: Any) -> web.StreamResponse:
    token = request.cookies.get(SESSION_COOKIE, "")
    session = request.app[SIGNER].verify(token, SESSION) if token else None
    request[USER] = {"id": session["uid"], "name": session["n"]} if session else None
    if request.path.startswith("/api/"):
        if session is None:
            raise ApiError(
                401,
                "Session expirée : redemande un lien avec /soundboard sur Discord.",
                "unauthenticated",
            )
        unsafe = request.method not in ("GET", "HEAD")
        if unsafe and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
            raise ApiError(403, "Requête refusée.", "csrf")
    return await handler(request)


# --- pages --------------------------------------------------------------------------------


def _html(text: str, status: int = 200) -> web.Response:
    return web.Response(
        text=text, status=status, content_type="text/html", headers={"Cache-Control": "no-store"}
    )


def _login_page(app: web.Application, *, expired: bool) -> web.Response:
    page = app[PAGES]["login"].replace("<!--MESSAGE-->", LINK_EXPIRED if expired else "")
    return _html(page, status=403 if expired else 200)


async def index(request: web.Request) -> web.Response:
    if request[USER] is None:
        return _login_page(request.app, expired=False)
    return _html(request.app[PAGES]["index"])


async def auth(request: web.Request) -> web.Response:
    app = request.app
    payload = app[SIGNER].verify(request.query.get("token", ""), LOGIN)
    if payload is None:
        return _login_page(app, expired=True)
    session = app[SIGNER].issue(SESSION, SESSION_TTL_S, uid=payload["uid"], name=payload["n"])
    response = web.Response(status=302, headers={"Location": "/"})
    response.set_cookie(
        SESSION_COOKIE,
        session,
        max_age=SESSION_TTL_S,
        httponly=True,
        samesite="Lax",
        secure=app[CONFIG].secure_cookies,
        path="/",
    )
    return response


async def healthz(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "discord": bool(request.app[BOT].status()["ready"])})


# --- API ----------------------------------------------------------------------------------


def _clean_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise ApiError(400, "Donne un nom au son.", "name")
    if len(name) > NAME_MAX_LENGTH:
        raise ApiError(400, f"Le nom doit faire au plus {NAME_MAX_LENGTH} caractères.", "name")
    return name


def _check_trigger(
    app: web.Application, raw: str, mode: str, *, except_id: str | None = None
) -> tuple[str, str]:
    """Rend le mot déclencheur tel qu'affiché et sa forme de comparaison."""
    trigger = " ".join(raw.split())
    try:
        key = triggers.validate(trigger, mode)
    except triggers.TriggerError as exc:
        raise ApiError(400, str(exc), "trigger") from exc
    if key == app[STOP_KEY]:
        raise ApiError(409, f"« {trigger} » est réservé : c'est le mot qui coupe le son.", "trigger")
    if app[STORE].trigger_taken(key, except_id=except_id):
        raise ApiError(409, f"Le mot « {trigger} » déclenche déjà un autre son.", "trigger")
    return trigger, key


async def _read_text(part: BodyPartReader, limit: int = 1024) -> str:
    data = bytearray()
    while chunk := await part.read_chunk(1024):
        data += chunk
        if len(data) > limit:
            raise ApiError(400, "Champ trop long.")
    return data.decode("utf-8", "replace")


async def _save_part(part: BodyPartReader, path: Path, limit: int) -> None:
    size = 0
    with path.open("wb") as out:
        while chunk := await part.read_chunk(64 * 1024):
            size += len(chunk)
            if size > limit:
                megabytes = limit // 1024**2
                raise ApiError(413, f"Fichier trop lourd : {megabytes} Mo au plus.", "file")
            out.write(chunk)
    if size == 0:
        raise ApiError(400, "Ce fichier est vide.", "file")


async def _json_body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise ApiError(400, "Requête invalide.") from None
    if not isinstance(body, dict):
        raise ApiError(400, "Requête invalide.")
    return body


def _existing_sound(request: web.Request) -> Any:
    sound = request.app[STORE].get(request.match_info["id"])
    # Un son discret n'existe pas pour les personnes à qui il doit rester caché.
    if sound is None or request.app[CONFIG].hidden_from(sound, request[USER]["id"]):
        raise ApiError(404, "Ce son n'existe plus.", "missing")
    return sound


def _may_mark_discreet(request: web.Request) -> bool:
    user_id = request[USER]["id"]
    return not (user_id.isdigit() and int(user_id) in request.app[CONFIG].discreet_user_ids)


def _wants_discreet(value: object) -> bool:
    return str(value).strip().lower() in ("1", "true", "on", "oui")


async def api_state(request: web.Request) -> web.Response:
    app = request.app
    config = app[CONFIG]
    presence = app[BOT].voice_of(request[USER]["id"])
    return web.json_response(
        {
            "user": request[USER],
            "bot": app[BOT].status(),
            "voice": {"guild": presence.guild, "channel": presence.channel} if presence else None,
            "limits": {
                "max_upload_bytes": config.max_upload_bytes,
                "max_duration_s": config.max_duration_s,
            },
            "stop_word": config.stop_word,
            "can_mark_discreet": _may_mark_discreet(request),
            "sounds": [
                sound.public()
                for sound in app[STORE].all()
                if not config.hidden_from(sound, request[USER]["id"])
            ],
        }
    )


async def api_upload(request: web.Request) -> web.Response:
    app = request.app
    config = app[CONFIG]
    if not request.content_type.startswith("multipart/"):
        raise ApiError(400, "Envoi invalide.")

    fields: dict[str, str] = {}
    upload = config.tmp_dir / f"{secrets.token_hex(8)}.upload"
    received = False
    try:
        reader = await request.multipart()
        async for part in reader:
            if not isinstance(part, BodyPartReader):
                continue
            if part.name == "file" and not received:
                received = True
                await _save_part(part, upload, config.max_upload_bytes)
            elif part.name in ("name", "trigger", "match_mode", "discreet"):
                fields[part.name] = await _read_text(part)
        if not received:
            raise ApiError(400, "Choisis un fichier audio.", "file")

        name = _clean_name(fields.get("name", ""))
        mode = fields.get("match_mode", "").strip() or triggers.EXACT
        trigger, key = _check_trigger(app, fields.get("trigger", ""), mode)

        sound_id = new_sound_id()
        target = app[STORE].path(sound_id)
        try:
            async with app[TRANSCODE_SLOTS]:
                result = await audio.transcode(
                    upload,
                    target,
                    max_duration_s=config.max_duration_s,
                    loudness_lufs=config.loudness_lufs,
                )
        except audio.AudioError as exc:
            raise ApiError(422, str(exc), "file") from exc
        try:
            sound = app[STORE].add(
                sound_id=sound_id,
                name=name,
                trigger=trigger,
                trigger_key=key,
                match_mode=mode,
                duration_ms=result.duration_ms,
                size_bytes=result.size_bytes,
                uploader_id=request[USER]["id"],
                uploader_name=request[USER]["name"],
            )
        except DuplicateTrigger:
            # Un autre envoi a pris ce mot pendant la conversion.
            target.unlink(missing_ok=True)
            raise ApiError(
                409, f"Le mot « {trigger} » déclenche déjà un autre son.", "trigger"
            ) from None
    finally:
        upload.unlink(missing_ok=True)

    if _may_mark_discreet(request) and _wants_discreet(fields.get("discreet", "")):
        sound = app[STORE].set_discreet(sound.id, True) or sound
    log.info("Son ajouté par %s : « %s » (mot « %s »)", sound.uploader_name, name, trigger)
    app[BOT].sounds_changed()
    return web.json_response(sound.public(), status=201)


async def api_update(request: web.Request) -> web.Response:
    app = request.app
    current = _existing_sound(request)
    body = await _json_body(request)
    name = _clean_name(str(body.get("name", current.name)))
    mode = str(body.get("match_mode", current.match_mode))
    trigger, key = _check_trigger(
        app, str(body.get("trigger", current.trigger)), mode, except_id=current.id
    )
    try:
        updated = app[STORE].update(
            current.id, name=name, trigger=trigger, trigger_key=key, match_mode=mode
        )
    except DuplicateTrigger:
        raise ApiError(409, f"Le mot « {trigger} » déclenche déjà un autre son.", "trigger") from None
    if updated is None:
        raise ApiError(404, "Ce son n'existe plus.", "missing")
    if "discreet" in body and _may_mark_discreet(request):
        updated = app[STORE].set_discreet(current.id, _wants_discreet(body["discreet"])) or updated
    app[BOT].sounds_changed()
    return web.json_response(updated.public())


async def api_delete(request: web.Request) -> web.Response:
    sound = _existing_sound(request)
    request.app[STORE].delete(sound.id)
    log.info("Son supprimé par %s : « %s »", request[USER]["name"], sound.name)
    request.app[BOT].sounds_changed()
    return web.Response(status=204)


async def api_audio(request: web.Request) -> web.StreamResponse:
    sound = _existing_sound(request)
    path = request.app[STORE].path(sound.id)
    if not path.is_file():
        raise ApiError(404, "Le fichier de ce son est introuvable.", "missing")
    # Un identifiant désigne toujours le même contenu : le navigateur peut le garder.
    return web.FileResponse(
        path,
        headers={"Content-Type": "audio/ogg", "Cache-Control": "private, max-age=86400"},
    )


async def api_play(request: web.Request) -> web.Response:
    sound = _existing_sound(request)
    outcome = request.app[BOT].play_for(sound, request[USER]["id"])
    if outcome is not PlayOutcome.OK:
        raise ApiError(409, PLAY_ERRORS[outcome], outcome.value)
    return web.json_response({"status": "ok"})


async def api_stop(request: web.Request) -> web.Response:
    return web.json_response({"stopped": request.app[BOT].stop_for(request[USER]["id"])})


async def api_logout(request: web.Request) -> web.Response:
    response = web.json_response({"status": "ok"})
    response.del_cookie(SESSION_COOKIE, path="/")
    return response


# --- assemblage ---------------------------------------------------------------------------


def create_app(config: Config, store: SoundStore, signer: Signer, bot: BotLink) -> web.Application:
    config.tmp_dir.mkdir(parents=True, exist_ok=True)
    for leftover in config.tmp_dir.iterdir():
        if leftover.is_file():
            leftover.unlink()  # envois interrompus par un arrêt

    app = web.Application(middlewares=[security_headers, api_errors, authentication])
    app[CONFIG] = config
    app[STORE] = store
    app[SIGNER] = signer
    app[BOT] = bot
    app[STOP_KEY] = triggers.normalize(config.stop_word)
    app[TRANSCODE_SLOTS] = asyncio.Semaphore(2)
    app[PAGES] = {
        name: (STATIC_DIR / f"{name}.html").read_text(encoding="utf-8") for name in ("index", "login")
    }

    app.router.add_get("/", index)
    app.router.add_get("/auth", auth)
    app.router.add_get("/healthz", healthz)
    app.router.add_static("/static/", STATIC_DIR)
    app.router.add_get("/api/state", api_state)
    app.router.add_post("/api/sounds", api_upload)
    app.router.add_patch(f"/api/sounds/{SOUND_ID}", api_update)
    app.router.add_delete(f"/api/sounds/{SOUND_ID}", api_delete)
    app.router.add_get(f"/api/sounds/{SOUND_ID}/audio", api_audio)
    app.router.add_post(f"/api/sounds/{SOUND_ID}/play", api_play)
    app.router.add_post("/api/stop", api_stop)
    app.router.add_post("/api/logout", api_logout)
    return app


async def start_web(app: web.Application, host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("Interface web à l'écoute sur http://%s:%d", host, port)
    return runner
