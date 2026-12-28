
import discord
from discord.ext import commands
from discord import app_commands

import sqlite3
import io
import html
import logging
import re

from datetime import datetime, timezone


DB_NAME = "ronetwork.db"
logger = logging.getLogger(__name__)


# ==========================================
# DATABASE
# ==========================================

def get_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize_database():
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ticket_config (
                guild_id TEXT PRIMARY KEY,
                support_role_id TEXT NOT NULL,
                category_id TEXT,
                log_channel_id TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                channel_id TEXT PRIMARY KEY,
                guild_id TEXT NOT NULL,
                creator_id TEXT NOT NULL,
                claimed_by TEXT,
                status TEXT NOT NULL
            )
        """)


def get_config(guild_id):
    with get_connection() as conn:
        return conn.execute("""
            SELECT support_role_id, category_id, log_channel_id
            FROM ticket_config
            WHERE guild_id = ?
        """, (str(guild_id),)).fetchone()


def save_config(guild_id, support_role, category, log_channel):
    with get_connection() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO ticket_config
            (guild_id, support_role_id, category_id, log_channel_id)
            VALUES (?, ?, ?, ?)
        """, (
            str(guild_id),
            str(support_role.id),
            str(category.id),
            str(log_channel.id)
        ))


def get_ticket(channel_id):
    with get_connection() as conn:
        return conn.execute("""
            SELECT guild_id, creator_id, claimed_by, status
            FROM tickets
            WHERE channel_id = ?
        """, (str(channel_id),)).fetchone()


def get_open_ticket(guild_id, creator_id):
    with get_connection() as conn:
        return conn.execute("""
            SELECT channel_id
            FROM tickets
            WHERE guild_id = ?
            AND creator_id = ?
            AND status = 'open'
        """, (str(guild_id), str(creator_id))).fetchone()


def save_ticket(channel_id, guild_id, creator_id):
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO tickets
            (channel_id, guild_id, creator_id, claimed_by, status)
            VALUES (?, ?, ?, NULL, 'open')
        """, (
            str(channel_id),
            str(guild_id),
            str(creator_id)
        ))


def update_ticket(channel_id, field, value):
    if field not in ("claimed_by", "status"):
        return

    with get_connection() as conn:
        conn.execute(
            f"UPDATE tickets SET {field} = ? WHERE channel_id = ?",
            (str(value), str(channel_id))
        )


# ==========================================
# HELPERS
# ==========================================

def is_staff(member, config):
    if member.guild_permissions.manage_guild:
        return True

    if not config:
        return False

    support_role_id = int(config[0])

    return any(
        role.id == support_role_id
        for role in member.roles
    )


def safe_channel_name(name):
    name = re.sub(r"[^a-zA-Z0-9-]", "-", name.lower())
    name = re.sub(r"-+", "-", name).strip("-")
    return name[:40] or "member"


# ==========================================
# HTML TRANSCRIPTS
# ==========================================

async def create_transcript(channel):
    messages = []

    async for message in channel.history(
        limit=None,
        oldest_first=True
    ):
        timestamp = message.created_at.strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )

        author = html.escape(str(message.author))
        content = html.escape(message.content or "")

        attachments = ""

        for attachment in message.attachments:
            url = html.escape(attachment.url, quote=True)
            filename = html.escape(attachment.filename)

            attachments += (
                f'<p>Attachment: '
                f'<a href="{url}">{filename}</a></p>'
            )

        embeds = ""

        for embed in message.embeds:
            if embed.title:
                embeds += (
                    f'<p>Embed: {html.escape(embed.title)}</p>'
                )

        messages.append(f"""
        <div class="message">
            <strong>{author}</strong>
            <small>{timestamp}</small>
            <p>{content}</p>
            {attachments}
            {embeds}
        </div>
        """)

    page = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <title>Forest Donate Ticket Transcript</title>
        <style>
            body {{
                background: #111713;
                color: #ffffff;
                font-family: Arial, sans-serif;
                padding: 25px;
            }}

            h1 {{ color: #228B22; }}

            .message {{
                background: #1c2921;
                padding: 12px;
                margin: 10px 0;
                border-radius: 8px;
            }}

            small {{
                color: #aaaaaa;
                margin-left: 10px;
            }}

            p {{ white-space: pre-wrap; }}

            a {{ color: #90EE90; }}
        </style>
    </head>
    <body>
        <h1>🌲 Forest Donate Ticket Transcript</h1>
        <p>Server: {html.escape(channel.guild.name)}</p>
        <p>Channel: {html.escape(channel.name)}</p>
        <p>Generated: {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}</p>

        {''.join(messages)}
    </body>
    </html>
    """

    return io.BytesIO(page.encode("utf-8"))


