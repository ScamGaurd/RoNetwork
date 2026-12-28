import discord
from discord.ext import commands
from discord import app_commands
import sqlite3
import io
import html
from datetime import datetime, timezone


DB_NAME = "ronetwork.db"


def get_connection():
    return sqlite3.connect(DB_NAME)


def initialize_database():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ticket_config (
            guild_id TEXT PRIMARY KEY,
            support_role_id TEXT NOT NULL,
            category_id TEXT,
            log_channel_id TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            channel_id TEXT PRIMARY KEY,
            guild_id TEXT NOT NULL,
            creator_id TEXT NOT NULL,
            claimed_by TEXT,
            status TEXT NOT NULL
        )
    """)

    conn.commit()
    conn.close()


def get_config(guild_id):
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT support_role_id, category_id, log_channel_id
        FROM ticket_config
        WHERE guild_id = ?
    """, (str(guild_id),))

    result = cursor.fetchone()
    conn.close()
    return result


def get_ticket(channel_id):
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT guild_id, creator_id, claimed_by, status
        FROM tickets
        WHERE channel_id = ?
    """, (str(channel_id),))

    result = cursor.fetchone()
    conn.close()
    return result


def save_ticket(channel_id, guild_id, creator_id):
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO tickets
        (channel_id, guild_id, creator_id, claimed_by, status)
        VALUES (?, ?, ?, NULL, 'open')
    """, (str(channel_id), str(guild_id), str(creator_id)))

    conn.commit()
    conn.close()


def update_ticket(channel_id, field, value):
    allowed_fields = ("claimed_by", "status")

    if field not in allowed_fields:
        return

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        f"UPDATE tickets SET {field} = ? WHERE channel_id = ?",
        (str(value), str(channel_id))
    )

    conn.commit()
    conn.close()


def is_staff(member, config):
    if member.guild_permissions.manage_guild:
        return True

    if not config:
        return False

    support_role_id = int(config[0])

    return any(role.id == support_role_id for role in member.roles)


