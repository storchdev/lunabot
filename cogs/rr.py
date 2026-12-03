"""Reaction roles: react on a message to get a role, unreact to lose it.

Data (unchanged from the old cog):
- `rrs`: one row per message. `map` is a JSON object of emoji string -> role id,
  `max_sel` is -1 for no limit, `req_time` is seconds (0 = none).
- `rr_selections`: which roles each user picked from which message. Only used
  to enforce `max_sel`.

Rows are cached in memory (`ReactionRoles.rrs`, keyed by message id) since every
reaction in the server goes through the listeners. Edit rows through the
commands, or reload the cog after touching the table by hand.
"""

from __future__ import annotations

import datetime
import json
import re
from contextlib import suppress
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import discord
from discord import ButtonStyle, TextStyle, app_commands, ui
from discord.ext import commands

from cogs.utils import AdminCog

if TYPE_CHECKING:
    from bot import LunaBot

NO_LIMIT = -1
MAX_REACTIONS = 20  # Discord's cap on distinct reactions per message
EDITOR_TIMEOUT = 900  # matches the 15 min an interaction token stays valid
LIST_PAGE_SIZE = 8

MESSAGE_LINK_RE = re.compile(r"/channels/(?:\d+|@me)/(\d+)/(\d+)")
DURATION_RE = re.compile(r"(\d+)\s*([dhm])", re.IGNORECASE)
DURATION_UNITS = {"d": 86400, "h": 3600, "m": 60}


# ---------------------------------------------------------------- helpers


def emoji_key(emoji: discord.PartialEmoji | str) -> str:
    """Identity of an emoji: its id if custom, else the unicode character.

    Map keys store the full `<:name:id>` string, so comparing raw strings
    breaks as soon as an emoji gets renamed. Compare these instead.
    """
    if isinstance(emoji, str):
        emoji = discord.PartialEmoji.from_str(emoji)
    return str(emoji.id) if emoji.id else emoji.name


def resolve_emoji(bot: LunaBot, guild: discord.Guild, text: str) -> str | None:
    """Turn what someone typed (`<:x:id>`, `:x:`, `x`, an id, or unicode) into a map key."""
    text = text.strip()
    partial = discord.PartialEmoji.from_str(text)
    if partial.id:
        emoji = bot.get_emoji(partial.id)
    elif text.isdigit():
        emoji = bot.get_emoji(int(text))
    else:
        name = text.strip(":")
        emoji = discord.utils.get(guild.emojis, name=name) or discord.utils.get(
            bot.emojis, name=name
        )
        if emoji is None and not text.isascii():
            return text  # unicode; Discord rejects it on save if it isn't a real emoji
    return str(emoji) if emoji else None


def option_emoji(bot: LunaBot, key: str) -> discord.PartialEmoji | None:
    """Emoji for a select option, or None if the bot can't use it (Discord would reject it)."""
    partial = discord.PartialEmoji.from_str(key)
    if partial.id and bot.get_emoji(partial.id) is None:
        return None
    return partial


def parse_duration(text: str) -> int | None:
    """`3d 12h` -> seconds. Blank -> 0, garbage -> None."""
    text = text.strip()
    if not text:
        return 0
    matches = DURATION_RE.findall(text)
    if not matches:
        return None
    return sum(int(n) * DURATION_UNITS[unit.lower()] for n, unit in matches)


def format_duration(seconds: int) -> str:
    parts = []
    for unit, size in DURATION_UNITS.items():
        amount, seconds = divmod(seconds, size)
        if amount:
            parts.append(f"{amount}{unit}")
    return " ".join(parts) or f"{seconds}s"


def picked_id(select: ui.Select | ui.RoleSelect | ui.ChannelSelect) -> int | None:
    """First picked id from a modal select (values may be objects or raw ids)."""
    if not select.values:
        return None
    value = select.values[0]
    return int(getattr(value, "id", value))


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ------------------------------------------------------------------ model


