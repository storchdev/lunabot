# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at http://mozilla.org/MPL/2.0/.
#
# Modified version of the PaginatedHelpCommand and helper classes, from RoboDanny, source/credits:
# https://github.com/Rapptz/RoboDanny/blob/rewrite/cogs/meta.py

import itertools
from typing import Any, Optional, Union, TYPE_CHECKING

import discord
from discord.ext import commands, menus
from discord.ext.commands import Context

from cogs.utils import RoboPages

if TYPE_CHECKING:
    from bot import LunaBot


class GroupHelpPageSource(menus.ListPageSource):
    def __init__(
        self,
        group: Union[commands.Group, commands.Cog],
        entries: list[commands.Command],
        *,
        prefix: str,
    ):
        super().__init__(entries=entries, per_page=6)
        self.group: Union[commands.Group, commands.Cog] = group
        self.prefix: str = prefix
        self.title: str = f"{self.group.qualified_name} Commands"
        self.description: str = self.group.description

    async def format_page(self, menu: RoboPages, commands: list[commands.Command]):
        embed = discord.Embed(
            title=self.title, description=self.description, colour=0xCAB7FF
        )

        for command in commands:
            signature = f"{command.qualified_name} {command.signature}"
            embed.add_field(
                name=signature,
                value=command.short_doc or "No help given...",
                inline=False,
            )

        maximum = self.get_max_pages()
        if maximum > 1:
            embed.set_author(
                name=f"Page {menu.current_page + 1}/{maximum} ({len(self.entries)} commands)"
            )

        embed.set_footer(
            text=f'Use "{self.prefix}help command" for more info on a command.'
        )
        return embed


class HelpSelectMenu(discord.ui.Select["HelpMenu"]):
    def __init__(
        self,
        entries: dict[commands.Cog, list[commands.Command]],
        bot: "LunaBot",
        number: int = 0,
    ):
        if number == 0:
            placeholder = "Select a category..."
        else:
            placeholder = "more categories..."

        super().__init__(
            placeholder=placeholder,
            min_values=1,
            max_values=1,
            # row=0,
        )
        self.commands: dict[commands.Cog, list[commands.Command]] = entries
        self.bot = bot
        self.number = number
        self.__fill_options()

    def __fill_options(self) -> None:
        if self.number == 0:
            self.add_option(
                label="Index",
                emoji="\N{WAVING HAND SIGN}",
                value="__index",
                description="The help page showing how to use the bot.",
            )
        for cog, cmds in self.commands.items():
            if not cmds:
                continue
            description = cog.description.split("\n", 1)[0][:100] or None
            emoji = getattr(cog, "display_emoji", None)
            self.add_option(
                label=cog.qualified_name,
                value=cog.qualified_name,
                description=description,
                emoji=emoji,
            )

    async def callback(self, interaction: discord.Interaction):
        assert self.view is not None
        value = self.values[0]
        if value == "__index":
            base_embed = self.bot.get_embed("help")
            await self.view.rebind(FrontPageSource(base_embed), interaction)
        else:
            cog = self.bot.get_cog(value)
            if cog is None:
                await interaction.response.send_message(
                    "Somehow this category does not exist?", ephemeral=True
                )
                return

            commands = self.commands[cog]
            if not commands:
                await interaction.response.send_message(
                    "This category has no commands for you", ephemeral=True
                )
                return

            source = GroupHelpPageSource(
                cog, commands, prefix=self.view.ctx.clean_prefix
            )
            await self.view.rebind(source, interaction)


class FrontPageSource(menus.PageSource):
    def __init__(self, base_embed: discord.Embed | None):
        self.base_embed = base_embed
        super().__init__()

    def is_paginating(self) -> bool:
        # This forces the buttons to appear even in the front page
        return True

    def get_max_pages(self) -> Optional[int]:
        # There's only one actual page in the front page
        # However we need at least 2 to show all the buttons
        return 2

    async def get_page(self, page_number: int) -> Any:
        # The front page is a dummy
        self.index = page_number
        return self

    def format_page(self, menu, page: Any):
        if self.base_embed is None:
            embed = discord.Embed(title="Placeholder Help Embed")
        else:
            embed = self.base_embed.copy()

        if self.index == 1:
            entries = (
                ("<argument>", "This means the argument is __**required**__."),
                ("[argument]", "This means the argument is __**optional**__."),
                ("[A|B]", "This means that it can be __**either A or B**__."),
                (
                    "[argument...]",
                    "This means you can have multiple arguments.\n"
                    "Now that you know the basics, it should be noted that...\n"
                    "__**You do not type in the brackets!**__",
                ),
            )

            embed.add_field(
                name="How do I use this bot?",
                value="Reading the bot signature is pretty simple.",
            )

            for name, value in entries:
                embed.add_field(name=name, value=value, inline=False)

        return embed


