"""Panneau de boutons dans un salon Discord : un bouton par son, plus « Couper le son ».

Les boutons survivent aux redémarrages du bot : leur identifiant porte celui du son, et
discord.py les reconstruit à la volée (`DynamicItem`). Le panneau est un ou plusieurs
messages (25 boutons au plus par message, limite de Discord), réécrits quand la
bibliothèque change.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

import discord

from .link import PLAY_ERRORS, PlayOutcome
from .store import Sound

log = logging.getLogger(__name__)

BUTTONS_PER_MESSAGE = 25
LABEL_MAX_LENGTH = 80
HEADER = "🔊 **Soundboard** : clique sur un son pour le jouer dans ton salon vocal."
EMPTY = "🔊 **Soundboard** : aucun son pour l'instant. Ajoutes-en avec `/soundboard`."


class PlayButton(discord.ui.DynamicItem[discord.ui.Button], template=r"sb:play:(?P<id>[0-9a-f]{12})"):
    def __init__(self, sound_id: str, label: str) -> None:
        super().__init__(
            discord.ui.Button(
                label=label[:LABEL_MAX_LENGTH] or "?",
                style=discord.ButtonStyle.secondary,
                custom_id=f"sb:play:{sound_id}",
            )
        )
        self.sound_id = sound_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> PlayButton:
        return cls(match["id"], item.label or "")

    async def callback(self, interaction: discord.Interaction) -> None:
        await play_from_interaction(interaction, self.sound_id)


class StopButton(discord.ui.DynamicItem[discord.ui.Button], template=r"sb:stop"):
    def __init__(self) -> None:
        super().__init__(
            discord.ui.Button(
                label="Couper le son", style=discord.ButtonStyle.danger, custom_id="sb:stop"
            )
        )

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> StopButton:
        return cls()

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Any = interaction.client
        stopped = interaction.guild_id is not None and bot.players.stop(interaction.guild_id)
        if stopped:
            await interaction.response.defer()
        else:
            await interaction.response.send_message("Rien n'est en cours de lecture.", ephemeral=True)


async def play_from_interaction(
    interaction: discord.Interaction, sound_id: str, *, ack: str | None = None
) -> None:
    """Joue un son pour l'auteur d'une interaction (bouton ou commande `/son`).

    Sur un bouton, un succès n'affiche rien : le son est la réponse. Une commande doit
    répondre quelque chose : `ack` est alors montré au seul demandeur. En cas d'échec, un
    message visible du seul demandeur dit pourquoi.
    """
    bot: Any = interaction.client
    if interaction.guild_id is None or not bot.config.guild_allowed(interaction.guild_id):
        await interaction.response.send_message(
            "Ce serveur n'est pas autorisé à utiliser ce bot.", ephemeral=True
        )
        return
    sound = bot.store.get(sound_id)
    if sound is None or bot.config.hidden_from(sound, interaction.user.id):
        await interaction.response.send_message("Ce son n'existe plus.", ephemeral=True)
        return
    voice = getattr(interaction.user, "voice", None)
    outcome = bot.request_play(sound, voice.channel if voice else None)
    if outcome is PlayOutcome.OK and ack is None:
        await interaction.response.defer()
    elif outcome is PlayOutcome.OK:
        await interaction.response.send_message(ack, ephemeral=True)
    else:
        await interaction.response.send_message(PLAY_ERRORS[outcome], ephemeral=True)


def build_pages(sounds: Sequence[Sound]) -> list[tuple[str | None, discord.ui.View]]:
    """Découpe la bibliothèque en messages : le texte d'en-tête va sur le premier."""
    items: list[discord.ui.DynamicItem] = [PlayButton(sound.id, sound.name) for sound in sounds]
    items.append(StopButton())
    pages: list[tuple[str | None, discord.ui.View]] = []
    for start in range(0, len(items), BUTTONS_PER_MESSAGE):
        view = discord.ui.View(timeout=None)
        for item in items[start : start + BUTTONS_PER_MESSAGE]:
            view.add_item(item)
        header = (HEADER if sounds else EMPTY) if start == 0 else None
        pages.append((header, view))
    return pages


async def render(channel: Any, sounds: Sequence[Sound], message_ids: Sequence[int]) -> list[int]:
    """Écrit le panneau dans `channel` en réutilisant ses messages existants.

    Rend les identifiants des messages qui le composent désormais. Lève
    `discord.Forbidden` si le bot n'a pas le droit d'écrire dans le salon.
    """
    pages = build_pages(sounds)
    kept: list[int] = []
    for index, (content, view) in enumerate(pages):
        if index < len(message_ids):
            try:
                await channel.get_partial_message(message_ids[index]).edit(content=content, view=view)
                kept.append(message_ids[index])
                continue
            except discord.NotFound:
                pass  # message supprimé à la main : on le recrée
        message = await channel.send(content=content, view=view)
        kept.append(message.id)
    for extra in message_ids[len(pages) :]:
        try:
            await channel.get_partial_message(extra).delete()
        except discord.HTTPException:
            pass
    return kept
