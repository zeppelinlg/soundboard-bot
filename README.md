# soundboard-bot

*[Version française](README.fr.md)*

A self-hosted Discord soundboard bot without the limits of Discord's built-in soundboard:
someone types a **trigger word** in the chat, the bot joins their voice channel, plays the
sound and leaves. A web interface lets you upload new sounds, pick their trigger word, preview
them and play them.

Built with [discord.py](https://github.com/Rapptz/discord.py) and
[aiohttp](https://github.com/aio-libs/aiohttp), in a single Python process. The bot's commands
and the web interface are in French.

## Features

- **Trigger words in chat**: a message equal to a sound's trigger word plays it in the author's
  voice channel. A sound can also be set to fire whenever the word appears in a sentence.
  Accents and case are ignored (`Pépite` = `pepite`).
- **`stop`** (or `/stop`) cuts the current sound and clears the queue.
- **`/soundboard`** replies, to you only, with a personal link to the web interface. No account
  or password: being a member of the server is enough. To restrict access, limit this command
  to a role in *Server Settings → Integrations*.
- **`/son`** plays a sound, with name autocompletion.
- **`/panneau`** (server managers and bot owners only) posts a panel of buttons in the current
  channel, one per sound, kept up to date when the library changes. The bot needs the
  "Send Messages" permission in that channel.
- **Discreet sounds**: a sound marked "Discret" is left off the panel, hidden from the users
  listed in `SOUNDBOARD_DISCREET_USER_IDS`, does not play while one of them is in the voice
  channel, and stops if one of them joins. The word typed in chat is still visible to everyone:
  use `/son` or the web interface to trigger it.
- **Web interface**: click a sound to play it in your voice channel (or in the browser if you
  are not in voice). Drag-and-drop upload.
- **Audio processing on upload**: each sound is validated, trimmed of leading and trailing
  silence, loudness-normalised and converted to Opus. Default limits: 30 s, 20 MB. Uploaded files
  are treated as hostile: ffmpeg runs with protocol and format whitelists.

## Create the bot on Discord

1. <https://discord.com/developers/applications> → *New Application*.
2. **Installation** tab: *Install Link* → `None` (required for the next step).
3. **Bot** tab: untick *Public Bot*, enable **Message Content Intent**, then *Reset Token* and
   keep the token.
4. Invite the bot (replace `APP_ID` with the *Application ID*):
   `https://discord.com/oauth2/authorize?client_id=APP_ID&scope=bot+applications.commands&permissions=3214400`
   (view channels, connect, speak, add reactions, read message history, send messages).

## Run

Requirements: Python ≥ 3.11 and `ffmpeg`.

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env      # set DISCORD_TOKEN and SOUNDBOARD_PUBLIC_URL
.venv/bin/soundboard-bot
```

- `soundboard-bot --web-only`: web interface only, without Discord (manage sounds, develop).
- `soundboard-bot login-link --name Me`: prints a login link (troubleshooting).

All settings are documented in [`.env.example`](.env.example). For production, run it as a
systemd service behind a reverse proxy, with `SOUNDBOARD_PUBLIC_URL` set to its public address.

## Develop

```bash
.venv/bin/pytest -q && .venv/bin/ruff check . && .venv/bin/ruff format --check .
```

Tests cover audio conversion (real ffmpeg), the web API and the join/play/leave sequence
against fake Discord objects. They do not cover the actual voice connection, which has to be
checked on a real server.

## Pinned dependency: `davey < 0.2`

End-to-end voice encryption (DAVE) has been mandatory on Discord since March 2026.
`discord.py` 2.7.1 cannot drive `davey` 0.2: the bot connects, shows as speaking, and nobody
hears anything. The pin can be lifted once
[Rapptz/discord.py#10548](https://github.com/Rapptz/discord.py/pull/10548) is released.

## Contributing

Development happens on a self-hosted GitLab; this GitHub repository is a read-only mirror.
Issues are welcome here; pull requests will be applied upstream by hand.
