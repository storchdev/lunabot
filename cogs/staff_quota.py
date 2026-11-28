import asyncio
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

from config import DEFAULT_TIMEZONE

from .privacy import (
    MESSAGE_STATS_RETENTION_DAYS,
    STAFF_QUOTA_ENABLED_VAR,
    staff_quotas_enabled,
)
from .utils import next_sunday
from .utils.checks import admin_only, is_admin, staff_only
from .vars import set_var

if TYPE_CHECKING:
    from bot import LunaBot


DEFAULT_QUOTA = 50
STRIKE_LIMIT = 3
LAST_REPORT_VAR = "staff-quota-last-week"
QUOTA_VAR = "staff-message-quota"

_duration_re = re.compile(r"^(?:\d{1,5}[smhdw])+$", re.IGNORECASE)
_duration_part_re = re.compile(r"(\d{1,5})([smhdw])", re.IGNORECASE)
_duration_units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str) -> timedelta | None:
    """Parse e.g. `7d`, `2w`, `1w3d`. Returns None if `text` isn't a duration."""
    if not _duration_re.match(text):
        return None
    seconds = sum(
        int(n) * _duration_units[u.lower()] for n, u in _duration_part_re.findall(text)
    )
    return timedelta(seconds=seconds)


def is_staff_member(bot: "LunaBot", member: discord.abc.User) -> bool:
    """True if `member` has the staff role (the people subject to the quota)."""
    if not isinstance(member, discord.Member):
        return False
    return any(r.id == bot.vars.get("staff-role-id") for r in member.roles)


def current_week_bounds() -> tuple[datetime, datetime]:
    """(Sunday 00:00, next Sunday 00:00) of the in-progress week, in DEFAULT_TIMEZONE."""
    end = next_sunday()
    return end - timedelta(days=7), end


def fmt_day(dt: datetime) -> str:
    return f"{dt.astimezone(ZoneInfo(DEFAULT_TIMEZONE)):%m/%d/%y}"


def fmt_week(start: datetime, end: datetime) -> str:
    # end is exclusive (next Sunday 00:00), so show the Saturday
    return f"{fmt_day(start)} - {fmt_day(end - timedelta(days=1))}"


@dataclass
class StaffEntry:
    id: int
    mention: str
    name: str
    count: int
    status: str  # "met" | "missed" | "break" | "untracked"
    strikes: int

    @property
    def met(self) -> bool:
        return self.status == "met"


