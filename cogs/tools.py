import asyncio
import csv
import importlib
import json
from datetime import timedelta
from io import BytesIO, StringIO
from pkgutil import iter_modules
from typing import TYPE_CHECKING, List, Literal, Optional, Union

import aiohttp
import discord
from discord import ui
from discord.ext import commands
from discord.utils import escape_markdown
from fuzzy_rust import extract_bests
from prettytable import PrettyTable, TableStyle
from rapidfuzz import fuzz

from .utils import ConfirmView, EmbedEditor, SimplePages, View

if TYPE_CHECKING:
    from bot import LunaBot


class JumpModal(ui.Modal):
    index = discord.ui.TextInput(label="Index")

    def __init__(self, view):
        super().__init__(title="Jump to index")
        self.view = view

    async def on_submit(self, interaction):
        try:
            index = int(self.index.value)
        except ValueError:
            return await interaction.response.send_message(
                "Invalid index", ephemeral=True
            )
        if index < 0 or index >= len(self.view.roles):
            return await interaction.response.send_message(
                f"Index out of range; Please enter a number between 0 and {len(self.view.roles) - 1}",
                ephemeral=True,
            )

        self.view.index = index
        self.view.role = self.view.roles[index]
        await self.view.update_message(interaction)


class CleanRoleView(View):
    def __init__(self, ctx, roles: List[discord.Role]):
        super().__init__(bot=ctx.bot, owner=ctx.author)
        self.ctx = ctx
        self.roles = sorted(
            filter(lambda r: r.is_assignable(), roles), key=lambda r: r.position
        )
        self.index = 0
        self.role = self.roles[self.index]

    def get_embed(self):
        embed = discord.Embed(
            title=self.role.name,
        )
        embed.add_field(name="Index", value=self.index)
        embed.add_field(name="Members", value=len(self.role.members), inline=False)
        embed.add_field(
            name="Created at", value=discord.utils.format_dt(self.role.created_at, "R")
        )
        return embed

    async def update_message(self, interaction=None):
        embed = self.get_embed()
        if interaction:
            await interaction.response.edit_message(embed=embed)
        else:
            await self.message.edit(embed=embed)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        if self.index == 0:
            return await interaction.response.defer()
        self.index -= 1
        self.role = self.roles[self.index]
        await self.update_message(interaction)

    @discord.ui.button(label="Next")
    async def next(self, interaction, button):
        if self.index == len(self.roles) - 1:
            return await interaction.response.defer()
        self.index += 1
        self.role = self.roles[self.index]
        await self.update_message(interaction)

    @discord.ui.button(label="Jump")
    async def jump(self, interaction, button):
        await interaction.response.send_modal(JumpModal(self))

    @discord.ui.button(label="View members", row=1)
    async def view_members(self, interaction, button):
        members = ""
        for member in self.role.members:
            if len(members + member.mention + "\n") > 2000:
                break
            members += member.mention + "\n"

        await interaction.response.send_message(members, ephemeral=True)

    @discord.ui.button(label="Accidental delete prevention", row=2, disabled=True)
    async def _(self, interaction, button):
        pass

    @discord.ui.button(label="Accidental delete prevention", row=3, disabled=True)
    async def __(self, interaction, button):
        pass

    @discord.ui.button(label="Delete", row=4, style=discord.ButtonStyle.danger)
    async def delete(self, interaction, button):
        if len(self.role.members) > 10:
            confirmview = ConfirmView(self.ctx)
            await interaction.response.send_message(
                "Are you sure you want to delete this role?", view=confirmview
            )
            await confirmview.wait()
            if confirmview.choice is True:
                self.roles.remove(self.role)
                self.role = self.roles[self.index]
                await confirmview.final_interaction.response.defer()
                await self.role.delete()
                await self.update_message()
            else:
                await confirmview.final_interaction.response.edit_message(
                    content="Cancelled", view=None
                )
        else:
            await interaction.response.defer()
            await self.role.delete()
            self.roles.remove(self.role)
            self.role = self.roles[self.index]
            await self.update_message()