@dataclass
class ReactionRole:
    id: int | None = None  # None until saved
    channel_id: int | None = None
    message_id: int | None = None
    pairs: dict[str, int] = field(default_factory=dict)  # the `map` column
    max_sel: int = NO_LIMIT
    req_role_id: int | None = None
    no_role_msg: str | None = None
    req_time: int = 0
    no_time_msg: str | None = None

    @classmethod
    def from_row(cls, row) -> ReactionRole:
        pairs = row["map"] or {}
        if isinstance(pairs, str):  # jsonb comes back as a string (no codec set)
            pairs = json.loads(pairs)
        return cls(
            id=row["id"],
            channel_id=row["channel_id"],
            message_id=row["message_id"],
            pairs=pairs,
            max_sel=row["max_sel"] if row["max_sel"] is not None else NO_LIMIT,
            req_role_id=row["req_role_id"],
            no_role_msg=row["no_role_msg"],
            req_time=row["req_time"] or 0,
            no_time_msg=row["no_time_msg"],
        )

    def copy(self) -> ReactionRole:
        return replace(self, pairs=dict(self.pairs))

    def jump_url(self, guild_id: int) -> str:
        return f"https://discord.com/channels/{guild_id}/{self.channel_id}/{self.message_id}"

    def role_for(self, emoji: discord.PartialEmoji) -> int | None:
        key = emoji_key(emoji)
        for stored, role_id in self.pairs.items():
            if emoji_key(stored) == key:
                return role_id
        return None

    def emoji_for(self, role_id: int) -> str | None:
        return next((e for e, r in self.pairs.items() if r == role_id), None)

    def describe_limit(self) -> str:
        if self.max_sel == NO_LIMIT:
            return "no limit"
        if self.max_sel == 1:
            return "just one (picking another swaps it)"
        return f"up to {self.max_sel}"


# ------------------------------------------------------------------ views


class OwnedLayoutView(ui.LayoutView):
    """LayoutView only its owner can click; everyone else is silently ignored (like utils.View)."""

    def __init__(
        self, owner: discord.abc.User, *, timeout: float | None = EDITOR_TIMEOUT
    ):
        super().__init__(timeout=timeout)
        self.owner = owner
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner.id:
            return True
        await interaction.response.defer()
        return False

    def close(self, note: str, accent: int) -> None:
        """Swap everything for a single line and stop listening."""
        self.clear_items()
        self.add_item(ui.Container(ui.TextDisplay(note), accent_colour=accent))
        self.stop()

    async def on_timeout(self) -> None:
        if self.message is None:
            return
        self.close("-# timed out", accent=discord.Colour.dark_grey().value)
        with suppress(discord.HTTPException):
            await self.message.edit(view=self)


def button(
    label: str, callback, *, style=ButtonStyle.grey, disabled=False, emoji=None
) -> ui.Button:
    btn = ui.Button(label=label, style=style, disabled=disabled, emoji=emoji)
    btn.callback = callback
    return btn


