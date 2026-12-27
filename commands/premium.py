"""Server Premium commands. Entitlements are supplied by Discord interactions."""
import os
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands


def premium_sku_id():
    value = (os.getenv("RONETWORK_PREMIUM_SKU_ID") or "").strip()
    return int(value) if value.isascii() and value.isdigit() and int(value) > 0 else None


def has_server_premium(entitlements, guild_id, sku_id, now=None):
    if not guild_id or not sku_id:
        return False
    now = now or datetime.now(timezone.utc)
    for entitlement in entitlements:
        if (entitlement.sku_id != sku_id or entitlement.guild_id != guild_id
                or entitlement.deleted):
            continue
        if entitlement.starts_at and entitlement.starts_at > now:
            continue
        if entitlement.ends_at and entitlement.ends_at <= now:
            continue
        return True
    return False


class Premium(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="embed", description="Post a custom embed with RoNetwork Premium")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.describe(title="Embed title", message="Embed description", color="Hex color, like #7954e8", channel="Channel to post in")
    async def embed(self, interaction: discord.Interaction, title: app_commands.Range[str, 1, 256],
                    message: app_commands.Range[str, 1, 4000], color: str = "#7954e8",
                    channel: discord.TextChannel = None):
        sku_id = premium_sku_id()
        if not sku_id:
            await interaction.response.send_message("RoNetwork Premium is not configured yet.", ephemeral=True)
            return
        if not has_server_premium(interaction.entitlements, interaction.guild_id, sku_id):
            view = discord.ui.View(timeout=None)
            view.add_item(discord.ui.Button(style=discord.ButtonStyle.premium, sku_id=sku_id))
            await interaction.response.send_message("This server needs RoNetwork Premium to use /embed.", view=view, ephemeral=True)
            return
        channel = channel or interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message("Choose a server text channel.", ephemeral=True)
            return
        # Check the caller's access to the destination as well as command permissions.
        permissions = channel.permissions_for(interaction.user)
        if not permissions.view_channel or not permissions.send_messages or not permissions.manage_messages:
            await interaction.response.send_message("You need View Channel, Send Messages and Manage Messages in that channel.", ephemeral=True)
            return
        value = color.removeprefix("#")
        if len(value) != 6 or any(c not in "0123456789abcdefABCDEF" for c in value):
            await interaction.response.send_message("Use a six-digit hex color, like #7954e8.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await channel.send(embed=discord.Embed(title=title, description=message, color=int(value, 16)),
                               allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            await interaction.followup.send("I need permission to send messages and embed links in that channel.", ephemeral=True)
        except discord.HTTPException:
            await interaction.followup.send("Discord could not send the embed. Please try again.", ephemeral=True)
        else:
            await interaction.followup.send(f"Embed sent to {channel.mention}.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Premium(bot))
