import asyncio
import re
from datetime import timedelta
from typing import TYPE_CHECKING

import discord
from discord.ext import commands, tasks

from .utils.checks import admin_only, is_staff_msg

if TYPE_CHECKING:
    from bot import LunaBot

import json

VC_IDS = {
    # main server
    899108709450543115: 1041061422706204802,
    # 1068342105006673972: 1068342105006673977,
    # guild server 1
    1314357693384888451: 1370519328608485417,
    # emote hub
    1004878848262934538: 1004881486991851570,
    # guild hub
    1041468894487003176: 1041472654537932911,
    # guild server 2
    1140171950552002612: 1373443007260524635,
}


# haha funny
class Housekeeping(commands.Cog):
    """Auto-cleanup and voice channel management."""

    def __init__(self, bot):
        self.bot: "LunaBot" = bot

        with open("guild_data.json") as f:
            self.guild_data = json.load(f)

        self.guild_server_ids = [
            int(gid)
            for gid in self.guild_data
            if int(gid) != self.bot.vars.get("main-server-id")
        ]

        self.kick_progress = 0
        self.role_progress = 0

    async def cog_load(self):
        self.edit.start()

    async def cog_unload(self):
        self.edit.cancel()

    @tasks.loop(minutes=15)
    async def edit(self):
        pass
        # for guild_id, channel_id in VC_IDS.items():
        #     guild = self.bot.get_guild(guild_id)
        #     if guild is None:
        #         continue
        #     channel = self.bot.get_channel(channel_id)
        #     count = int(re.search(r'(\d+)', channel.name).group(1))
        #     if count != len(guild.members):
        #         count = len(guild.members)
        #         try:
        #             await channel.edit(name=re.sub(r'\d+', str(count), channel.name))
        #         except discord.Forbidden:
        #             print(f'failed to edit member count in {guild.name}')
        #         await asyncio.sleep(3)

    @edit.before_loop
    async def before_edit(self):
        await asyncio.sleep(600)

    @commands.Cog.listener()
    async def on_message(self, msg: discord.Message):
        if (
            msg.channel.id == self.bot.vars.get("welc-channel-id")
            and "welc" in msg.content.lower()
        ):
            # remove emojis and links

            cleaned = re.sub(
                r"(<a?:\w+:\d+>)|(https:\/\/(?:media\.)?tenor\.com\/\S+)",
                "",
                msg.content,
            )
            if len(cleaned) > 20:
                return

            query = "SELECT message_id FROM welc_messages ORDER BY time DESC LIMIT 1"
            bot_message_id = await self.bot.db.fetchval(query)

            if bot_message_id is None:
                return

            query = "INSERT INTO user_welc_messages (message_id, bot_message_id, channel_id) VALUES ($1, $2, $3)"
            await self.bot.db.execute(query, msg.id, bot_message_id, msg.channel.id)

            # print(f"--- added welc message by {msg.author.name} ---")

        if (
            msg.guild
            and msg.channel.id == self.bot.vars.get("auto-softban-channel-id")
            and not is_staff_msg(self.bot, msg)
        ):
            try:
                await msg.author.send(
                    f"Hi! You have been softbanned in **{msg.guild.name}** on suspicion of your account being hacked. "
                    "Join back here: discord.gg/lunalilac"
                )
                tag = ""
            except discord.Forbidden:
                tag = "I wasn't able to DM them."

            await msg.guild.ban(
                msg.author, reason="auto softbanned due to sending message in channel"
            )
            await msg.guild.unban(msg.author)
            await self.bot.get_var_channel("private").send(
                f"softbanned {msg.author.mention} (username {msg.author.name}), "
                f"account created {discord.utils.format_dt(msg.author.created_at, 'R')}. {tag}"
                "\n"
                f"message they sent: ```{msg.content}```"
            )

        # TODO: delete intros when someone leaves
        # elif msg.channel.id == self.bot.vars.get("intros-channel-id") and "my intro" in msg.content.lower():

    @commands.Cog.listener()
    async def on_member_join(self, member):
        name = member.display_name
        if len(name) > 28:
            name = name[:28]
        await asyncio.sleep(1)
        try:
            await member.edit(nick=f"✿❀﹕{name}﹕")
        except discord.Forbidden:
            self.bot.log(
                f"couldn't set join nick for {member} ({member.id}) in "
                f"{member.guild.name} ({member.guild.id}): missing permissions"
            )

        if member.guild.id == self.bot.GUILD_ID:
            for gid in self.guild_server_ids:
                gguild = self.bot.get_guild(gid)
                if gguild is None:
                    continue
                role = gguild.get_role(
                    self.guild_data[str(gid)]["kick-warning-role-id"]
                )
                gmember = gguild.get_member(member.id)
                if gmember and role in gmember.roles:
                    await gmember.remove_roles(role)
                    self.bot.log(
                        f"removed kick warning role from {member} ({member.id})",
                        "guildstuff",
                    )

        if member.guild.id in self.guild_server_ids:
            # db
            query = "INSERT INTO guild_server_joins (guild_id, user_id, joined_at) VALUES ($1, $2, $3) ON CONFLICT (guild_id, user_id) DO NOTHING"
            await self.bot.db.execute(
                query,
                member.guild.id,
                member.id,
                member.joined_at or discord.utils.utcnow(),
            )

        # all welcs are handled in events.py now

        # elif member.guild.id == self.bot.vars.get("main-server-id"):
        #     # welc
        #     layout = self.bot.get_layout('welc')
        #     ctx = LayoutContext(author=member)
        #     channel = self.bot.get_var_channel('welc')
        #     bot_msg = await layout.send(channel, ctx)

        #     query = """INSERT INTO
        #                  welc_messages (user_id, channel_id, message_id)
        #                VALUES
        #                  ($1, $2, $3)
        #             """
        #     await self.bot.db.execute(query, member.id, bot_msg.channel.id, bot_msg.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        query = """SELECT * FROM welc_messages WHERE user_id = $1"""
        rows = await self.bot.db.fetch(query, member.id)

        for row in rows:
            channel = self.bot.get_channel(row["channel_id"])
            if channel is None:
                continue
            try:
                msg = await channel.fetch_message(row["message_id"])
                await msg.delete()
                await self.bot.get_var_channel("action-log").send(
                    f"Deleted welcome autoresponder for {member.mention} ({member.id})"
                )
            except (discord.HTTPException, discord.Forbidden):
                continue

            # delete user welcs
            query = "SELECT channel_id, message_id FROM user_welc_messages WHERE bot_message_id = $1"
            urows = await self.bot.db.fetch(query, row["message_id"])
            bulk_delete = []

            for urow in urows:
                try:
                    msg = await channel.fetch_message(urow["message_id"])
                except discord.NotFound:
                    continue
                if (
                    discord.utils.utcnow() - msg.created_at
                ).total_seconds() > 7 * 86400:
                    await msg.delete()
                    # print(f"Deleted welc message by {msg.author.name}")
                else:
                    bulk_delete.append(msg)

            if bulk_delete:
                await channel.delete_messages(
                    bulk_delete, reason="welcomed a user who left"
                )
                await self.bot.get_var_channel("action-log").send(
                    f"Bulk deleted {len(bulk_delete)} welc messages"
                )

                # for msg in bulk_delete:
                # print(f"Deleted welc message from {msg.author.name} ({msg.jump_url})")

            query = "DELETE FROM user_welc_messages WHERE bot_message_id = $1"
            await self.bot.db.execute(query, row["message_id"])

        query = """DELETE
                   FROM
                     welc_messages
                   WHERE
                     user_id = $1
                """
        await self.bot.db.execute(query, member.id)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        role = after.guild.get_role(self.bot.vars.get("sus-role-id"))
        if role not in before.roles and role in after.roles:
            await self.bot.schedule_future_task(
                "kick_sus_member",
                discord.utils.utcnow() + timedelta(days=1),
                user_id=after.id,
            )

            await self.bot.get_var_channel("action-log").send(
                f"Suspicious user scheduled for kicking: {after.mention}"
            )

    @commands.Cog.listener()
    async def on_member_leave(self, member):
        channel = self.bot.get_var_channel("promo")
        if channel is None:
            return

        to_delete = []
        async for msg in channel.history(limit=100):
            if (discord.utils.utcnow() - msg.created_at).total_seconds() > 86400 * 14:
                break
            if msg.author == member:
                to_delete.append(msg)

        await channel.delete_messages(to_delete)
        await self.bot.get_var_channel("action-log").send(
            f"Deleted {len(to_delete)} promo messages by {member.name} ({member.id})"
        )

    # Guild stuff

    @commands.command(aliases=["ugsj"])
    @commands.is_owner()
    async def updateguildserverjoins(self, ctx):
        """Record current members' join dates for all guild servers."""
        # n = 0
        # mainids = set(m.id for m in self.bot.get_guild(self.bot.GUILD_ID))

        for gid in self.guild_server_ids:
            gguild = self.bot.get_guild(gid)
            #     role = gguild.get_role(self.guild_data[str(gid)]["kick-warning-role-id"])
            #     for gmember in gguild.members:
            #         if gmember.id not in mainids:
            #             continue
            #         if role in gmember.roles:
            #             await gmember.remove_roles(role)
            # self.bot.log(
            #     f"removed kick warning role from {gmember} ({gmember.id})",
            #     "guildstuff",
            # )
            # n += 1

            # if ctx.guild.id not in self.guild_server_ids:
            #     return await ctx.send("This server isn't a guild server!")

            if gguild is None:
                continue
            for member in gguild.members:
                query = "INSERT INTO guild_server_joins (guild_id, user_id, joined_at) VALUES ($1, $2, $3) ON CONFLICT (guild_id, user_id) DO NOTHING"
                await self.bot.db.execute(
                    query,
                    ctx.guild.id,
                    member.id,
                    member.joined_at or discord.utils.utcnow(),
                )
        await ctx.send(
            # f"Removed kick roles from members who have joined main server (x{n})\n"
            "Updated join data for all guilds"
        )

    @commands.command()
    # @commands.max_concurrency(1)
    @admin_only()
    async def kickguildmembers(self, ctx):
        """Kick members of this guild server who aren't in the main server."""
        # DRY_RUN = True  # set to false in production

        if ctx.guild.id not in self.guild_server_ids:
            return await ctx.send("This server isn't a guild server!")

        main_server = self.bot.get_guild(self.bot.vars.get("main-server-id"))
        if main_server is None:
            return await ctx.send(
                "main-server-id not set, or one of them is not visible"
            )

        seven_days_ago = discord.utils.utcnow() - timedelta(days=7)
        id_set = set(m.id for m in main_server.members)
        whitelist = [
            int(id)
            for id in str(self.bot.vars.get("guild-kick-whitelisted-ids")).split(",")
        ]

        # layout = self.bot.get_layout("kicked-from-guild-server")
        to_kick = []
        to_not_kick = [m for m in ctx.guild.members]

        for member in ctx.guild.members:
            if (
                member.bot
                or member.id in id_set
                or member in ctx.guild.premium_subscribers
                or member.id in whitelist
            ):
                continue

            query = (
                "SELECT 1 FROM guild_server_joins WHERE user_id = $1 AND joined_at < $2"
            )
            val = await self.bot.db.fetchval(query, member.id, seven_days_ago)
            # query = "SELECT 1 FROM guild_server_joins WHERE user_id = $1"
            # val = await self.bot.db.fetchval(query, member.id)
            if val:
                to_kick.append(member)
                to_not_kick.remove(member)

        temp = await ctx.send(
            f"**CHOOSE YOUR ACTION FOR {len(to_kick)} MEMBERS:** `role`, `kick`, `cancel`"
        )

        try:
            user_msg = await self.bot.wait_for(
                "message",
                check=lambda m: m.channel == ctx.channel and m.author == ctx.author,
                timeout=300,
            )
        except asyncio.TimeoutError:
            await temp.delete()
            return

        if user_msg.content.lower() == "role":
            await temp.edit(
                content=f"Roleing {len(to_kick)} members. Do `!guildroleprogress` or `!grp` to see progress."
            )

            role = ctx.guild.get_role(
                self.guild_data[str(ctx.guild.id)]["kick-warning-role-id"]
            )

            try:
                for member in to_kick:
                    if role not in member.roles:
                        await member.add_roles(role)
                    self.role_progress += 1
            except (discord.Forbidden, discord.HTTPException):
                self.role_progress = 0
                return await ctx.send("Roleing failed")

            self.role_progress = 0

            await ctx.send("Now removing the role from those who already joined...")
            for member in to_not_kick:
                if role in member.roles:
                    await member.remove_roles(role)

            await ctx.send("Finished roleing users in this guild server.")

        elif user_msg.content.lower() == "kick":
            await temp.edit(
                content=f"Kicking {len(to_kick)} members. Do `!guildkickprogress` or `!gkp` to see progress."
            )

            try:
                for member in to_kick:
                    await member.kick(reason="did not join main server")
                    self.kick_progress += 1
            except (discord.Forbidden, discord.HTTPException):
                self.kick_progress = 0
                return await ctx.send("Kicking failed")

            self.kick_progress = 0
            await ctx.send("Finished kicking users from guild server.")
        else:
            await temp.edit(content="Cancelled.")

    @commands.command(aliases=["gkp"])
    @admin_only()
    async def guildkickprogress(self, ctx):
        """Show progress of a running kickguildmembers."""
        if self.kick_progress == 0:
            return await ctx.send("No kicking is happening now.")

        await ctx.send(self.kick_progress)

    @commands.command(aliases=["grp"])
    @admin_only()
    async def guildroleprogress(self, ctx):
        """Show progress of a running guild role update."""
        if self.role_progress == 0:
            return await ctx.send("No roleing is happening now.")

        await ctx.send(self.role_progress)

    # @tasks.loop(hours=24)
    # async def kick_task(self):
    #     await self.kick_guild_members()

    # @kick_task.before_loop
    # async def before_kick_task(self):
    #     await discord.utils.sleep_until(next_day())


async def setup(bot):
    await bot.add_cog(Housekeeping(bot))
