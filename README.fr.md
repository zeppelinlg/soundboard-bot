# soundboard-bot

*[English version](README.md)*

Bot Discord de type soundboard, sans les limites de la fonction native : quelqu'un tape un
**mot déclencheur** dans le chat, le bot rejoint son salon vocal, joue le son et repart.
Une interface web sert à envoyer de nouveaux sons, choisir leur mot, les écouter et les jouer.

## Fonctionnement

- **Dans le chat** : un message égal au mot déclencheur joue le son dans le salon vocal de son
  auteur. Un son peut aussi être réglé pour partir dès que le mot apparaît dans une phrase.
  Accents et majuscules sont ignorés (`Pépite` = `pepite`).
- **`stop`** (ou `/stop`) coupe le son en cours et vide la file d'attente.
- **`/soundboard`** : le bot répond, à toi seul, par un lien personnel vers l'interface web.
  Pas de compte ni de mot de passe : être membre du serveur suffit. Pour restreindre l'accès,
  limite cette commande à un rôle dans *Paramètres du serveur → Intégrations*.
- **`/son`** joue un son en proposant les noms au fil de la frappe.
- **`/panneau`** (réservé à qui peut gérer le serveur et aux propriétaires du bot) pose dans le salon courant un panneau de
  boutons, un par son, qui se met à jour quand la bibliothèque change. Le bot doit pouvoir
  « Envoyer des messages » dans ce salon.
- **Sons discrets** : un son marqué « Discret » ne figure pas sur le panneau, reste invisible des
  personnes listées dans `SOUNDBOARD_DISCREET_USER_IDS`, ne part pas si l'une d'elles est dans le
  salon vocal et se coupe si elle y entre. Le mot tapé dans le chat, lui, reste visible de tous :
  préférer `/son` ou l'interface web pour le déclencher.
- **Interface web** : clic sur un son = lecture dans ton salon vocal (ou dans le navigateur si
  tu n'es pas en vocal). Envoi par glisser-déposer.
- À l'envoi, chaque son est contrôlé, débarrassé de ses silences de début et de fin, ramené à
  un volume homogène et converti en Opus. Limites par défaut : 30 s, 20 Mo.

## Créer le bot sur Discord

1. <https://discord.com/developers/applications> → *New Application*.
2. Onglet **Installation** : *Install Link* → `None` (nécessaire pour l'étape suivante).
3. Onglet **Bot** : décocher *Public Bot*, activer **Message Content Intent**, puis
   *Reset Token* et conserver le jeton.
4. Inviter le bot (remplacer `APP_ID` par l'*Application ID*) :
   `https://discord.com/oauth2/authorize?client_id=APP_ID&scope=bot+applications.commands&permissions=3214400`
   (voir les salons, se connecter, parler, réagir, lire l'historique, envoyer des messages).

## Lancer

Prérequis : Python ≥ 3.11 et `ffmpeg`.

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env      # renseigner DISCORD_TOKEN et SOUNDBOARD_PUBLIC_URL
.venv/bin/soundboard-bot
```

- `soundboard-bot --web-only` : l'interface seule, sans Discord (gérer les sons, développer).
- `soundboard-bot login-link --name Moi` : affiche un lien de connexion (dépannage).

Les réglages sont décrits dans [`.env.example`](.env.example).

## Développer

```bash
.venv/bin/pytest -q && .venv/bin/ruff check . && .venv/bin/ruff format --check .
```

Les tests couvrent la conversion audio (vrai ffmpeg), l'API web et l'enchaînement
entrer/jouer/repartir face à de faux objets Discord. Ils ne couvrent pas la connexion vocale
réelle : celle-ci se vérifie sur un vrai serveur.

## Dépendance figée : `davey < 0.2`

Le chiffrement vocal de bout en bout (DAVE) est obligatoire sur Discord depuis mars 2026.
`discord.py` 2.7.1 ne sait pas piloter `davey` 0.2 : le bot se connecte, s'affiche comme
parlant, et personne n'entend rien. La borne est à lever quand
[Rapptz/discord.py#10548](https://github.com/Rapptz/discord.py/pull/10548) sera publié.
