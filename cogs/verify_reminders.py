from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import discord
from discord.ext import commands, tasks

from .utils import LayoutContext

if TYPE_CHECKING:
    from bot import LunaBot


# ghost ping unverified members this long after they join
REMIND_AFTER = [timedelta(hours=1), timedelta(hours=24), timedelta(hours=48)]
KICK_AFTER = timedelta(hours=72)
DEFAULT_PING_CHANNEL_ID = 1317376556032852038  # #access-server
MAX_KICKS_PER_RUN = 10  # safety valve against a mass kick from a bad config


class VerifyReminders(commands.Cog):
    """Ghost pings unverified members at 1h/24h/48h after joining, optionally kicks at 72h.

    Vars:
    - verified-role-id: the role that counts as verified (also the shopper role)
    - verify-ping-channel-id: where to ghost ping (default #access-server)
    - verify-auto-kick: 1 = kick members still unverified 72h after joining
      (DMing them the `rejoin` layout first). Anything else / unset = off.
    - verify-kick-since: unix timestamp; only members who joined at or after it
      get kicked. Unset = kicks off.
    """

    def __init__(self, bot):
        self.bot: "LunaBot" = bot
        # user_id -> (joined_at, reminders sent)
        self.state: dict[int, tuple[datetime, int]] = {}
        # kick results (lists of user ids), kept on the bot so reloads don't reset them
        if not hasattr(bot, "verify_kick_stats"):
            bot.verify_kick_stats = {
                "dm_ok": [],
                "dm_failed": [],
                "kicked": [],
                "kick_failed": [],
            }
        self.kick_stats = bot.verify_kick_stats

    async def cog_load(self):
        await self.bot.db.execute(
            """
            CREATE TABLE IF NOT EXISTS verify_reminders (
                user_id BIGINT PRIMARY KEY,
                joined_at TIMESTAMPTZ NOT NULL,
                stage SMALLINT NOT NULL
            );
            """
        )
        rows = await self.bot.db.fetch("SELECT * FROM verify_reminders")
        self.state = {r["user_id"]: (r["joined_at"], r["stage"]) for r in rows}
        self.check.start()

    async def cog_unload(self):
        self.check.cancel()

    def kick_since(self) -> datetime | None:
        if self.bot.vars.get("verify-auto-kick") != 1:
            return None
        ts = self.bot.vars.get("verify-kick-since")
        if not isinstance(ts, int):
            return None
        return datetime.fromtimestamp(ts, timezone.utc)

    def unverified(self, guild: discord.Guild) -> list[discord.Member]:
        role = guild.get_role(self.bot.vars.get("verified-role-id"))
        if role is None:
            return []
        return [
            m
            for m in guild.members
            if not m.bot and m.joined_at is not None and role not in m.roles
        ]

    def kick_candidates(self, guild: discord.Guild) -> list[discord.Member]:
        since = self.kick_since()
        if since is None:
            return []
        now = discord.utils.utcnow()
        return [
            m
            for m in self.unverified(guild)
            if m.joined_at >= since and now - m.joined_at >= KICK_AFTER
        ]

    async def send_ghost_pings(self, members: list[discord.Member]):
        channel_id = self.bot.vars.get("verify-ping-channel-id", DEFAULT_PING_CHANNEL_ID)
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            self.bot.log(f"verify reminders: ping channel {channel_id} not found")
            return False

        # batch mentions into as few messages as possible
        chunks, cur = [], ""
        for m in members:
            if len(cur) + len(m.mention) + 1 > 1900:
                chunks.append(cur)
                cur = ""
            cur += m.mention + " "
        if cur:
            chunks.append(cur)

        for chunk in chunks:
            msg = await channel.send(
                chunk, allowed_mentions=discord.AllowedMentions(users=True)
            )
            await msg.delete()
        return True

    @tasks.loop(minutes=5)
    async def check(self):
        guild = self.bot.get_guild(self.bot.GUILD_ID)
        if guild is None or not guild.chunked:
            return

        now = discord.utils.utcnow()
        unverified = self.unverified(guild)

        to_ping: list[discord.Member] = []
        updates: list[tuple[int, datetime, int]] = []
        for m in unverified:
            age = now - m.joined_at
            if age >= KICK_AFTER:
                continue
            due = sum(age >= t for t in REMIND_AFTER)
            joined_at, sent = self.state.get(m.id, (m.joined_at, 0))
            if joined_at != m.joined_at:  # rejoined, start over
                sent = 0
            if due > sent:
                # if we missed a stage (downtime / first rollout), only ping once
                to_ping.append(m)
                updates.append((m.id, m.joined_at, due))

        if to_ping and await self.send_ghost_pings(to_ping):
            await self.bot.db.executemany(
                """INSERT INTO verify_reminders (user_id, joined_at, stage)
                   VALUES ($1, $2, $3)
                   ON CONFLICT (user_id) DO UPDATE
                   SET joined_at = $2, stage = $3
                """,
                updates,
            )
            for uid, joined_at, stage in updates:
                self.state[uid] = (joined_at, stage)

        # forget people who verified, left, or aged out
        keep = {m.id for m in unverified if now - m.joined_at < KICK_AFTER}
        stale = [uid for uid in self.state if uid not in keep]
        if stale:
            await self.bot.db.execute(
                "DELETE FROM verify_reminders WHERE user_id = ANY($1::bigint[])", stale
            )
            for uid in stale:
                self.state.pop(uid, None)

        candidates = self.kick_candidates(guild)
        if len(candidates) > MAX_KICKS_PER_RUN:
            self.bot.log(
                f"verify reminders: {len(candidates)} kick candidates, over the cap of "
                f"{MAX_KICKS_PER_RUN}; kicking the oldest {MAX_KICKS_PER_RUN} only"
            )
            candidates = sorted(candidates, key=lambda m: m.joined_at)[
                :MAX_KICKS_PER_RUN
            ]
        for m in candidates:
            await self.kick(m)

    async def kick(self, member: discord.Member):
        # DM first: we can't message them once they no longer share a guild
        layout = self.bot.get_layout("rejoin")
        try:
            if layout is None:
                raise ValueError("no rejoin layout")
            await layout.send(member, LayoutContext(author=member))
            self.kick_stats["dm_ok"].append(member.id)
        except (discord.HTTPException, ValueError) as e:
            self.kick_stats["dm_failed"].append(member.id)
            self.bot.log(f"verify reminders: couldn't DM {member} ({member.id}): {e}")

        try:
            await member.kick(reason="did not verify within 72 hours")
            self.kick_stats["kicked"].append(member.id)
            self.bot.log(f"verify reminders: kicked {member} ({member.id})")
        except discord.HTTPException as e:
            self.kick_stats["kick_failed"].append(member.id)
            self.bot.log(f"verify reminders: failed to kick {member} ({member.id}): {e}")

    @check.before_loop
    async def before_check(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(VerifyReminders(bot))