async def create_transcript(channel):
    messages = []

    async for message in channel.history(
        limit=None,
        oldest_first=True
    ):
        timestamp = message.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        author = html.escape(str(message.author))
        content = html.escape(message.content or "")

        attachments = ""

        for attachment in message.attachments:
            url = html.escape(attachment.url, quote=True)
            filename = html.escape(attachment.filename)
            attachments += (
                f'<p>Attachment: <a href="{url}">{filename}</a></p>'
            )

        messages.append(f"""
        <div class="message">
            <strong>{author}</strong>
            <small>{timestamp}</small>
            <p>{content}</p>
            {attachments}
        </div>
        """)

    page = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <title>RoNetwork Ticket Transcript</title>
        <style>
            body {{
                background: #232428;
                color: #ffffff;
                font-family: Arial, sans-serif;
                padding: 25px;
            }}
            h1 {{ color: #7289da; }}
            .message {{
                background: #313338;
                padding: 12px;
                margin: 10px 0;
                border-radius: 8px;
            }}
            small {{ color: #aaaaaa; margin-left: 10px; }}
            p {{ white-space: pre-wrap; }}
            a {{ color: #8ab4f8; }}
        </style>
    </head>
    <body>
        <h1>RoNetwork Ticket Transcript</h1>
        <p>Channel: {html.escape(channel.name)}</p>
        <p>Server: {html.escape(channel.guild.name)}</p>
        {''.join(messages)}
    </body>
    </html>
    """

    return io.BytesIO(page.encode("utf-8"))


class TicketPanelView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.select(
        placeholder="Choose a ticket category...",
        custom_id="ronetwork:ticket_category",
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


class TicketControlView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Claim",
        emoji="🙋",
        style=discord.ButtonStyle.primary,
        custom_id="ronetwork:ticket_claim"
    )
    async def claim(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        await self.cog.claim_ticket(interaction)

    @discord.ui.button(
        label="Close",
        emoji="🔒",
        style=discord.ButtonStyle.danger,
        custom_id="ronetwork:ticket_close"
    )
    async def close(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        await self.cog.close_ticket(interaction)

    @discord.ui.button(
        label="Reopen",
        emoji="🔓",
        style=discord.ButtonStyle.success,
        custom_id="ronetwork:ticket_reopen"
    )
    async def reopen(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):
        await self.cog.reopen_ticket(interaction)


class Tickets(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        initialize_database()

    async def cog_load(self):
        # Register persistent views so buttons keep working after restarts.
        self.bot.add_view(TicketPanelView(self))
        self.bot.add_view(TicketControlView(self))

    @app_commands.command(
        name="ticketsetup",
        description="Set up the RoNetwork ticket panel."
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.describe(
        support_role="Role that can view and manage tickets.",
        ticket_category="Discord category where ticket channels are created.",
        log_channel="Channel where ticket transcripts are sent."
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

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT OR REPLACE INTO ticket_config
            (guild_id, support_role_id, category_id, log_channel_id)
            VALUES (?, ?, ?, ?)
        """, (
            str(interaction.guild.id),
            str(support_role.id),
            str(ticket_category.id),
            str(log_channel.id)
        ))

        conn.commit()
        conn.close()

        embed = discord.Embed(
            title="🎫 RoNetwork Support",
            description=(
                "Need help? Select a category from the dropdown below "
                "to open a private support ticket.\n\n"
                "Our support team will assist you as soon as possible."
            ),
            color=discord.Color.blurple()
        )

        embed.set_footer(text="Powered by RoNetwork")

        await interaction.channel.send(
            embed=embed,
            view=TicketPanelView(self)
        )

        await interaction.response.send_message(
            "Ticket system configured and panel created!",
            ephemeral=True
        )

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
                "The ticket system has not been configured yet.",
                ephemeral=True
            )
            return

        support_role = guild.get_role(int(config[0]))

        if support_role is None:
            await interaction.response.send_message(
                "The configured support role no longer exists.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT channel_id FROM tickets
            WHERE guild_id = ? AND creator_id = ? AND status = 'open'
        """, (str(guild.id), str(interaction.user.id)))

        existing = cursor.fetchone()
        conn.close()

        if existing:
            existing_channel = guild.get_channel(int(existing[0]))

            if existing_channel:
                await interaction.response.send_message(
                    f"You already have an open ticket: {existing_channel.mention}",
                    ephemeral=True
                )
                return

            update_ticket(existing[0], "status", "closed")

        category = guild.get_channel(int(config[1])) if config[1] else None

        if not isinstance(category, discord.CategoryChannel):
            await interaction.response.send_message(
                "The configured ticket category could not be found.",
                ephemeral=True
            )
            return

        safe_name = "".join(
            char.lower() if char.isalnum() else "-"
            for char in interaction.user.name
        ).strip("-")[:30]

        channel_name = f"ticket-{safe_name or interaction.user.id}"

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
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_channels=True,
                attach_files=True
            )
        }

        try:
            channel = await guild.create_text_channel(
                name=channel_name,
                category=category,
                overwrites=overwrites,
                reason=f"Ticket opened by {interaction.user}"
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "I need Manage Channels and View Channels permissions.",
                ephemeral=True
            )
            return

        save_ticket(
            channel.id,
            guild.id,
            interaction.user.id
        )

        labels = {
            "support": "General Support",
            "report": "Player Report",
            "partnership": "Partnership",
            "other": "Other"
        }

        embed = discord.Embed(
            title=f"🎫 {labels.get(ticket_type, 'Support')} Ticket",
            description=(
                f"Hello {interaction.user.mention}!\n\n"
                "Please describe your issue. A member of our support "
                "team will help you shortly.\n\n"
                "Use the buttons below to manage this ticket."
            ),
            color=discord.Color.blurple()
        )

        embed.add_field(
            name="Opened by",
            value=interaction.user.mention
        )

        embed.add_field(
            name="Category",
            value=labels.get(ticket_type, "Other")
        )

        await channel.send(
            content=f"{interaction.user.mention} {support_role.mention}",
            embed=embed,
            view=TicketControlView(self),
            allowed_mentions=discord.AllowedMentions(
                users=True,
                roles=True,
                everyone=False
            )
        )

        await interaction.response.send_message(
            f"Your ticket has been created: {channel.mention}",
            ephemeral=True
        )

    async def claim_ticket(self, interaction):
        ticket = get_ticket(interaction.channel_id)

        if not ticket or ticket[3] != "open":
            await interaction.response.send_message(
                "This is not an open ticket.",
                ephemeral=True
            )
            return

        config = get_config(interaction.guild_id)

        if not is_staff(interaction.user, config):
            await interaction.response.send_message(
                "Only the support team can claim tickets.",
                ephemeral=True
            )
            return

        if ticket[2]:
            await interaction.response.send_message(
                "This ticket has already been claimed.",
                ephemeral=True
            )
            return

        update_ticket(interaction.channel_id, "claimed_by", interaction.user.id)

        await interaction.response.send_message(
            f"🙋 {interaction.user.mention} has claimed this ticket!"
        )

    async def close_ticket(self, interaction):
        ticket = get_ticket(interaction.channel_id)

        if not ticket or ticket[3] != "open":
            await interaction.response.send_message(
                "This ticket is already closed or is not registered.",
                ephemeral=True
            )
            return

        config = get_config(interaction.guild_id)

        is_creator = str(interaction.user.id) == ticket[1]
        if not is_creator and not is_staff(interaction.user, config):
            await interaction.response.send_message(
                "Only the ticket creator or support team can close this ticket.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        transcript = await create_transcript(interaction.channel)

        if config:
            log_channel = interaction.guild.get_channel(int(config[2]))

            if log_channel:
                transcript.seek(0)
                await log_channel.send(
                    content=(
                        f"📁 Transcript for **{interaction.channel.name}** "
                        f"(closed by {interaction.user.mention})"
                    ),
                    file=discord.File(
                        transcript,
                        filename=f"{interaction.channel.name}-transcript.html"
                    )
                )

        creator = interaction.guild.get_member(int(ticket[1]))

        if creator:
            await interaction.channel.set_permissions(
                creator,
                view_channel=True,
                send_messages=False,
                read_message_history=True
            )

        update_ticket(interaction.channel_id, "status", "closed")

        await interaction.channel.edit(
            name=f"closed-{interaction.channel.name}"[:100]
        )

        embed = discord.Embed(
            title="🔒 Ticket Closed",
            description=(
                f"This ticket was closed by {interaction.user.mention}.\n"
                "A transcript has been generated if the log channel is available."
            ),
            color=discord.Color.red()
        )

        await interaction.channel.send(
            embed=embed,
            view=TicketControlView(self)
        )

        await interaction.followup.send(
            "Ticket closed and transcript processed.",
            ephemeral=True
        )

    async def reopen_ticket(self, interaction):
        ticket = get_ticket(interaction.channel_id)

        if not ticket or ticket[3] != "closed":
            await interaction.response.send_message(
                "This ticket is not closed.",
                ephemeral=True
            )
            return

        config = get_config(interaction.guild_id)

        if not is_staff(interaction.user, config):
            await interaction.response.send_message(
                "Only the support team can reopen tickets.",
                ephemeral=True
            )
            return

        creator = interaction.guild.get_member(int(ticket[1]))

        if creator:
            await interaction.channel.set_permissions(
                creator,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True
            )

        update_ticket(interaction.channel_id, "status", "open")

        old_name = interaction.channel.name
        if old_name.startswith("closed-"):
            old_name = old_name[7:]

        await interaction.channel.edit(name=old_name)

        await interaction.response.send_message(
            f"🔓 Ticket reopened by {interaction.user.mention}!"
        )


async def setup(bot):
    await bot.add_cog(Tickets(bot))
 so this is my ticket script but there is a problem when i create the ticket it works but when i click on the close button it only says ticket is closed but i want it also like that when i clikc on that the ticket removes it self like the channel