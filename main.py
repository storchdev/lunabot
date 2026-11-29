import asyncio
import logging
import sys

import discord

from bot import LunaBot
from config import TOKEN

discord.utils.setup_logging(handler=logging.FileHandler("lunabot.log"))
sys.stderr = open("errors.log", "a", buffering=1)


async def main():
    bot = LunaBot()
    async with bot:
        bot.loop.create_task(bot.start_task())
        await bot.start(TOKEN)


# Matches RestartPreventExitStatus= in the luna-bot systemd unit: errors that a
# restart can't fix (bad token, intents disabled in the dev portal) exit with
# this code so systemd doesn't loop and burn through Discord's identify limit.
FATAL_EXIT_CODE = 78  # EX_CONFIG


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (discord.LoginFailure, discord.PrivilegedIntentsRequired) as e:
        logging.critical("Fatal Discord config error, not restarting: %s", e)
        sys.exit(FATAL_EXIT_CODE)
    except discord.ConnectionClosed as e:
        # 4004 = authentication failed (token reset/revoked mid-connect)
        if e.code == 4004:
            logging.critical("Gateway auth failed (4004), not restarting: %s", e)
            sys.exit(FATAL_EXIT_CODE)
        raise
