"""Point d'entrée : `soundboard-bot` lance le bot et l'interface web."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys

import discord

from . import __version__
from .auth import Signer
from .bot import SoundboardBot
from .config import Config, ConfigError
from .link import OfflineBot
from .store import SoundStore
from .web import create_app, start_web

log = logging.getLogger("soundboard")

# Code de sortie des erreurs de configuration : systemd ne relance pas le service dessus.
EXIT_CONFIG = 2


async def serve(config: Config, *, web_only: bool) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)

    store = SoundStore(config.db_path, config.sounds_dir)
    signer = Signer(config.secret_key)
    try:
        if web_only:
            app = create_app(config, store, signer, OfflineBot())
            runner = await start_web(app, config.host, config.port)
            log.info("Mode interface seule : le bot n'est pas connecté à Discord.")
            try:
                await stop.wait()
            finally:
                await runner.cleanup()
            return

        bot = SoundboardBot(config, store, signer)
        async with bot:
            running = asyncio.create_task(bot.start(config.discord_token))
            stopping = asyncio.create_task(stop.wait())
            await asyncio.wait({running, stopping}, return_when=asyncio.FIRST_COMPLETED)
            stopping.cancel()
            if not running.done():
                await bot.close()
            with contextlib.suppress(asyncio.CancelledError):
                await running  # relève l'erreur de connexion s'il y en a une
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="soundboard-bot",
        description="Bot Discord soundboard et son interface web de gestion des sons.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--web-only",
        action="store_true",
        help="lance seulement l'interface web, sans connexion à Discord",
    )
    commands = parser.add_subparsers(dest="command")
    link = commands.add_parser(
        "login-link",
        help="affiche un lien de connexion à l'interface web (dépannage, mode --web-only)",
    )
    link.add_argument("--name", default="admin", help="nom affiché dans l'interface")
    link.add_argument("--uid", default="0", help="identifiant Discord à endosser (0 : aucun)")
    args = parser.parse_args(argv)

    try:
        config = Config.from_env(require_token=args.command is None and not args.web_only)
    except ConfigError as exc:
        print(f"Configuration invalide : {exc}", file=sys.stderr)
        return EXIT_CONFIG

    if args.command == "login-link":
        signer = Signer(config.secret_key)
        print(signer.login_url(config.public_url, uid=args.uid, name=args.name))
        return 0

    discord.utils.setup_logging(level=logging.INFO)
    try:
        asyncio.run(serve(config, web_only=args.web_only))
    except discord.LoginFailure:
        log.error(
            "Discord refuse le jeton du bot : vérifie DISCORD_TOKEN (portail développeur, "
            "onglet Bot, « Reset Token »)."
        )
        return EXIT_CONFIG
    except discord.PrivilegedIntentsRequired:
        log.error(
            "L'intent « Message Content » n'est pas activé : portail développeur, onglet Bot, "
            "section « Privileged Gateway Intents ». Sans lui, le bot ne peut pas lire les "
            "mots déclencheurs."
        )
        return EXIT_CONFIG
    except OSError as exc:
        log.error("Démarrage impossible : %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