class RREditor(OwnedLayoutView):
    """One panel for creating or editing a reaction role. Nothing is written until Save."""

    def __init__(
        self,
        cog: ReactionRoles,
        owner: discord.Member,
        rr: ReactionRole,
        *,
        channel: discord.TextChannel | None = None,
    ):
        super().__init__(owner)
        self.cog = cog
        self.bot = cog.bot
        self.guild: discord.Guild = owner.guild
        self.rr = rr.copy()
        self.original_pairs = dict(rr.pairs)

        # only used when creating: either post a new message here...
        self.channel = channel
        self.text: str | None = None
        self.embed_name: str | None = None
        # ...or attach to a message that already exists
        self.existing: discord.Message | None = None
        self.render()

    @property
    def editing(self) -> bool:
        return self.rr.id is not None

    @property
    def accent(self) -> int:
        return self.bot.DEFAULT_EMBED_COLOR

    def problems(self) -> list[str]:
        issues = []
        if not self.editing and not (self.existing or self.text or self.embed_name):
            issues.append("set the message text/embed, or pick an existing message")
        if not self.rr.pairs:
            issues.append("add at least one role")
        return issues

    # ---- rendering

    def message_summary(self) -> str:
        if self.editing:
            return f"[jump to message]({self.rr.jump_url(self.guild.id)}) in <#{self.rr.channel_id}>"
        if self.existing:
            return f"existing [message]({self.existing.jump_url}) in {self.existing.channel.mention}"
        lines = [f"new message in {self.channel.mention}"]
        if self.text:
            lines.append(">>> " + shorten(self.text, 300))
        if self.embed_name:
            lines.insert(1, f"embed: `{self.embed_name}`")
        if len(lines) == 1:
            lines.append("-# no text or embed yet")
        return "\n".join(lines)

    def roles_summary(self) -> str:
        if not self.rr.pairs:
            return "-# none yet"
        lines = []
        for emoji, role_id in self.rr.pairs.items():
            role = self.guild.get_role(role_id)
            lines.append(
                f"{emoji} → {role.mention if role else f'~~deleted role~~ `{role_id}`'}"
            )
        return "\n".join(lines)

    def rules_summary(self) -> str:
        rr = self.rr
        role_req = "none"
        if rr.req_role_id:
            role_req = f"<@&{rr.req_role_id}>" + ("" if rr.no_role_msg else " (no DM)")
        time_req = "none"
        if rr.req_time:
            time_req = format_duration(rr.req_time) + (
                "" if rr.no_time_msg else " (no DM)"
            )
        return (
            f"**Limit:** {rr.describe_limit()}\n"
            f"**Required role:** {role_req}\n"
            f"**Time in server:** {time_req}"
        )

    def render(self) -> None:
        self.clear_items()
        title = (
            f"## Editing Reaction Role #{self.rr.id}"
            if self.editing
            else "## New Reaction Role"
        )
        message_text = ui.TextDisplay(f"### Message\n{self.message_summary()}")

        container = ui.Container(accent_colour=self.accent)
        container.add_item(ui.TextDisplay(title))
        container.add_item(ui.Separator())
        if self.editing:  # the message itself can't be swapped after the fact
            container.add_item(message_text)
        else:
            container.add_item(
                ui.Section(message_text, accessory=button("Edit", self.edit_message))
            )

        container.add_item(ui.Separator())
        full = len(self.rr.pairs) >= MAX_REACTIONS
        container.add_item(
            ui.Section(
                ui.TextDisplay(f"### Roles\n{self.roles_summary()}"),
                accessory=button(
                    "Add", self.add_pair, style=ButtonStyle.blurple, disabled=full
                ),
            )
        )
        if self.rr.pairs:
            container.add_item(ui.ActionRow(self.remove_select()))

        container.add_item(ui.Separator())
        container.add_item(
            ui.Section(
                ui.TextDisplay(f"### Rules\n{self.rules_summary()}"),
                accessory=button("Edit", self.edit_rules),
            )
        )

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.large))
        issues = self.problems()
        if issues:
            container.add_item(ui.TextDisplay("\n".join(f"-# ⚠️ {i}" for i in issues)))
        container.add_item(
            ui.ActionRow(
                button(
                    "Save", self.save, style=ButtonStyle.green, disabled=bool(issues)
                ),
                button("Cancel", self.cancel, style=ButtonStyle.red),
            )
        )
        self.add_item(container)

    def remove_select(self) -> ui.Select:
        options = []
        for emoji, role_id in self.rr.pairs.items():
            role = self.guild.get_role(role_id)
            options.append(
                discord.SelectOption(
                    label=shorten(
                        role.name if role else f"deleted role {role_id}", 100
                    ),
                    value=emoji,
                    emoji=option_emoji(self.bot, emoji),
                )
            )
        select = ui.Select(placeholder="Remove a role…", options=options)

        async def on_remove(interaction: discord.Interaction):
            self.rr.pairs.pop(select.values[0], None)
            # a limit only makes sense below the number of roles
            if self.rr.max_sel >= len(self.rr.pairs):
                self.rr.max_sel = NO_LIMIT
            await self.refresh(interaction)

        select.callback = on_remove
        return select

    async def refresh(self, interaction: discord.Interaction) -> None:
        self.render()
        await interaction.response.edit_message(
            view=self, allowed_mentions=discord.AllowedMentions.none()
        )

    # ---- callbacks

    async def edit_message(self, interaction: discord.Interaction):
        await interaction.response.send_modal(MessageModal(self))

    async def add_pair(self, interaction: discord.Interaction):
        await interaction.response.send_modal(PairModal(self))

    async def edit_rules(self, interaction: discord.Interaction):
        await interaction.response.send_modal(RulesModal(self))

    async def cancel(self, interaction: discord.Interaction):
        self.close(
            "-# cancelled, nothing was saved", accent=discord.Colour.dark_grey().value
        )
        await interaction.response.edit_message(view=self)

    async def save(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            message = await self.cog.save(self)
        except SaveError as e:
            await interaction.followup.send(f"Couldn't save: {e}", ephemeral=True)
            return

        verb = "Updated" if self.editing else "Created"
        self.rr.id = self.rr.id or self.cog.rrs[message.id].id
        self.close(
            f"✅ {verb} reaction role **#{self.rr.id}** on [this message]({message.jump_url}).",
            accent=self.accent,
        )
        await interaction.edit_original_response(view=self)


class SaveError(Exception):
    """Something the person saving should fix; the message is shown to them."""


def labelled(text: str, component: ui.Item, description: str | None = None) -> ui.Label:
    return ui.Label(text=text, component=component, description=description)


class MessageModal(ui.Modal, title="Reaction role message"):
    def __init__(self, editor: RREditor):
        super().__init__()
        self.editor = editor
        self.channel = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            # threads etc. aren't valid picks, so only prefill a normal channel
            default_values=[editor.channel]
            if isinstance(editor.channel, discord.TextChannel)
            else [],
        )
        self.text = ui.TextInput(
            style=TextStyle.long, required=False, max_length=2000, default=editor.text
        )
        self.embed_name = ui.TextInput(required=False, default=editor.embed_name)
        self.existing = ui.TextInput(
            required=False,
            placeholder="message link or ID",
            default=editor.existing.jump_url if editor.existing else None,
        )
        self.add_item(labelled("Channel", self.channel))
        self.add_item(labelled("Text", self.text))
        self.add_item(labelled("Embed name", self.embed_name, "name of a saved embed"))
        self.add_item(
            labelled(
                "Or use an existing message",
                self.existing,
                "overrides the text/embed above",
            )
        )

    async def fetch_existing(self, raw: str, channel) -> discord.Message:
        if link := MESSAGE_LINK_RE.search(raw):
            channel = self.editor.bot.get_channel(int(link[1]))
            message_id = int(link[2])
        elif raw.isdigit():
            message_id = int(raw)
        else:
            raise SaveError("that's not a message link or ID")
        if channel is None:
            raise SaveError("I can't see that channel")
        if message_id in self.editor.cog.rrs:
            raise SaveError(
                "that message already has reaction roles, use `!editrr` on it"
            )
        try:
            return await channel.fetch_message(message_id)
        except discord.HTTPException:
            raise SaveError(f"couldn't find that message in {channel.mention}")

    async def on_submit(self, interaction: discord.Interaction):
        editor = self.editor
        channel = editor.bot.get_channel(picked_id(self.channel)) or editor.channel
        embed_name = self.embed_name.value.strip().lower() or None
        try:
            if embed_name and embed_name not in editor.bot.embeds:
                raise SaveError(f"no embed named `{embed_name}`")
            existing = None
            if raw := self.existing.value.strip():
                existing = await self.fetch_existing(raw, channel)
        except SaveError as e:
            await interaction.response.send_message(str(e), ephemeral=True)
            return

        editor.channel = channel
        editor.text = self.text.value or None
        editor.embed_name = embed_name
        editor.existing = existing
        await editor.refresh(interaction)


