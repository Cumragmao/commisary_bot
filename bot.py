import os
import discord
from discord.ext import commands
from dotenv import load_dotenv 

# Force UTF-8 mode to avoid mojibake on Windows
os.environ.setdefault("PYTHONUTF8", "1")

load_dotenv()

TOKEN = os.getenv('DISCORD_TOKEN')
GUILD_ID = int(os.getenv('GUILD_ID', '0'))

intents = discord.Intents.default()
# Needed for prefix commands (e.g., '!') to work in v2
intents.message_content = True
bot = commands.Bot(command_prefix='!', intents=intents)


@bot.event
async def on_ready():
    print(f'Logged in as {bot.user} (ID: {bot.user.id})')


async def setup_extensions():
    await bot.load_extension('cogs.shop')


@bot.event
async def setup_hook():
    await setup_extensions()
    if GUILD_ID:
        guild = discord.Object(id=GUILD_ID)
        # 1) Copy extension-defined global commands into the guild for instant availability
        try:
            bot.tree.copy_global_to(guild=guild)
        except Exception:
            pass
        # 2) Sync the guild so commands appear immediately
        await bot.tree.sync(guild=guild)
        # 3) Remove globals (to prevent duplicate entries) and sync globally to propagate deletion
        try:
            bot.tree.clear_commands(guild=None)
            await bot.tree.sync()
        except Exception:
            pass
        print(f'Slash commands synced to guild {GUILD_ID} (globals cleared).')
    else:
        await bot.tree.sync()
        print('Slash commands synced globally (may take up to an hour to appear).')


def main():
    bot.run(TOKEN)


if __name__ == '__main__':
    main()
