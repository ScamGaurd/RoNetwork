
import discord
from discord.ext import commands
from discord import app_commands
import sqlite3


class Welcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    def get_config(self, guild_id):
        conn = sqlite3.connect("ronetwork.db")
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT welcome_enabled, welcome_channel_id, welcome_message
            FROM guild_config
            WHERE guild_id = ?
            """,
            (str(guild_id),)
        )

        config = cursor.fetchone()
        conn.close()
        return config

    def create_embed(self, member, message):
        message = (message or "{user} welcome to the server!")
        message = message.replace("{user}", member.mention)
        message = message.replace("{server}", member.guild.name)
        message = message.replace(
            "{member_count}", str(member.guild.member_count)
        )

        embed = discord.Embed(
            description=message,
            color=discord.Color.blurple()
        )

        embed.set_author(
            name=f"Welcome to {member.guild.name}!"
        )
        embed.set_image(url=member.display_avatar.url)
        embed.set_footer(
            text=f"Member #{member.guild.member_count}"
        )

        return embed

    @commands.Cog.listener()
    async def on_member_join(self, member):
        config = self.get_config(member.guild.id)

        if not config or not config[0] or not config[1]:
            return

        channel = member.guild.get_channel(int(config[1]))

        if channel is None:
            return

        embed = self.create_embed(
            member,
            config[2]
        )

        await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions(
                users=True,
                roles=False,
                everyone=False
            )
        )

    @app_commands.command(
        name="testwelcome",
        description="Test the server welcome message"
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def testwelcome(self, interaction: discord.Interaction):

        config = self.get_config(interaction.guild_id)

        if not config or not config[0] or not config[1]:
            await interaction.response.send_message(
                "Welcome system is disabled or not configured in the dashboard.",
                ephemeral=True
            )
            return

        channel = interaction.guild.get_channel(int(config[1]))

        if channel is None:
            await interaction.response.send_message(
                "I cannot find the configured welcome channel.",
                ephemeral=True
            )
            return

        embed = self.create_embed(
            interaction.user,
            config[2]
        )

        await channel.send(embed=embed)

        await interaction.response.send_message(
            f"Test welcome message sent to {channel.mention}!",
            ephemeral=True
        )


async def setup(bot):
    await bot.add_cog(Welcome(bot))
