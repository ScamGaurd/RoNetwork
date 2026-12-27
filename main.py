import os
import traceback
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

print("RONETWORK UPDATED MAIN.PY IS RUNNING!")

TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("DEV_GUILD_ID")

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN is missing from .env!")

# Discord intents
intents = discord.Intents.default()
intents.members = True
intents.message_content = True


class RoNetworkBot(commands.Bot):

    def __init__(self):
        super().__init__(
            command_prefix="!",
            intents=intents
        )

    async def setup_hook(self):

        print("================================")
        print("LOADING RONETWORK EXTENSIONS")
        print("================================")

        extensions = [
            "commands.welcome",
            "commands.tickets",
            "commands.leveling",
            "commands.automod",
            "commands.premium",
        ]

        # Load all extensions
        for extension in extensions:
            try:
                await self.load_extension(extension)
                print(f"SUCCESS: {extension} loaded!")

            except Exception:
                print(f"FAILED TO LOAD: {extension}")
                traceback.print_exc()

        print("================================")
        print("EXTENSION LOADING FINISHED")
        print("================================")

        # Sync slash commands
        try:
            if GUILD_ID:
                guild = discord.Object(id=int(GUILD_ID))

                self.tree.copy_global_to(guild=guild)

                synced = await self.tree.sync(guild=guild)

                print(f"Successfully synced {len(synced)} commands to test server.")

            else:
                synced = await self.tree.sync()

                print(f"Successfully synced {len(synced)} global commands.")

            print("REGISTERED COMMANDS:")

            for command in synced:
                print(f"/{command.name}")

        except Exception:
            print("SLASH COMMAND SYNC FAILED:")
            traceback.print_exc()


bot = RoNetworkBot()


# ======================================
# BOT READY
# ======================================

@bot.event
async def on_ready():
    print("================================")
    print("       RONETWORK ONLINE")
    print("================================")
    print(f"Logged in as: {bot.user}")
    print(f"Bot ID: {bot.user.id}")
    print("Loaded commands:")

    for command in bot.tree.get_commands():
        print(f"/{command.name}")


# ======================================
# PING
# ======================================

@bot.tree.command(
    name="ping",
    description="Check if RoNetwork is online"
)
async def ping(interaction: discord.Interaction):

    latency = round(bot.latency * 1000)

    await interaction.response.send_message(
        f"🏓 Pong! RoNetwork is online!\nLatency: {latency}ms"
    )


# ======================================
# SERVER INFO
# ======================================

@bot.tree.command(
    name="serverinfo",
    description="View server information"
)
async def serverinfo(interaction: discord.Interaction):

    guild = interaction.guild

    if guild is None:
        await interaction.response.send_message(
            "This command only works in a server.",
            ephemeral=True
        )
        return

    embed = discord.Embed(
        title=f"📊 {guild.name}",
        color=discord.Color.blurple()
    )

    embed.add_field(name="Members", value=guild.member_count)
    embed.add_field(name="Server ID", value=guild.id)
    embed.add_field(name="Owner ID", value=guild.owner_id)

    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)

    await interaction.response.send_message(embed=embed)


# ======================================
# USER INFO
# ======================================

@bot.tree.command(
    name="userinfo",
    description="View a member's information"
)
@app_commands.describe(member="The member you want to inspect")
async def userinfo(
    interaction: discord.Interaction,
    member: Optional[discord.Member] = None
):

    member = member or interaction.user

    embed = discord.Embed(
        title=f"👤 {member}",
        color=discord.Color.blue()
    )

    embed.add_field(name="User ID", value=member.id)
    embed.add_field(name="Joined server", value=member.joined_at)
    embed.add_field(name="Account created", value=member.created_at)
    embed.set_thumbnail(url=member.display_avatar.url)

    await interaction.response.send_message(embed=embed)


# ======================================
# KICK
# ======================================

@bot.tree.command(
    name="kick",
    description="Kick a member"
)
@app_commands.checks.has_permissions(kick_members=True)
@app_commands.describe(
    member="Member to kick",
    reason="Reason for kicking"
)
async def kick(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "No reason provided"
):

    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "You cannot kick someone with an equal or higher role.",
            ephemeral=True
        )
        return

    await member.kick(reason=reason)

    await interaction.response.send_message(
        f"👢 {member.mention} was kicked.\nReason: {reason}"
    )


# ======================================
# BAN
# ======================================

@bot.tree.command(
    name="ban",
    description="Ban a member"
)
@app_commands.checks.has_permissions(ban_members=True)
@app_commands.describe(
    member="Member to ban",
    reason="Reason for banning"
)
async def ban(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "No reason provided"
):

    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "You cannot ban someone with an equal or higher role.",
            ephemeral=True
        )
        return

    await member.ban(reason=reason)

    await interaction.response.send_message(
        f"🔨 {member} was banned.\nReason: {reason}"
    )


# ======================================
# TIMEOUT
# ======================================

@bot.tree.command(
    name="timeout",
    description="Timeout a member"
)
@app_commands.checks.has_permissions(moderate_members=True)
@app_commands.describe(
    member="Member to timeout",
    minutes="Duration in minutes",
    reason="Reason for timeout"
)
async def timeout(
    interaction: discord.Interaction,
    member: discord.Member,
    minutes: app_commands.Range[int, 1, 40320],
    reason: str = "No reason provided"
):

    if member.top_role >= interaction.user.top_role:
        await interaction.response.send_message(
            "You cannot timeout someone with an equal or higher role.",
            ephemeral=True
        )
        return

    from datetime import timedelta

    await member.timeout(
        timedelta(minutes=minutes),
        reason=reason
    )

    await interaction.response.send_message(
        f"🔇 {member.mention} timed out for {minutes} minutes."
    )


# ======================================
# CLEAR MESSAGES
# ======================================

@bot.tree.command(
    name="clear",
    description="Delete messages"
)
@app_commands.checks.has_permissions(manage_messages=True)
@app_commands.describe(amount="Number of messages to delete")
async def clear(
    interaction: discord.Interaction,
    amount: app_commands.Range[int, 1, 100]
):

    await interaction.response.defer(ephemeral=True)

    deleted = await interaction.channel.purge(limit=amount)

    await interaction.followup.send(
        f"🧹 Deleted {len(deleted)} messages.",
        ephemeral=True
    )


# ======================================
# COMMAND ERROR HANDLER
# ======================================

@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError
):

    if isinstance(error, app_commands.MissingPermissions):
        message = "❌ You don't have permission to use this command."

    elif isinstance(error, app_commands.BotMissingPermissions):
        message = "❌ RoNetwork is missing a required permission."

    else:
        print(f"COMMAND ERROR: {error}")
        traceback.print_exception(type(error), error, error.__traceback__)

        message = "❌ Something went wrong while running this command."

    if interaction.response.is_done():
        await interaction.followup.send(
            message,
            ephemeral=True
        )
    else:
        await interaction.response.send_message(
            message,
            ephemeral=True
        )


# ======================================
# START BOT
# ======================================

print("Starting RoNetwork...")

bot.run(TOKEN)