class PairModal(ui.Modal, title="Add a reaction role"):
    def __init__(self, editor: RREditor):
        super().__init__()
        self.editor = editor
        self.emoji = ui.TextInput(
            placeholder=":ML_flower_spin_1: or 🌸", max_length=100
        )
        self.role = ui.RoleSelect(required=True)
        self.add_item(labelled("Emoji", self.emoji, "paste it, or type its name"))
        self.add_item(labelled("Role", self.role))

    async def on_submit(self, interaction: discord.Interaction):
        editor = self.editor
        emoji = resolve_emoji(editor.bot, editor.guild, self.emoji.value)
        role = editor.guild.get_role(picked_id(self.role))

        error = None
        if emoji is None:
            error = f"couldn't find an emoji called `{self.emoji.value}` (it has to be from a server I'm in)"
        elif role is None:
            error = "couldn't find that role"
        elif not role.is_assignable():
            error = (
                f"I can't give out {role.mention}, it's managed or above my top role"
            )
        elif (other := editor.rr.emoji_for(role.id)) and emoji_key(other) != emoji_key(
            emoji
        ):
            error = f"{role.mention} is already on {other}"
        if error:
            await interaction.response.send_message(error, ephemeral=True)
            return

        # same emoji again just points it at the new role
        for stored in list(editor.rr.pairs):
            if emoji_key(stored) == emoji_key(emoji):
                del editor.rr.pairs[stored]
        editor.rr.pairs[emoji] = role.id
        await editor.refresh(interaction)


