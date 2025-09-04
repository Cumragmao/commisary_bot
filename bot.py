import os
import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv('DISCORD_TOKEN')
GUILD_ID = int(os.getenv('GUILD_ID', '0'))

intents = discord.Intents.default()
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
        # First, clear any lingering global commands and sync removal to avoid duplicates
        bot.tree.clear_commands(guild=None)
        await bot.tree.sync()
        # Then copy global (extension-defined) commands into the guild and sync for instant availability
        try:
            bot.tree.copy_global_to(guild=guild)
        except Exception:
            pass
        await bot.tree.sync(guild=guild)
        print(f'Slash commands synced to guild {GUILD_ID}')
    else:
        await bot.tree.sync()
        print('Slash commands synced globally (may take up to an hour to appear).')


def main():
    bot.run(TOKEN)


if __name__ == '__main__':
    main()
