# CLAUDE.md — soundboard-bot

Bot Discord soundboard (`discord.py`) et son interface web (`aiohttp`), dans un seul processus.
GitLab `zeppelinlg/soundboard-bot` (id 369). Usage et réglages : `README.md` et `.env.example`.

## Commandes

```bash
.venv/bin/pytest -q && .venv/bin/ruff check . && .venv/bin/ruff format --check .
SOUNDBOARD_DATA_DIR=/chemin/jetable .venv/bin/soundboard-bot --web-only   # interface sans Discord
.venv/bin/soundboard-bot login-link --name Moi                             # lien de connexion
```

## Ce qui ne se déduit pas du code

- **`davey` reste sous 0.2** tant que `discord.py` n'a pas publié Rapptz/discord.py#10548 : avec
  la 0.2, le bot se connecte, s'affiche comme parlant, et personne n'entend rien.
- **La voix réelle n'est couverte par aucun test** : `tests/test_bot.py` joue l'enchaînement face
  à de faux objets Discord. Toute modification de `player.py` se valide sur un vrai salon vocal.
  `_wait_until_audible` lit un attribut privé de discord.py (`voice._connection`) : à revérifier
  à chaque montée de version.
- `SOUNDBOARD_JOIN_DELAY_MS` (250) et `SOUNDBOARD_LEAVE_DELAY_MS` (500) sont des valeurs de
  départ, jamais mesurées en conditions réelles : si le début ou la fin d'un son est coupé,
  c'est là qu'il faut régler.
- Les fichiers envoyés sont hostiles par principe : ne jamais retirer `-protocol_whitelist` ni
  `-format_whitelist` des appels ffmpeg (`audio.py`).

## Déploiement

- **LXC 111 `audiobot`** (pve3, `10.101.0.46`, Debian 13), service systemd `soundboard-bot`
  (utilisateur `soundboard`), venv `/opt/soundboard-bot/venv`, données `/var/lib/soundboard-bot`
  (sons, SQLite, `secret.key`), configuration `/etc/soundboard-bot/soundboard-bot.env` (0640).
- **Exposition** : `https://audiobot.zeppelinlg.com` → NPM #58, derrière tinyauth (`apps.acl`),
  puis la session de l'app. Deux couches : tinyauth filtre qui atteint le site, le lien
  `/soundboard` dit qui est la personne sur Discord.
- **Mise à jour** (pas de déploiement automatique) : `pip wheel . --no-deps -w dist`, pousser la
  roue dans la LXC, `/opt/soundboard-bot/venv/bin/pip install --upgrade <roue>`,
  `systemctl restart soundboard-bot`.
- Tant que `DISCORD_TOKEN` est vide, le drop-in
  `/etc/systemd/system/soundboard-bot.service.d/web-only.conf` lance l'interface seule. Une fois
  le jeton posé : supprimer ce drop-in, `systemctl daemon-reload`, redémarrer.