class RulesModal(ui.Modal, title="Reaction role rules"):
    def __init__(self, editor: RREditor):
        super().__init__()
        self.editor = editor
        rr = editor.rr

        # a limit of N out of N roles is the same as no limit, so only offer 1..N-1
        self.limit = None
        if len(rr.pairs) > 1:
            options = [discord.SelectOption(label="No limit", value=str(NO_LIMIT))]
            options += [
                discord.SelectOption(label=f"{n} role{'s' * (n > 1)}", value=str(n))
                for n in range(1, len(rr.pairs))
            ]
            for option in options:
                option.default = option.value == str(rr.max_sel)
            self.limit = ui.Select(options=options)
            self.add_item(
                labelled(
                    "Max roles per person",
                    self.limit,
                    "with 1, picking another swaps it",
                )
            )

        req_role = editor.guild.get_role(rr.req_role_id) if rr.req_role_id else None
        self.req_role = ui.RoleSelect(
            required=False, default_values=[req_role] if req_role else []
        )
        self.no_role_msg = ui.TextInput(
            style=TextStyle.long,
            required=False,
            max_length=1000,
            default=rr.no_role_msg,
        )
        self.req_time = ui.TextInput(
            required=False,
            placeholder="e.g. 3d or 1d 12h",
            default=format_duration(rr.req_time) if rr.req_time else None,
        )
        self.no_time_msg = ui.TextInput(
            style=TextStyle.long,
            required=False,
            max_length=1000,
            default=rr.no_time_msg,
        )
        self.add_item(labelled("Required role", self.req_role, "leave empty for none"))
        self.add_item(
            labelled("DM if they don't have it", self.no_role_msg, "optional")
        )
        self.add_item(
            labelled("Minimum time in server", self.req_time, "leave empty for none")
        )
        self.add_item(
            labelled(
                "DM if they're too new",
                self.no_time_msg,
                "{time} becomes a countdown like “in 2 days”",
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        req_time = parse_duration(self.req_time.value)
        if req_time is None:
            await interaction.response.send_message(
                f"`{self.req_time.value}` isn't a duration, try something like `3d` or `1d 12h`",
                ephemeral=True,
            )
            return

        rr = self.editor.rr
        if self.limit is not None:
            rr.max_sel = int(self.limit.values[0]) if self.limit.values else NO_LIMIT
        rr.req_role_id = picked_id(self.req_role)
        rr.no_role_msg = (self.no_role_msg.value or None) if rr.req_role_id else None
        rr.req_time = req_time
        rr.no_time_msg = (self.no_time_msg.value or None) if req_time else None
        await self.editor.refresh(interaction)


class RemoveView(OwnedLayoutView):
    def __init__(self, cog: ReactionRoles, owner: discord.Member, rr: ReactionRole):
        super().__init__(owner, timeout=180)
        self.cog = cog
        self.rr = rr
        self.add_item(
            ui.Container(
                ui.TextDisplay(
                    f"### Remove reaction role #{rr.id}?\n"
                    f"{' '.join(rr.pairs)} on [this message]({rr.jump_url(owner.guild.id)}) in <#{rr.channel_id}>\n"
                    "-# members keep any roles they already got"
                ),
                ui.ActionRow(
                    button(
                        "Remove + delete message",
                        self.remove_and_delete,
                        style=ButtonStyle.red,
                    ),
                    button("Remove, keep message", self.remove_only),
                    button("Cancel", self.cancel),
                ),
                accent_colour=discord.Colour.red(),
            )
        )

    async def finish(self, interaction: discord.Interaction, delete_message: bool):
        await interaction.response.defer()
        await self.cog.remove(self.rr, delete_message=delete_message)
        self.close(
            f"✅ Removed reaction role #{self.rr.id}.",
            accent=self.cog.bot.DEFAULT_EMBED_COLOR,
        )
        await interaction.edit_original_response(view=self)

    async def remove_and_delete(self, interaction: discord.Interaction):
        await self.finish(interaction, delete_message=True)

    async def remove_only(self, interaction: discord.Interaction):
        await self.finish(interaction, delete_message=False)

    async def cancel(self, interaction: discord.Interaction):
        self.close("-# kept it", accent=discord.Colour.dark_grey().value)
        await interaction.response.edit_message(view=self)


class RRListView(OwnedLayoutView):
    """Paginated overview of this server's reaction roles, with a picker that opens the editor."""

    def __init__(self, cog: ReactionRoles, owner: discord.Member):
        super().__init__(owner)
        self.cog = cog
        # rrs has no guild column, so scope by whether the channel lives in this server
        guild = owner.guild
        self.rrs = sorted(
            (
                rr
                for rr in cog.rrs.values()
                if guild.get_channel_or_thread(rr.channel_id)
            ),
            key=lambda rr: rr.id,
        )
        self.page = 0
        self.render()

    @property
    def page_count(self) -> int:
        return max(1, -(-len(self.rrs) // LIST_PAGE_SIZE))

    def entry(self, rr: ReactionRole) -> str:
        emojis = " ".join(list(rr.pairs)[:10])
        rules = [f"limit {rr.max_sel}"] if rr.max_sel != NO_LIMIT else []
        if rr.req_role_id:
            rules.append(f"needs <@&{rr.req_role_id}>")
        if rr.req_time:
            rules.append(f"{format_duration(rr.req_time)} in server")
        extra = f"\n-# {' · '.join(rules)}" if rules else ""
        return f"**#{rr.id}** · <#{rr.channel_id}> · [message]({rr.jump_url(self.owner.guild.id)})\n{emojis}{extra}"

    def render(self) -> None:
        self.clear_items()
        start = self.page * LIST_PAGE_SIZE
        shown = self.rrs[start : start + LIST_PAGE_SIZE]

        container = ui.Container(accent_colour=self.cog.bot.DEFAULT_EMBED_COLOR)
        container.add_item(
            ui.TextDisplay(
                f"## Reaction Roles\n-# {len(self.rrs)} message{'s' * (len(self.rrs) != 1)} · page {self.page + 1}/{self.page_count}"
            )
        )
        container.add_item(ui.Separator())
        if not shown:
            container.add_item(ui.TextDisplay("-# none yet, make one with `!addrr`"))
        else:
            container.add_item(
                ui.TextDisplay("\n\n".join(self.entry(rr) for rr in shown))
            )
            container.add_item(ui.Separator())
            picker = ui.Select(
                placeholder="Edit one…",
                options=[self.option(rr) for rr in shown],
            )
            picker.callback = self.open_editor
            container.add_item(ui.ActionRow(picker))

        if self.page_count > 1:
            container.add_item(
                ui.ActionRow(
                    button(
                        "Back",
                        self.prev_page,
                        style=ButtonStyle.blurple,
                        disabled=self.page == 0,
                    ),
                    button(
                        "Next",
                        self.next_page,
                        style=ButtonStyle.blurple,
                        disabled=self.page + 1 >= self.page_count,
                    ),
                )
            )
        self.add_item(container)

    def option(self, rr: ReactionRole) -> discord.SelectOption:
        channel = self.cog.bot.get_channel(rr.channel_id)
        guild = self.owner.guild
        role_names = [r.name for r in map(guild.get_role, rr.pairs.values()) if r]
        return discord.SelectOption(
            label=f"#{rr.id} in #{channel.name if channel else 'deleted-channel'}",
            description=shorten(", ".join(role_names) or "no roles", 100),
            value=str(rr.id),
        )

    async def open_editor(self, interaction: discord.Interaction):
        picked = int(interaction.data["values"][0])
        rr = next(rr for rr in self.rrs if rr.id == picked)
        editor = RREditor(self.cog, self.owner, rr)
        await interaction.response.send_message(
            view=editor, allowed_mentions=discord.AllowedMentions.none()
        )
        editor.message = await interaction.original_response()

    async def turn(self, interaction: discord.Interaction, step: int):
        self.page = min(max(self.page + step, 0), self.page_count - 1)
        self.render()
        await interaction.response.edit_message(
            view=self, allowed_mentions=discord.AllowedMentions.none()
        )

    async def prev_page(self, interaction: discord.Interaction):
        await self.turn(interaction, -1)

    async def next_page(self, interaction: discord.Interaction):
        await self.turn(interaction, 1)


# -------------------------------------------------------------------- cog


class ReactionRoles(AdminCog, name="Reaction Roles"):
    """Reaction roles (admin only)."""

    def __init__(self, bot: LunaBot):
        self.bot = bot
        self.rrs: dict[int, ReactionRole] = {}
        # reactions the bot itself took off (failed checks, swaps); their remove
        # event must not strip a role the member got some other way
        self.undone: set[tuple[int, int, str]] = set()

    async def cog_load(self):
        await self.bot.db.execute("""
            CREATE TABLE IF NOT EXISTS rr_selections (
                user_id BIGINT NOT NULL,
                channel_id BIGINT NOT NULL,
                message_id BIGINT NOT NULL,
                role_id BIGINT NOT NULL,
                PRIMARY KEY (user_id, channel_id, message_id, role_id)
            )
        """)
        rows = await self.bot.db.fetch("SELECT * FROM rrs")
        self.rrs = {row["message_id"]: ReactionRole.from_row(row) for row in rows}

    def find(self, text: str) -> ReactionRole | None:
        """Look up an rr by message link, message ID, or rr #id.

        Only the last word counts, so the old `!removerr #channel <id>` form still works.
        """
        words = text.split()
        if not words:
            return None
        word = words[-1].lstrip("#")
        if link := MESSAGE_LINK_RE.search(word):
            return self.rrs.get(int(link[2]))
        if not word.isdigit():
            return None
        number = int(word)
        if number in self.rrs:
            return self.rrs[number]
        return next((rr for rr in self.rrs.values() if rr.id == number), None)

    # ---- commands

    @commands.hybrid_command(aliases=["createrr"])
    @app_commands.default_permissions()
    async def addrr(
        self, ctx: commands.Context, channel: discord.TextChannel | None = None
    ):
        """Set up reaction roles on a new or existing message."""
        editor = RREditor(
            self, ctx.author, ReactionRole(), channel=channel or ctx.channel
        )
        editor.message = await ctx.send(
            view=editor, allowed_mentions=discord.AllowedMentions.none()
        )

    @commands.hybrid_command()
    @app_commands.default_permissions()
    @app_commands.describe(
        message="Message link, message ID, or rr number from !rrlist"
    )
    async def editrr(self, ctx: commands.Context, *, message: str):
        """Change the roles or rules of a reaction role message."""
        rr = self.find(message)
        if rr is None:
            return await ctx.send(
                "That message doesn't have reaction roles. See `!rrlist`."
            )
        editor = RREditor(self, ctx.author, rr)
        editor.message = await ctx.send(
            view=editor, allowed_mentions=discord.AllowedMentions.none()
        )

    @commands.hybrid_command(aliases=["delrr"])
    @app_commands.default_permissions()
    @app_commands.describe(
        message="Message link, message ID, or rr number from !rrlist"
    )
    async def removerr(self, ctx: commands.Context, *, message: str):
        """Remove reaction roles from a message (optionally deleting it)."""
        rr = self.find(message)
        if rr is None:
            return await ctx.send(
                "That message doesn't have reaction roles. See `!rrlist`."
            )
        view = RemoveView(self, ctx.author, rr)
        view.message = await ctx.send(
            view=view, allowed_mentions=discord.AllowedMentions.none()
        )

    @commands.hybrid_command(aliases=["rrs", "listrr"])
    @app_commands.default_permissions()
    async def rrlist(self, ctx: commands.Context):
        """List this server's reaction role messages."""
        view = RRListView(self, ctx.author)
        view.message = await ctx.send(
            view=view, allowed_mentions=discord.AllowedMentions.none()
        )

    # ---- persistence

    async def save(self, editor: RREditor) -> discord.Message:
        """Write the editor's state to Discord and the DB. Raises SaveError for fixable problems."""
        rr = editor.rr
        if editor.editing:
            message = await self.fetch_rr_message(rr)
            posted = False
        elif editor.existing:
            message, posted = editor.existing, False
            if message.id in self.rrs:
                raise SaveError("that message got reaction roles in the meantime")
        else:
            embed = self.bot.get_embed(editor.embed_name) if editor.embed_name else None
            try:
                message = await editor.channel.send(editor.text, embed=embed)
            except discord.HTTPException as e:
                raise SaveError(f"couldn't post in {editor.channel.mention} ({e.text})")
            posted = True

        old_keys = {emoji_key(e): e for e in editor.original_pairs}
        new_keys = {emoji_key(e) for e in rr.pairs}
        for emoji in rr.pairs:
            if emoji_key(emoji) in old_keys:
                continue
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException:
                if posted:
                    await message.delete()
                raise SaveError(
                    f"couldn't react with {emoji}, is it a real emoji I can use?"
                )
        for key, emoji in old_keys.items():
            if key not in new_keys:
                with suppress(discord.HTTPException):
                    await message.clear_reaction(emoji)

        rr.channel_id, rr.message_id = message.channel.id, message.id
        values = (
            json.dumps(rr.pairs),
            rr.max_sel,
            rr.req_role_id,
            rr.no_role_msg,
            rr.req_time,
            rr.no_time_msg,
        )
        if editor.editing:
            query = """UPDATE rrs
                       SET map = $2, max_sel = $3, req_role_id = $4,
                           no_role_msg = $5, req_time = $6, no_time_msg = $7
                       WHERE id = $1
                    """
            await self.bot.db.execute(query, rr.id, *values)
            dropped = set(editor.original_pairs.values()) - set(rr.pairs.values())
            if dropped:  # those picks shouldn't count toward the limit anymore
                query = "DELETE FROM rr_selections WHERE message_id = $1 AND role_id = ANY($2)"
                await self.bot.db.execute(query, rr.message_id, list(dropped))
            self.rrs[rr.message_id] = rr.copy()
        else:
            query = """INSERT INTO rrs (channel_id, message_id, map, max_sel,
                                        req_role_id, no_role_msg, req_time, no_time_msg)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                       RETURNING id
                    """
            rr_id = await self.bot.db.fetchval(
                query, rr.channel_id, rr.message_id, *values
            )
            self.rrs[rr.message_id] = replace(rr.copy(), id=rr_id)
        return message

    async def fetch_rr_message(self, rr: ReactionRole) -> discord.Message:
        channel = self.bot.get_channel(rr.channel_id)
        try:
            return await channel.fetch_message(rr.message_id)
        except (AttributeError, discord.HTTPException):
            raise SaveError(
                "the original message is gone, remove this one with `!removerr`"
            )

    async def remove(self, rr: ReactionRole, *, delete_message: bool) -> None:
        await self.bot.db.execute("DELETE FROM rrs WHERE id = $1", rr.id)
        query = "DELETE FROM rr_selections WHERE channel_id = $1 AND message_id = $2"
        await self.bot.db.execute(query, rr.channel_id, rr.message_id)
        self.rrs.pop(rr.message_id, None)

        message = self.bot.get_partial_messageable(rr.channel_id).get_partial_message(
            rr.message_id
        )
        with suppress(discord.HTTPException):
            if delete_message:
                await message.delete()
            else:  # leftover reactions would look like they still do something
                for emoji in rr.pairs:
                    await message.clear_reaction(emoji)

    # ---- reaction handling

    async def undo_reaction(
        self, channel_id: int, message_id: int, user_id: int, emoji
    ) -> None:
        """Take a member's reaction off without the remove listener touching their roles."""
        key = (message_id, user_id, emoji_key(emoji))
        self.undone.add(key)
        message = self.bot.get_partial_messageable(channel_id).get_partial_message(
            message_id
        )
        try:
            await message.remove_reaction(emoji, discord.Object(user_id))
        except discord.HTTPException:
            self.undone.discard(key)

    async def dm(self, member: discord.Member, text: str | None) -> None:
        if text:
            with suppress(discord.HTTPException):
                await member.send(text)

    async def meets_requirements(
        self, rr: ReactionRole, member: discord.Member
    ) -> bool:
        """Check the rr's role/time rules, DMing the member the deny message if they fail."""
        if rr.req_role_id and member.get_role(rr.req_role_id) is None:
            await self.dm(member, rr.no_role_msg)
            return False

        if rr.req_time:
            if member.joined_at is None:
                return False
            allowed_at = member.joined_at + datetime.timedelta(seconds=rr.req_time)
            if discord.utils.utcnow() < allowed_at:
                if rr.no_time_msg:
                    countdown = discord.utils.format_dt(allowed_at, "R")
                    await self.dm(member, rr.no_time_msg.replace("{time}", countdown))
                return False
        return True

    async def picked_roles(self, rr: ReactionRole, user_id: int) -> set[int]:
        query = (
            "SELECT role_id FROM rr_selections WHERE user_id = $1 AND message_id = $2"
        )
        rows = await self.bot.db.fetch(query, user_id, rr.message_id)
        return {row["role_id"] for row in rows}

    async def drop_pick(
        self, rr: ReactionRole, member: discord.Member, role_id: int
    ) -> None:
        """Undo an earlier pick: role, reaction and selection row (used for limit-1 swaps)."""
        if role := member.get_role(role_id):
            await member.remove_roles(role, reason="Reaction role swap")
        query = "DELETE FROM rr_selections WHERE user_id = $1 AND message_id = $2 AND role_id = $3"
        await self.bot.db.execute(query, member.id, rr.message_id, role_id)
        if emoji := rr.emoji_for(role_id):
            await self.undo_reaction(rr.channel_id, rr.message_id, member.id, emoji)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        rr = self.rrs.get(payload.message_id)
        member = payload.member
        if rr is None or member is None or member.bot:
            return

        def undo():
            return self.undo_reaction(
                payload.channel_id, payload.message_id, member.id, payload.emoji
            )

        role_id = rr.role_for(payload.emoji)
        role = member.guild.get_role(role_id) if role_id else None
        if role is None:  # not one of ours, or the role was deleted
            return await undo()
        if not await self.meets_requirements(rr, member):
            return await undo()

        if rr.max_sel != NO_LIMIT:
            others = await self.picked_roles(rr, member.id) - {role.id}
            if len(others) >= rr.max_sel:
                if rr.max_sel != 1:
                    return await undo()
                for old_role_id in others:
                    await self.drop_pick(rr, member, old_role_id)

        await member.add_roles(role, reason="Reaction role")
        query = """INSERT INTO rr_selections (user_id, channel_id, message_id, role_id)
                   VALUES ($1, $2, $3, $4)
                   ON CONFLICT DO NOTHING
                """
        await self.bot.db.execute(
            query, member.id, payload.channel_id, payload.message_id, role.id
        )

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        rr = self.rrs.get(payload.message_id)
        if rr is None:
            return
        key = (payload.message_id, payload.user_id, emoji_key(payload.emoji))
        if key in self.undone:
            self.undone.discard(key)
            return
        role_id = rr.role_for(payload.emoji)
        if role_id is None:
            return

        # clear the pick even if they've left, so it doesn't count against them on rejoin
        query = "DELETE FROM rr_selections WHERE user_id = $1 AND message_id = $2 AND role_id = $3"
        await self.bot.db.execute(query, payload.user_id, payload.message_id, role_id)

        guild = self.bot.get_guild(payload.guild_id)
        member = guild.get_member(payload.user_id) if guild else None
        role = member.get_role(role_id) if member else None
        if role is not None:
            await member.remove_roles(role, reason="Reaction role")


async def setup(bot: LunaBot):
    await bot.add_cog(ReactionRoles(bot))