# ==========================================
# TICKET PANEL
# ==========================================

class TicketPanelView(discord.ui.View):

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.select(
        placeholder="Choose a ticket category...",
        custom_id="forest:ticket_category",
        options=[
            discord.SelectOption(
                label="General Support",
                value="support",
                emoji="🎫",
                description="Get help with something."
            ),
            discord.SelectOption(
                label="Player Report",
                value="report",
                emoji="🚨",
                description="Report a player or member."
            ),
            discord.SelectOption(
                label="Partnership",
                value="partnership",
                emoji="🤝",
                description="Ask about partnerships."
            ),
            discord.SelectOption(
                label="Other",
                value="other",
                emoji="💬",
                description="Something else."
            )
        ]
    )
    async def category_select(
        self,
        interaction: discord.Interaction,
        select: discord.ui.Select
    ):
        await self.cog.create_ticket(
            interaction,
            select.values[0]
        )


# ==========================================
# TICKET CONTROL BUTTONS
# ==========================================

class TicketControlView(discord.ui.View):

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Claim",
        emoji="🙋",
        style=discord.ButtonStyle.primary,
        custom_id="forest:ticket_claim"
    )
    async def claim(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        await self.cog.claim_ticket(interaction)

    @discord.ui.button(
        label="Close Ticket",
        emoji="🔒",
        style=discord.ButtonStyle.danger,
        custom_id="forest:ticket_close"
    )
    async def close(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        await self.cog.close_ticket(interaction)


# ==========================================
# TICKET COG
# ==========================================

class Tickets(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        initialize_database()

    async def cog_load(self):
        # Register persistent views after loading the cog.
        self.bot.add_view(TicketPanelView(self))
        self.bot.add_view(TicketControlView(self))

    # ======================================
    # SETUP COMMAND
    # ======================================

    @app_commands.command(
        name="ticketsetup",
        description="Set up the Forest Donate ticket system."
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.describe(
        support_role="Role that manages tickets.",
        ticket_category="Category where tickets are created.",
        log_channel="Channel where transcripts are sent."
    )
    async def ticketsetup(
        self,
        interaction: discord.Interaction,
        support_role: discord.Role,
        ticket_category: discord.CategoryChannel,
        log_channel: discord.TextChannel
    ):

        if interaction.guild is None:
            await interaction.response.send_message(
                "This command must be used inside a server.",
                ephemeral=True
            )
            return

        bot_member = interaction.guild.me

        if bot_member is None:
            await interaction.response.send_message(
                "I could not find my bot member in this server.",
                ephemeral=True
            )
            return

        permissions = interaction.guild.me.guild_permissions

        if not permissions.manage_channels:
            await interaction.response.send_message(
                "❌ I need Manage Channels permission.",
                ephemeral=True
            )
            return

        if not permissions.view_channel or not permissions.send_messages:
            await interaction.response.send_message(
                "❌ I need View Channels and Send Messages permissions.",
                ephemeral=True
            )
            return

        if not permissions.attach_files:
            await interaction.response.send_message(
                "❌ I need Attach Files permission to upload transcripts.",
                ephemeral=True
            )
            return

        save_config(
            interaction.guild.id,
            support_role,
            ticket_category,
            log_channel
        )

        embed = discord.Embed(
            title="🌲 Forest Donate Support",
            description=(
                "Need help? Select a category below to open a private ticket.\n\n"
                "🎫 **General Support**\n"
                "🚨 **Player Report**\n"
                "🤝 **Partnership**\n"
                "💬 **Other**\n\n"
                "Our support team will assist you as soon as possible."
            ),
            color=discord.Color.green()
        )

        embed.set_footer(
            text="Forest Donate • Support System"
        )

        await interaction.channel.send(
            embed=embed,
            view=TicketPanelView(self)
        )

        await interaction.response.send_message(
            "✅ Forest Donate ticket system configured successfully!\n"
            f"Support role: {support_role.mention}\n"
            f"Ticket category: {ticket_category.mention}\n"
            f"Transcript channel: {log_channel.mention}",
            ephemeral=True
        )

    # ======================================
    # CREATE TICKET
    # ======================================

    async def create_ticket(self, interaction, ticket_type):

        guild = interaction.guild

        if guild is None:
            await interaction.response.send_message(
                "Tickets can only be created inside a server.",
                ephemeral=True
            )
            return

        config = get_config(guild.id)

        if not config:
            await interaction.response.send_message(
                "❌ The ticket system has not been configured yet. "
                "Ask an administrator to run /ticketsetup.",
                ephemeral=True
            )
            return

        support_role = guild.get_role(int(config[0]))
        category = guild.get_channel(int(config[1]))

        if support_role is None:
            await interaction.response.send_message(
                "❌ The configured support role could not be found.",
                ephemeral=True
            )
            return

        if not isinstance(category, discord.CategoryChannel):
            await interaction.response.send_message(
                "❌ The configured ticket category could not be found.",
                ephemeral=True
            )
            return

        existing = get_open_ticket(
            guild.id,
            interaction.user.id
        )

        if existing:
            existing_channel = guild.get_channel(int(existing[0]))

            if existing_channel:
                await interaction.response.send_message(
                    f"❌ You already have an open ticket: "
                    f"{existing_channel.mention}",
                    ephemeral=True
                )
                return

            update_ticket(existing[0], "status", "closed")

        bot_member = guild.me

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=False
            ),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True
            ),
            support_role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True
            ),
            bot_member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_channels=True,
                attach_files=True
            )
        }

        labels = {
            "support": "General Support",
            "report": "Player Report",
            "partnership": "Partnership",
            "other": "Other"
        }

        channel_name = (
            f"ticket-{safe_channel_name(interaction.user.name)}"
        )

        await interaction.response.defer(ephemeral=True)

        try:
            channel = await guild.create_text_channel(
                name=channel_name,
                category=category,
                overwrites=overwrites,
                reason=f"Ticket opened by {interaction.user}"
            )

            save_ticket(
                channel.id,
                guild.id,
                interaction.user.id
            )

            embed = discord.Embed(
                title=f"🎫 {labels[ticket_type]}",
                description=(
                    f"Hello {interaction.user.mention}!\n\n"
                    "Please describe your issue below.\n"
                    "Our support team will help you shortly.\n\n"
                    "Use the buttons below to manage this ticket."
                ),
                color=discord.Color.green()
            )

            embed.add_field(
                name="Opened by",
                value=interaction.user.mention
            )

            embed.add_field(
                name="Category",
                value=labels[ticket_type]
            )

            await channel.send(
                content=f"{interaction.user.mention} {support_role.mention}",
                embed=embed,
                view=TicketControlView(self),
                allowed_mentions=discord.AllowedMentions(
                    users=True,
                    roles=True
                )
            )

            await interaction.followup.send(
                f"✅ Your ticket has been created: {channel.mention}",
                ephemeral=True
            )

        except discord.Forbidden:
            await interaction.followup.send(
                "❌ I don't have permission to create or manage ticket channels.",
                ephemeral=True
            )

        except discord.HTTPException:
            logger.exception("Could not create ticket channel.")

            await interaction.followup.send(
                "❌ Something went wrong while creating your ticket.",
                ephemeral=True
            )

    # ======================================
    # CLAIM TICKET
    # ======================================

    async def claim_ticket(self, interaction):

        ticket = get_ticket(interaction.channel_id)

        if not ticket or ticket[3] != "open":
            await interaction.response.send_message(
                "❌ This is not an open ticket.",
                ephemeral=True
            )
            return

        config = get_config(interaction.guild_id)

        if not is_staff(interaction.user, config):
            await interaction.response.send_message(
                "❌ Only the support team can claim tickets.",
                ephemeral=True
            )
            return

        if ticket[2]:
            await interaction.response.send_message(
                "❌ This ticket has already been claimed.",
                ephemeral=True
            )
            return

        update_ticket(
            interaction.channel_id,
            "claimed_by",
            interaction.user.id
        )

        await interaction.response.send_message(
            f"🙋 {interaction.user.mention} has claimed this ticket!"
        )

    # ======================================
    # CLOSE TICKET + DELETE CHANNEL
    # ======================================

    async def close_ticket(self, interaction):

        ticket = get_ticket(interaction.channel_id)

        if not ticket or ticket[3] != "open":
            await interaction.response.send_message(
                "❌ This is not an open ticket.",
                ephemeral=True
            )
            return

        config = get_config(interaction.guild_id)

        is_creator = str(interaction.user.id) == ticket[1]

        if not is_creator and not is_staff(interaction.user, config):
            await interaction.response.send_message(
                "❌ Only the ticket creator or support team can close this ticket.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            # Generate transcript before deleting the channel.
            transcript = await create_transcript(interaction.channel)

            if not config:
                await interaction.followup.send(
                    "❌ Ticket configuration is missing. "
                    "The channel has not been deleted.",
                    ephemeral=True
                )
                return

            log_channel = interaction.guild.get_channel(
                int(config[2])
            )

            if not isinstance(log_channel, discord.TextChannel):
                await interaction.followup.send(
                    "❌ Transcript channel not found. "
                    "The ticket has not been deleted.",
                    ephemeral=True
                )
                return

            transcript.seek(0)

            filename = (
                f"{interaction.channel.name}-transcript.html"
            )

            # Upload transcript first.
            await log_channel.send(
                content=(
                    f"📁 **Ticket Transcript**\n"
                    f"Ticket: `{interaction.channel.name}`\n"
                    f"Closed by: {interaction.user.mention}\n"
                    f"Ticket creator ID: `{ticket[1]}`"
                ),
                file=discord.File(
                    transcript,
                    filename=filename
                )
            )

            # Update database.
            update_ticket(
                interaction.channel_id,
                "status",
                "closed"
            )

            # Confirm before deleting the channel.
            await interaction.followup.send(
                "🔒 Ticket closed successfully!\n"
                "📁 Transcript saved.\n"
                "🗑️ The ticket channel will now be deleted.",
                ephemeral=True
            )

            # Delete the channel.
            await interaction.channel.delete(
                reason=f"Ticket closed by {interaction.user}"
            )

        except discord.Forbidden:
            await interaction.followup.send(
                "❌ I don't have permission to access the transcript "
                "channel or delete this ticket.",
                ephemeral=True
            )

        except discord.HTTPException:
            logger.exception("Error while closing ticket.")

            await interaction.followup.send(
                "❌ An error occurred while closing the ticket. "
                "Check the bot logs.",
                ephemeral=True
            )

        except Exception:
            logger.exception("Unexpected ticket closing error.")

            await interaction.followup.send(
                "❌ An unexpected error occurred. "
                "The ticket may still exist.",
                ephemeral=True
            )


# ==========================================
# LOAD COG
# ==========================================

async def setup(bot):
    await bot.add_cog(Tickets(bot))
