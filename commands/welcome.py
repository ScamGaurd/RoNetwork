import os
import sqlite3
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands
from discord import app_commands


class WelcomeConfigError(Exception):
    pass


class Welcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def get_config(self, guild_id):
        base = (os.getenv("RONETWORK_DASHBOARD_URL") or "").strip().rstrip("/")
        key = (os.getenv("RONETWORK_SYNC_KEY") or "").strip()
        if base or key:
            parsed = urlsplit(base)
            if (not key or parsed.scheme != "https" or not parsed.netloc
                    or parsed.username or parsed.password or parsed.query or parsed.fragment):
                raise WelcomeConfigError("Welcome sync is not configured.")
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                    async with session.get(
                        f"{base}/internal/welcome-config/{int(guild_id)}",
                        headers={"Authorization": "Bearer " + key}, allow_redirects=False
                    ) as response:
                        if response.status != 200:
                            raise WelcomeConfigError(f"Welcome sync returned HTTP {response.status}.")
                        config = (await response.json())["config"]
                if not config:
                    return None
                return (config["enabled"], config["channel_id"], config["message"])
            except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError) as error:
                raise WelcomeConfigError(f"Welcome sync failed: {type(error).__name__}.") from None
        try:
            with sqlite3.connect("ronetwork.db") as conn:
                return conn.execute(
                    "SELECT welcome_enabled, welcome_channel_id, welcome_message "
                    "FROM guild_config WHERE guild_id = ?", (str(guild_id),)
                ).fetchone()
        except sqlite3.Error:
            raise WelcomeConfigError("Local welcome settings are unavailable.") from None

    def create_embed(self, member, message):
        message = message or "{user} welcome to the server!"
        message = message.replace("{user}", member.mention)
        message = message.replace("{server}", member.guild.name)
        message = message.replace("{member_count}", str(member.guild.member_count))
        embed = discord.Embed(description=message, color=discord.Color.blurple())
        embed.set_author(name=f"Welcome to {member.guild.name}!")
        embed.set_image(url=member.display_avatar.url)
        embed.set_footer(text=f"Member #{member.guild.member_count}")
        return embed

    async def send_welcome(self, member, channel, message):
        await channel.send(
            embed=self.create_embed(member, message),
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False)
        )

    @commands.Cog.listener()
    async def on_member_join(self, member):
        try:
            config = await self.get_config(member.guild.id)
            if not config or not config[0] or not config[1]:
                return
            channel = member.guild.get_channel(int(config[1]))
            if channel:
                await self.send_welcome(member, channel, config[2])
        except (WelcomeConfigError, discord.HTTPException, ValueError) as error:
            print(f"Welcome message failed: {type(error).__name__}.")

    @app_commands.command(name="testwelcome", description="Test the server welcome message")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_guild=True)
    async def testwelcome(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        try:
            config = await self.get_config(interaction.guild_id)
            if not config or not config[0] or not config[1]:
                await interaction.followup.send("Welcome is disabled or not configured in the dashboard.", ephemeral=True)
                return
            channel = interaction.guild.get_channel(int(config[1]))
            if channel is None:
                await interaction.followup.send("I cannot find the configured welcome channel.", ephemeral=True)
                return
            await self.send_welcome(interaction.user, channel, config[2])
            await interaction.followup.send(f"Test welcome message sent to {channel.mention}!", ephemeral=True)
        except WelcomeConfigError as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send("I need View Channel, Send Messages and Embed Links in that channel.", ephemeral=True)
        except (discord.HTTPException, ValueError):
            await interaction.followup.send("Could not send the welcome message. Check the channel and bot permissions.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Welcome(bot))