class HelpMenu(RoboPages):
    def __init__(self, source: menus.PageSource, ctx: Context):
        super().__init__(source, ctx=ctx, compact=True)

    def add_categories(
        self, commands: dict[commands.Cog, list[commands.Command]]
    ) -> None:
        self.clear_items()

        # Break commands into chunks of 25
        chunks = []
        chunk = {}
        i = 0
        for cog, cmds in commands.items():
            if i == 24:
                chunks.append(chunk)
                chunk = {}
                i = 0
            chunk[cog] = cmds
            i += 1

        if chunk:
            chunks.append(chunk)

        print(chunks)

        for i, chunk in enumerate(chunks):
            self.add_item(HelpSelectMenu(chunk, self.ctx.bot, i))

        # self.add_item(HelpSelectMenu(commands, self.ctx.bot))
        self.fill_items()

    async def rebind(
        self, source: menus.PageSource, interaction: discord.Interaction
    ) -> None:
        self.source = source
        self.current_page = 0

        await self.source._prepare_once()
        page = await self.source.get_page(0)
        kwargs = await self._get_kwargs_from_page(page)
        self._update_labels(0)
        await interaction.response.edit_message(**kwargs, view=self)


class PaginatedHelpCommand(commands.HelpCommand):
    context: Context

    def __init__(self):
        super().__init__(
            command_attrs={
                "cooldown": commands.CooldownMapping.from_cooldown(
                    1, 3.0, commands.BucketType.member
                ),
                "help": "Shows help about the bot, a command, or a category",
            }
        )

    async def command_callback(self, ctx: Context, /, *, command: Optional[str] = None):
        # `!help search [limit] <query>` -> `!searchcmds [limit] <query>`
        if command is not None:
            first, _, rest = command.strip().partition(" ")
            search_cmd = ctx.bot.get_command("searchcmds")
            if first.lower() == "search" and search_cmd is not None:
                rest = rest.strip()
                limit = 25
                head, _, tail = rest.partition(" ")
                if head.isdigit() and tail.strip():
                    limit, rest = int(head), tail.strip()
                if not rest:
                    return await ctx.send(
                        f"Usage: `{ctx.clean_prefix}help search [limit] <query>`"
                    )
                return await ctx.invoke(search_cmd, limit=limit, query=rest)
        return await super().command_callback(ctx, command=command)

    async def on_help_command_error(self, ctx: Context, error: commands.CommandError):
        if isinstance(error, commands.CommandInvokeError):
            # Ignore missing permission errors
            if (
                isinstance(error.original, discord.HTTPException)
                and error.original.code == 50013
            ):
                return

            await ctx.send(str(error.original))

    def get_command_signature(self, command: commands.Command) -> str:
        parent = command.full_parent_name
        if len(command.aliases) > 0:
            aliases = "|".join(command.aliases)
            fmt = f"[{command.name}|{aliases}]"
            if parent:
                fmt = f"{parent} {fmt}"
            alias = fmt
        else:
            alias = command.name if not parent else f"{parent} {command.name}"
        return f"{alias} {command.signature}"

    async def send_bot_help(self, mapping):
        bot = self.context.bot

        def key(command) -> str:
            cog = command.cog
            return cog.qualified_name if cog else "\U0010ffff"

        entries: list[commands.Command] = await self.filter_commands(
            bot.commands, sort=True, key=key
        )

        all_commands: dict[commands.Cog, list[commands.Command]] = {}
        for name, children in itertools.groupby(entries, key=key):
            if name == "\U0010ffff":
                continue

            cog = bot.get_cog(name)
            assert cog is not None
            all_commands[cog] = sorted(children, key=lambda c: c.qualified_name)

        base_embed = self.context.bot.get_embed("help")
        menu = HelpMenu(FrontPageSource(base_embed), ctx=self.context)
        menu.add_categories(all_commands)
        await menu.start()

    async def send_cog_help(self, cog):
        entries = await self.filter_commands(cog.get_commands(), sort=True)
        menu = HelpMenu(
            GroupHelpPageSource(cog, entries, prefix=self.context.clean_prefix),
            ctx=self.context,
        )
        await menu.start()

    def common_command_formatting(self, embed_like, command):
        embed_like.title = self.get_command_signature(command)
        if command.description:
            embed_like.description = f"{command.description}\n\n{command.help}"
        else:
            embed_like.description = command.help or "No help found..."

    async def send_command_help(self, command):
        # No pagination necessary for a single command.
        embed = discord.Embed(colour=0xCAB7FF)
        self.common_command_formatting(embed, command)
        await self.context.send(embed=embed)

    async def send_group_help(self, group):
        subcommands = group.commands
        if len(subcommands) == 0:
            return await self.send_command_help(group)

        entries = await self.filter_commands(subcommands, sort=True)
        if len(entries) == 0:
            return await self.send_command_help(group)

        source = GroupHelpPageSource(group, entries, prefix=self.context.clean_prefix)
        self.common_command_formatting(source, group)
        menu = HelpMenu(source, ctx=self.context)
        await menu.start()


async def setup(bot):
    bot.help_command = PaginatedHelpCommand()