class DTStyleButton(discord.ui.Button):
    def __init__(self, label):
        super().__init__(label=label)

    async def callback(self, interaction: discord.Interaction):
        md = self.view.mds[int(self.label) - 1]
        await interaction.response.edit_message(content=md, view=None)
        self.view.stop()


class DTStyleChooser(View):
    def __init__(self, ctx, mds):
        super().__init__(bot=ctx.bot, owner=ctx.author)
        self.mds = mds

        for i in range(len(mds)):
            self.add_item(DTStyleButton(str(i + 1)))


class StickerFlags(commands.FlagConverter):
    name: str
    description: str
    emoji: str
    url: str


class Tools(commands.Cog, description="storchs tools"):
    """Admin utils."""

    def __init__(self, bot):
        self.bot: "LunaBot" = bot

    async def cog_check(self, ctx):
        return (
            ctx.author.guild_permissions.administrator
            or ctx.author.id == self.bot.owner_id
        )

    async def reload_cog(self, cog, info):
        try:
            await self.bot.reload_extension("cogs." + cog)
            info.append(f"Reloaded cog `{cog}`")
        except commands.ExtensionNotLoaded:
            await self.bot.load_extension("cogs." + cog)
            info.append(f"Loaded cog `{cog}`")
        except Exception:
            info.append(f"Error when reloading cog `{cog}`")

    async def reload_module(self, mname, info):
        try:
            module = __import__("cogs." + mname)
            importlib.reload(module)
            info.append(f"Reloaded module `{mname}`")
        except Exception:
            info.append(f"Error when reloading module `{module}`")

    @commands.command()
    async def sql(
        self,
        ctx,
        fmt: Optional[Literal["md", "csv", "txt"]] = None,
        *,
        query: str,
    ):
        """Run a SQL query. SELECT results can be formatted as md, csv or txt."""
        if not query.lower().startswith("select"):
            try:
                await self.bot.db.execute(query)
            except Exception as e:
                await ctx.send(f"Error: {e}")
                return

            await ctx.send("Done!")
            return

        try:
            rows = await self.bot.db.fetch(query)
        except Exception as e:
            await ctx.send(f"Error: {e}")
            return
        if not rows:
            await ctx.send("No results.")
            return

        if fmt == "csv":
            buf = StringIO()
            writer = csv.writer(buf)
            writer.writerow(rows[0].keys())
            for row in rows:
                writer.writerow(dict(row).values())
            buf.seek(0)
            await ctx.send(file=discord.File(buf, filename="query.csv"))
            return

        field_names = list(rows[0].keys())

        if fmt is None:
            table_rows = [list(dict(row).values()) for row in rows]
            await self.bot.send_table(ctx, table_rows, field_names=field_names)
            return

        table = PrettyTable()
        table.field_names = field_names
        for row in rows:
            table.add_row(list(dict(row).values()))
        table.max_width = 80
        table.align = "l"

        if fmt == "md":
            table.set_style(TableStyle.MARKDOWN)
            buf = StringIO(table.get_string())
            await ctx.send(file=discord.File(buf, filename="query.md"))
            return

        table.set_style(TableStyle.SINGLE_BORDER)
        table_str = table.get_string()
        buf = StringIO(table_str)
        await ctx.send(file=discord.File(buf, filename="query.txt"))

    @commands.command()
    async def buildembed(self, ctx):
        """Build an embed with the embed editor."""
        view = EmbedEditor(self.bot, ctx.author, timeout=None)
        view.message = await ctx.send(
            "Please hit the **Submit** button when you're ready!", view=view
        )
        await view.wait()
        if view.cancelled:
            return
        await ctx.send(embed=view.current_embed)
        await view.message.delete()

    # @commands.command()
    # async def r(self, ctx):
    #     with open('cogs/settings.json') as f:
    #         settings = json.load(f)
    #     modules = settings['active_modules']
    #     cogs = settings['active_cogs']
    #     info = []
    #     for mname in modules:
    #         await self.reload_module(mname, info)
    #     for cog in cogs:
    #         await self.reload_cog(cog, info)

    #     await ctx.send('\n'.join(info))

    @commands.command()
    async def r(self, ctx: commands.Context, *cogs):
        """really lazy reload with fuzzy find + jsk"""
        cog_names = []
        for lazycog in cogs:
            max_ratio = 0
            best_cog = None
            for cog in [m.name for m in iter_modules(["cogs"])]:
                ratio = fuzz.ratio(cog, lazycog)
                if ratio > max_ratio:
                    max_ratio = ratio
                    best_cog = cog
            cog_names.append("cogs." + best_cog)

        await ctx.invoke(self.bot.get_command("jsk reload"), cog_names)

    @commands.command()
    async def rm(self, ctx, *modules):
        """Reload Python modules (e.g. utils) without restarting."""
        info = []
        for mname in modules:
            await self.reload_module(mname, info)
        await ctx.send("\n".join(info))

    @commands.command()
    async def grabembed(self, ctx, url):
        """Get the JSON of the first embed in a message link."""
        tokens = url.split("/")
        channel_id = int(tokens[5])
        message_id = int(tokens[6])
        channel = self.bot.get_channel(channel_id)
        message = await channel.fetch_message(message_id)
        embed = message.embeds[0].to_dict()

        # if 'footer' in embed:
        # embed.pop('footer')

        data = json.dumps(embed, indent=4)
        await ctx.send(f"```json\n{data}```")

    @commands.command()
    async def grabbuttonemoji(self, ctx, url):
        """Get the emoji of the first button in a message link."""
        tokens = url.split("/")
        channel_id = int(tokens[5])
        message_id = int(tokens[6])
        channel = self.bot.get_channel(channel_id)
        message = await channel.fetch_message(message_id)
        view = ui.View.from_message(message)
        await ctx.send(escape_markdown(str(view.children[0].emoji)))

    @commands.command(aliases=["delmessage", "delmsg", "delmessages"])
    async def delmsgs(self, ctx, urls):
        """Delete messages by link (space-separated)."""
        for url in urls.split():
            tokens = url.split("/")
            channel_id = int(tokens[-2])
            message_id = int(tokens[-1])
            channel = self.bot.get_channel(channel_id)
            message = await channel.fetch_message(message_id)
            await message.delete()
        await ctx.message.delete()

    @commands.command()
    async def setrolecolor(
        self, ctx, role: discord.Role, hex1: str, hex2: str | None = None
    ):
        """Set a role's color, or a gradient with two hex codes."""
        v1 = None
        v2 = None
        try:
            v1 = int(hex1.lstrip("#"), base=16)
            if hex2 is not None:
                v2 = int(hex2.lstrip("#"), base=16)
        except ValueError:
            return await ctx.send("Invalid hex code.")

        if not 0 <= v1 <= 0xFFFFFF:
            return await ctx.send("Invalid hex code.")

        if v2 is not None and not 0 <= v2 <= 0xFFFFFF:
            return await ctx.send("Invalid hex code.")

        if v2 is None:
            await role.edit(colour=discord.Colour(v1))
        else:
            await role.edit(
                colour=discord.Colour(v1), secondary_colour=discord.Colour(v2)
            )

        embed = discord.Embed(
            description=f"Successfully set the color for {role.mention}",
            color=self.bot.DEFAULT_EMBED_COLOR,
        )
        await ctx.send(embed=embed)

    @commands.command()
    async def setroleicon(self, ctx, role: discord.Role, url_or_emoji: str):
        """Set a role's icon from an emoji or image URL."""
        kind = None
        try:
            ec = commands.EmojiConverter()
            em = await ec.convert(ctx, url_or_emoji)
            kind = "emoji"
        except commands.BadArgument:
            async with aiohttp.ClientSession() as session:
                async with session.get(url_or_emoji) as resp:
                    if resp.status != 200:
                        return await ctx.send("Not a valid URL or emoji.")
                    data = await resp.read()
                    kind = "url"

        if kind == "emoji":
            await role.edit(display_icon=str(em))
        else:
            await role.edit(display_icon=data)

        await ctx.send("Role icon set.")

    @commands.command()
    async def addsticker(self, ctx, *, flags: StickerFlags):
        """Add a sticker to the server from an image URL."""
        async with aiohttp.ClientSession() as session:
            async with session.get(flags.url) as resp:
                if resp.status != 200:
                    return await ctx.send("Failed to fetch image.")
                data = await resp.read()

        buf = BytesIO(data)
        buf.seek(0)
        file = discord.File(buf, filename="sticker.png")

        sticker = await ctx.guild.create_sticker(
            name=flags.name, description=flags.description, emoji=flags.emoji, file=file
        )

        await ctx.send(f"Sticker `{sticker.name}` created.")

    @commands.command()
    async def grabtimestamp(self, ctx, obj: Union[discord.Message]):
        """Get a message's creation time as a Unix timestamp."""
        await ctx.send(obj.created_at.timestamp())

    @commands.command()
    async def sync(
        self,
        ctx: commands.Context,
        guilds: commands.Greedy[discord.Object],
        spec: Optional[Literal["~", "*", "^"]] = None,
    ) -> None:
        """Sync slash commands globally or to this server (~ local, * copy global, ^ clear)."""
        if not guilds:
            if spec == "~":
                synced = await ctx.bot.tree.sync(guild=ctx.guild)
            elif spec == "*":
                ctx.bot.tree.copy_global_to(guild=ctx.guild)
                synced = await ctx.bot.tree.sync(guild=ctx.guild)
            elif spec == "^":
                ctx.bot.tree.clear_commands(guild=ctx.guild)
                await ctx.bot.tree.sync(guild=ctx.guild)
                synced = []
            else:
                synced = await ctx.bot.tree.sync()

            await ctx.send(
                f"Synced {len(synced)} commands {'globally' if spec is None else 'to the current guild.'}"
            )
            return

        ret = 0
        for guild in guilds:
            try:
                await ctx.bot.tree.sync(guild=guild)
            except discord.HTTPException:
                pass
            else:
                ret += 1

        await ctx.send(f"Synced the tree to {ret}/{len(guilds)}.")

    @commands.command()
    async def timethingy(self, ctx, *, datestr=None):
        """Show a date in every Discord timestamp format."""
        if datestr is None:
            dt = discord.utils.utcnow()
        else:
            dt = await ctx.parse_dt(datestr)
            if dt is None:
                await ctx.send("Invalid date string.")
                return

        styles = "tTdDfFR"
        mds = [discord.utils.format_dt(dt, s) for s in styles]
        content = "\n".join(f"**{i}** - {md}" for i, md in enumerate(mds, 1))
        view = DTStyleChooser(ctx, mds)
        view.message = await ctx.send(content, view=view)

    @commands.command()
    async def cleanroles(self, ctx):
        """Find and delete unused roles."""
        roles = ctx.guild.roles
        view = CleanRoleView(ctx, roles)
        view.message = await ctx.send(embed=view.get_embed(), view=view)

    @commands.command()
    async def searchroles(self, ctx, limit: Optional[int] = 25, *, query: str):
        """Search roles by name."""
        names = {}
        for role in ctx.guild.roles:
            names.setdefault(role.name, []).append(role)

        results = await asyncio.to_thread(
            extract_bests, query, list(names.keys()), limit
        )
        if not results:
            await ctx.send("No matches found.", ephemeral=True)
            return

        entries = []
        seen = set()
        for name, _score in results:
            for role in names[name]:
                if role.id in seen:
                    continue
                seen.add(role.id)
                entries.append(f"{role.mention} `{role.id}`")

        view = SimplePages(entries, ctx=ctx)
        await view.start()

    @commands.command(aliases=["searchcommands"])
    async def searchcmds(self, ctx, limit: Optional[int] = 25, *, query: str):
        """Search commands you can use by name."""
        cmds: dict[str, commands.Command] = {}
        for command in self.bot.walk_commands():
            if command.hidden:
                continue
            try:
                if not await command.can_run(ctx):
                    continue
            except commands.CommandError:
                continue
            cmds[command.qualified_name] = command

        if not cmds:
            await ctx.send("No commands found.", ephemeral=True)
            return

        results = await asyncio.to_thread(extract_bests, query, list(cmds.keys()), limit)
        if not results:
            await ctx.send("No matches found.", ephemeral=True)
            return

        entries = []
        for name, _score in results:
            command = cmds[name]
            signature = f"{ctx.clean_prefix}{command.qualified_name} {command.signature}".strip()
            entries.append(f"`{signature}` — {command.short_doc or 'No description'}")

        view = SimplePages(entries, ctx=ctx)
        await view.start()

    @commands.command()
    async def addlf(self, ctx, *, flag: str):
        """Enable a log flag."""
        if flag in self.bot.log_flags:
            return await ctx.send("flag already enabled")

        self.bot.log_flags.append(flag)
        jsonstr = json.dumps(self.bot.log_flags)
        self.bot.vars["log-flags"] = jsonstr
        query = "UPDATE vars SET value = $1 WHERE name = $2"
        await self.bot.db.execute(query, jsonstr, "log-flags")

        await ctx.send(f"Done! Current flags: `{jsonstr}`")

    @commands.command()
    async def removelf(self, ctx, *, flag: str):
        """Disable a log flag."""
        if flag not in self.bot.log_flags:
            return await ctx.send("flag not already enabled")

        self.bot.log_flags.remove(flag)
        jsonstr = json.dumps(self.bot.log_flags)
        self.bot.vars["log-flags"] = jsonstr
        query = "UPDATE vars SET value = $1 WHERE name = $2"
        await self.bot.db.execute(query, jsonstr, "log-flags")

        await ctx.send(f"Done! Current flags: `{jsonstr}`")

    def _find_bonk_task(self, user_id: int, role_id: int):
        for task in self.bot.future_tasks.values():
            if (
                task.action == "remove_role"
                and task.kwargs.get("user_id") == user_id
                and task.kwargs.get("role_id") == role_id
            ):
                return task
        return None

    @commands.command()
    async def bonk(self, ctx, member: discord.Member):
        """Gives a member the bonk role for 2 weeks."""
        role_id = self.bot.vars.get("bonk-role-id")
        if role_id is None:
            return await ctx.send("`bonk-role-id` var is not set.")
        role = ctx.guild.get_role(int(role_id))
        if role is None:
            return await ctx.send("Bonk role not found.")

        until = discord.utils.utcnow() + timedelta(weeks=2)

        existing = self._find_bonk_task(member.id, role.id)
        if existing is not None:
            view = ConfirmView(ctx)
            await ctx.send(
                f"{member.mention} is already bonked until "
                f"{discord.utils.format_dt(existing.dt, 'f')} "
                f"({discord.utils.format_dt(existing.dt, 'R')}). "
                f"Update it to expire {discord.utils.format_dt(until, 'f')} instead?",
                view=view,
            )
            await view.wait()

            if view.choice is None:
                return
            if view.choice is False:
                await view.final_interaction.response.edit_message(
                    content="Cancelled.", view=None
                )
                return

            existing.cancel()
            query = "DELETE FROM future_tasks WHERE id = $1"
            await self.bot.db.execute(query, existing.id)
            self.bot.future_tasks.pop(existing.id, None)
            await view.final_interaction.response.edit_message(
                content="Updating bonk duration...", view=None
            )

        if role not in member.roles:
            await member.add_roles(role, reason=f"bonked by {ctx.author}")

        await self.bot.schedule_future_task(
            "remove_role", until, user_id=member.id, role_id=role.id
        )

        layout = self.bot.get_layout("bonk")
        await layout.send(ctx)

    @commands.command()
    @commands.is_owner()
    async def aedropall(self, ctx):
        """Drop all activity event database tables (asks for confirmation)."""
        tmp = await ctx.send(
            "Are you SURE you want to drop all database tables for ae stuff?"
        )
        try:
            await self.bot.wait_for(
                "message",
                check=lambda m: (
                    m.author == ctx.author and m.content.lower() in ["y", "yes"]
                ),
                timeout=30,
            )
        except asyncio.TimeoutError:
            await tmp.edit(content="Cancelled.")
            return

        query = """DROP TABLE num_redeems;
                   DROP TABLE saved_powerups;
                   DROP TABLE event_stats;
                   DROP TABLE event_log;
                   DROP TABLE powerups;
                   DROP TABLE event_dailies;
                """
        await self.bot.db.execute(query)
        await ctx.send("Dropped all ae tables. You should reload the cog now.")


async def setup(bot):
    await bot.add_cog(Tools(bot))