class StaffQuota(commands.Cog):
    """Weekly staff message quota, breaks, and strikes."""

    def __init__(self, bot):
        self.bot: "LunaBot" = bot

    async def cog_load(self):
        self.weekly_report_loop.start()

    async def cog_unload(self):
        self.weekly_report_loop.cancel()

    @property
    def quota(self) -> int:
        value = self.bot.vars.get(QUOTA_VAR)
        return value if isinstance(value, int) else DEFAULT_QUOTA

    def quota_channel_id(self) -> int | None:
        """The only channel whose messages count toward the quota."""
        value = self.bot.vars.get("general-channel-id")
        return value if isinstance(value, int) else None

    def staff_members(self) -> list[discord.Member]:
        guild = self.bot.get_guild(self.bot.GUILD_ID)
        if guild is None:
            return []
        role = guild.get_role(self.bot.vars.get("staff-role-id"))
        if role is None:
            return []
        return [m for m in role.members if not m.bot]

    async def strike_counts(self, user_ids: list[int]) -> dict[int, int]:
        rows = await self.bot.db.fetch(
            "SELECT user_id, COUNT(*) AS n FROM staff_strikes "
            "WHERE user_id = ANY($1::bigint[]) GROUP BY user_id",
            user_ids,
        )
        return {r["user_id"]: r["n"] for r in rows}

    async def users_on_break(
        self, user_ids: list[int], start: datetime, end: datetime
    ) -> set[int]:
        """Users with any break overlapping [start, end)."""
        rows = await self.bot.db.fetch(
            "SELECT DISTINCT user_id FROM staff_breaks "
            "WHERE user_id = ANY($1::bigint[]) AND start_time < $3 "
            "AND (end_time IS NULL OR end_time > $2)",
            user_ids,
            start,
            end,
        )
        return {r["user_id"] for r in rows}

    async def active_break(self, user_id: int):
        return await self.bot.db.fetchrow(
            "SELECT * FROM staff_breaks WHERE user_id = $1 AND start_time <= $2 "
            "AND (end_time IS NULL OR end_time > $2) ORDER BY start_time DESC LIMIT 1",
            user_id,
            discord.utils.utcnow(),
        )

    async def message_counts(
        self, user_ids: list[int], start: datetime, end: datetime
    ) -> dict[int, int]:
        """Quota-eligible message counts (general channel only) in [start, end)."""
        channel_id = self.quota_channel_id()
        if channel_id is None:
            # Don't silently count 0 for everyone (that would flag all staff).
            raise RuntimeError("general-channel-id var is not set")
        rows = await self.bot.db.fetch(
            "SELECT user_id, COUNT(*) AS n FROM message_data "
            "WHERE time >= $1 AND time < $2 AND user_id = ANY($3::bigint[]) "
            "AND channel_id = $4 "
            "GROUP BY user_id",
            start,
            end,
            user_ids,
            channel_id,
        )
        return {r["user_id"]: r["n"] for r in rows}

    async def build_entries(self, start: datetime, end: datetime) -> list[StaffEntry]:
        members = self.staff_members()
        ids = [m.id for m in members]

        counts = await self.message_counts(ids, start, end)
        on_break = await self.users_on_break(ids, start, end)
        strikes = await self.strike_counts(ids)
        quota = self.quota

        entries = []
        for m in members:
            count = counts.get(m.id, 0)
            if m.id in on_break:
                status = "break"
            elif m.id in self.bot.message_stats_opt_out_ids:
                status = "untracked"
            elif count >= quota:
                status = "met"
            else:
                status = "missed"
            entries.append(
                StaffEntry(
                    id=m.id,
                    mention=m.mention,
                    name=m.display_name,
                    count=count,
                    status=status,
                    strikes=strikes.get(m.id, 0),
                )
            )

        entries.sort(key=lambda e: (-e.count, e.name.lower()))
        return entries

    def build_repls(
        self,
        entries: list[StaffEntry],
        start: datetime,
        end: datetime,
        *,
        final: bool,
    ) -> dict:
        def dicts(status=None):
            return [
                {**asdict(e), "met": e.met}
                for e in entries
                if status is None or e.status == status
            ]

        return {
            "staff": dicts(),
            "met": dicts("met"),
            "missed": dicts("missed"),
            "on_break": dicts("break"),
            "untracked": dicts("untracked"),
            "quota": self.quota,
            "strike_limit": STRIKE_LIMIT,
            "week_start": fmt_day(start),
            "week_end": fmt_day(end - timedelta(days=1)),
            "week": fmt_week(start, end),
            "resets": discord.utils.format_dt(end, "R"),
            "final": final,
        }

    # ------------------------------------------------------------------ report

    async def run_weekly_report(self, start: datetime, end: datetime):
        """Score the week [start, end): post overview + news. Strikes are manual."""
        if not staff_quotas_enabled(self.bot):
            return
        week_key = start.astimezone(ZoneInfo(DEFAULT_TIMEZONE)).date().isoformat()
        if self.bot.vars.get(LAST_REPORT_VAR) == week_key:
            return  # already reported (restart / early wake)

        entries = await self.build_entries(start, end)
        missed = [e for e in entries if e.status == "missed"]

        await set_var(self.bot, LAST_REPORT_VAR, week_key)

        repls = self.build_repls(entries, start, end, final=True)
        private = self.bot.get_var_channel("private")
        if private is not None:
            await self.bot.get_layout("staffmessages").send(
                private,
                repls=repls,
                jinja=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )

        news = self.bot.get_var_channel("news")
        if news is not None and missed:
            lines = [
                f"These staff members did not meet the weekly quota of "
                f"**{self.quota}** messages for **{fmt_week(start, end)}**:",
            ]
            for e in missed:
                lines.append(f"- {e.mention}: {e.count} messages")
            lines.append(
                "-# If you need time off, use `!staffbreak start [duration] [reason]`."
            )
            await news.send(
                "\n".join(lines),
                allowed_mentions=discord.AllowedMentions(users=True),
            )

    @tasks.loop(seconds=0)
    async def weekly_report_loop(self):
        end = next_sunday()
        await discord.utils.sleep_until(end)
        try:
            await self.run_weekly_report(end - timedelta(days=7), end)
        except Exception as e:
            self.bot.log(f"staff quota report failed: {e!r}")
        # next_sunday() can still return `end` if we woke a hair early
        await asyncio.sleep(5)

    @weekly_report_loop.before_loop
    async def before_weekly_report_loop(self):
        await self.bot.wait_until_ready()
        # Catch up on a report missed while the bot was down. Only once the
        # system has reported before, so the first deploy doesn't call out
        # everyone for a week nobody knew was being tracked.
        if self.bot.vars.get(LAST_REPORT_VAR) is None:
            return
        cur_start, _ = current_week_bounds()
        prev_start = cur_start - timedelta(days=7)
        try:
            await self.run_weekly_report(prev_start, cur_start)
        except Exception as e:
            self.bot.log(f"staff quota catch-up failed: {e!r}")

    # ---------------------------------------------------------------- commands

    @commands.command(aliases=["togglequotas", "quotas"])
    @admin_only()
    async def staffquota(self, ctx, state: Optional[bool] = None):
        """Turn staff message quotas on/off. No argument toggles.

        While off: no Sunday report or news post, and staff may opt out of
        message stats again. Viewing/break/strike commands still work.
        """
        if state is None:
            state = not staff_quotas_enabled(self.bot)
        if state and not staff_quotas_enabled(self.bot):
            # Mark the last finished week as handled so a restart's catch-up
            # doesn't report on a week when quotas were off.
            cur_start, _ = current_week_bounds()
            prev_key = (cur_start - timedelta(days=7)).date().isoformat()
            await set_var(self.bot, LAST_REPORT_VAR, prev_key)
        await set_var(self.bot, STAFF_QUOTA_ENABLED_VAR, "1" if state else "0")
        if state:
            await ctx.send(
                f"Staff quotas are **on** ({self.quota} messages/week). "
                f"The next report runs {discord.utils.format_dt(next_sunday(), 'R')}."
            )
        else:
            await ctx.send("Staff quotas are **off**.")

    @commands.command(aliases=["staffmsgs"])
    @staff_only()
    async def staffmessages(self, ctx, weeks_ago: int = 0):
        """Show each staff member's message count for the week."""
        max_weeks = MESSAGE_STATS_RETENTION_DAYS // 7 - 1
        if not 0 <= weeks_ago <= max_weeks:
            return await ctx.send(f"weeks_ago must be between 0 and {max_weeks}.")

        start, end = current_week_bounds()
        start -= timedelta(days=7 * weeks_ago)
        end -= timedelta(days=7 * weeks_ago)

        entries = await self.build_entries(start, end)
        repls = self.build_repls(entries, start, end, final=weeks_ago > 0)
        await self.bot.get_layout("staffmessages").send(
            ctx,
            repls=repls,
            jinja=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.group(invoke_without_command=True)
    @staff_only()
    async def staffbreak(self, ctx):
        """Show staff currently on break."""
        rows = await self.bot.db.fetch(
            "SELECT * FROM staff_breaks WHERE start_time <= $1 "
            "AND (end_time IS NULL OR end_time > $1) ORDER BY start_time",
            discord.utils.utcnow(),
        )
        if not rows:
            return await ctx.send("No staff are on break.")

        lines = []
        for r in rows:
            until = (
                discord.utils.format_dt(r["end_time"], "R")
                if r["end_time"]
                else "until ended"
            )
            reason = f" — {r['reason']}" if r["reason"] else ""
            lines.append(f"- <@{r['user_id']}> ({until}){reason}")
        embed = discord.Embed(
            title="Staff on break",
            description="\n".join(lines),
            color=self.bot.DEFAULT_EMBED_COLOR,
        )
        await ctx.send(embed=embed)

    async def break_target(
        self, ctx, member: Optional[discord.Member]
    ) -> discord.Member | None:
        """Resolve whose break to change; only admins may target someone else."""
        if member is None or member == ctx.author:
            return ctx.author
        if not is_admin(ctx):
            await ctx.send("Only admins can manage other people's breaks.")
            return None
        return member

    @staffbreak.command(name="start")
    @staff_only()
    async def staffbreak_start(
        self,
        ctx,
        member: Optional[discord.Member] = None,
        *,
        duration_and_reason: Optional[str] = None,
    ):
        """Go on break. `!staffbreak start [@user] [2w] [reason]`

        Mods can only put themselves on break; admins can pass a member.
        """
        member = await self.break_target(ctx, member)
        if member is None:
            return
        if await self.active_break(member.id) is not None:
            return await ctx.send(f"{member.mention} is already on break.")

        duration = None
        reason = None
        if duration_and_reason:
            first, _, rest = duration_and_reason.partition(" ")
            duration = parse_duration(first)
            reason = (rest if duration is not None else duration_and_reason) or None

        now = discord.utils.utcnow()
        end = now + duration if duration is not None else None
        await self.bot.db.execute(
            "INSERT INTO staff_breaks (user_id, start_time, end_time, reason, created_by) "
            "VALUES ($1, $2, $3, $4, $5)",
            member.id,
            now,
            end,
            reason,
            ctx.author.id,
        )
        until = discord.utils.format_dt(end, "f") if end else "until ended"
        await ctx.send(
            f"{member.mention} is on break ({until}).",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @staffbreak.command(name="end")
    @staff_only()
    async def staffbreak_end(self, ctx, member: Optional[discord.Member] = None):
        """End your break, or (admins) a member's. `!staffbreak end [@user]`"""
        member = await self.break_target(ctx, member)
        if member is None:
            return
        row = await self.active_break(member.id)
        if row is None:
            return await ctx.send(f"{member.mention} is not on break.")
        await self.bot.db.execute(
            "UPDATE staff_breaks SET end_time = $1 WHERE id = $2",
            discord.utils.utcnow(),
            row["id"],
        )
        await ctx.send(
            f"Ended {member.mention}'s break.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.group(invoke_without_command=True)
    @staff_only()
    async def staffstrikes(self, ctx, member: Optional[discord.Member] = None):
        """Show quota strikes for everyone, or one member."""
        if member is not None:
            rows = await self.bot.db.fetch(
                "SELECT week_start, message_count FROM staff_strikes "
                "WHERE user_id = $1 ORDER BY week_start",
                member.id,
            )
            if not rows:
                return await ctx.send(
                    f"{member.mention} has no strikes.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            lines = [
                f"- {fmt_week(r['week_start'], r['week_start'] + timedelta(days=7))}: "
                f"{r['message_count']} messages"
                for r in rows
            ]
            title = f"{member.display_name}: {len(rows)}/{STRIKE_LIMIT} strikes"
        else:
            rows = await self.bot.db.fetch(
                "SELECT user_id, COUNT(*) AS n FROM staff_strikes "
                "GROUP BY user_id ORDER BY n DESC"
            )
            if not rows:
                return await ctx.send("Nobody has strikes.")
            lines = [f"- <@{r['user_id']}>: {r['n']}/{STRIKE_LIMIT}" for r in rows]
            title = "Staff quota strikes"

        embed = discord.Embed(
            title=title,
            description="\n".join(lines),
            color=self.bot.DEFAULT_EMBED_COLOR,
        )
        await ctx.send(embed=embed)

    def strike_week(self, weeks_ago: int) -> tuple[datetime, datetime] | None:
        """Bounds of the week `weeks_ago` weeks back (1 = last finished week)."""
        max_weeks = MESSAGE_STATS_RETENTION_DAYS // 7 - 1
        if not 0 <= weeks_ago <= max_weeks:
            return None
        start, end = current_week_bounds()
        delta = timedelta(days=7 * weeks_ago)
        return start - delta, end - delta

    @staffstrikes.command(name="add", aliases=["give"])
    @admin_only()
    async def staffstrikes_add(self, ctx, member: discord.Member, weeks_ago: int = 1):
        """Give a quota strike for a week. `!staffstrikes add @user [weeks_ago=1]`

        Defaults to last week (the one the Sunday report just covered).
        """
        bounds = self.strike_week(weeks_ago)
        if bounds is None:
            max_weeks = MESSAGE_STATS_RETENTION_DAYS // 7 - 1
            return await ctx.send(f"weeks_ago must be between 0 and {max_weeks}.")
        start, end = bounds

        count = (await self.message_counts([member.id], start, end)).get(member.id, 0)
        inserted = await self.bot.db.fetchval(
            "INSERT INTO staff_strikes (user_id, week_start, message_count) "
            "VALUES ($1, $2, $3) ON CONFLICT (user_id, week_start) DO NOTHING "
            "RETURNING id",
            member.id,
            start,
            count,
        )
        if inserted is None:
            return await ctx.send(
                f"{member.mention} already has a strike for {fmt_week(start, end)}.",
                allowed_mentions=discord.AllowedMentions.none(),
            )

        total = (await self.strike_counts([member.id])).get(member.id, 0)
        msg = (
            f"Gave {member.mention} a strike for {fmt_week(start, end)} "
            f"({count} messages). They now have {total}/{STRIKE_LIMIT} strikes."
        )
        if total >= STRIKE_LIMIT:
            msg += (
                "\n**They've reached the strike limit — review for demotion.** "
                "Use `!staffstrikes clear` after handling."
            )
        await ctx.send(msg, allowed_mentions=discord.AllowedMentions.none())

    @staffstrikes.command(name="remove", aliases=["undo"])
    @admin_only()
    async def staffstrikes_remove(
        self, ctx, member: discord.Member, weeks_ago: int = 1
    ):
        """Remove the strike for one week. `!staffstrikes remove @user [weeks_ago=1]`"""
        bounds = self.strike_week(weeks_ago)
        if bounds is None:
            max_weeks = MESSAGE_STATS_RETENTION_DAYS // 7 - 1
            return await ctx.send(f"weeks_ago must be between 0 and {max_weeks}.")
        start, end = bounds

        result = await self.bot.db.execute(
            "DELETE FROM staff_strikes WHERE user_id = $1 AND week_start = $2",
            member.id,
            start,
        )
        if int(result.split()[-1]) == 0:
            return await ctx.send(
                f"{member.mention} has no strike for {fmt_week(start, end)}.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        await ctx.send(
            f"Removed {member.mention}'s strike for {fmt_week(start, end)}.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @staffstrikes.command(name="clear")
    @admin_only()
    async def staffstrikes_clear(self, ctx, member: discord.Member):
        """Clear all of a member's quota strikes."""
        result = await self.bot.db.execute(
            "DELETE FROM staff_strikes WHERE user_id = $1", member.id
        )
        n = int(result.split()[-1])
        await ctx.send(
            f"Cleared {n} strike(s) from {member.mention}.",
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot):
    await bot.add_cog(StaffQuota(bot))
