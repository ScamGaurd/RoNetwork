"""RoNetwork Auto Moderation. dashboard.py imports the database code from here."""
import json
import logging
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from datetime import timedelta
from urllib.parse import urlparse

import discord
from discord.ext import commands

DB = "ronetwork.db"
TABLE = "automod_settings"
log = logging.getLogger("ronetwork.automod")

TOGGLES = ("enabled", "anti_links", "bad_words_enabled", "mass_mentions", "anti_raid")
LISTS = ("link_channels", "bad_words", "bad_word_allowed_channels")
COLUMNS = {
    **{name: "INTEGER NOT NULL DEFAULT 0" for name in TOGGLES},
    **{name: "TEXT NOT NULL DEFAULT '[]'" for name in LISTS},
    "min_account_age": "INTEGER NOT NULL DEFAULT 7",
    "quarantine_role_id": "TEXT",
    "log_channel_id": "TEXT",
}


def connect():
    connection = sqlite3.connect(DB, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    """Create the table and add missing columns. Never deletes data."""
    with closing(connect()) as db, db:
        db.execute(f"CREATE TABLE IF NOT EXISTS {TABLE} (guild_id TEXT PRIMARY KEY)")
        existing = {row["name"] for row in db.execute(f"PRAGMA table_info({TABLE})")}
        for name, kind in COLUMNS.items():
            if name not in existing:
                db.execute(f"ALTER TABLE {TABLE} ADD COLUMN {name} {kind}")


def load_settings(guild_id):
    with closing(connect()) as db:
        row = db.execute(
            f"SELECT * FROM {TABLE} WHERE guild_id = ?", (str(guild_id),)
        ).fetchone()
    settings = dict(row) if row else {name: 0 for name in TOGGLES}
    for name in LISTS:
        settings[name] = json.loads(settings.get(name) or "[]")
    settings.setdefault("min_account_age", 7)
    settings.setdefault("quarantine_role_id", None)
    settings.setdefault("log_channel_id", None)
    return settings


def save_settings(guild_id, settings):
    names = list(COLUMNS)
    values = [json.dumps(settings[n]) if n in LISTS else settings[n] for n in names]
    with closing(connect()) as db, db:
        db.execute(
            f"INSERT INTO {TABLE} (guild_id, {', '.join(names)}) "
            f"VALUES ({', '.join('?' * (len(names) + 1))}) "
            f"ON CONFLICT(guild_id) DO UPDATE SET "
            + ", ".join(f"{n} = excluded.{n}" for n in names),
            [str(guild_id), *values],
        )


LINK = re.compile(
    r"(?:https?://|www\.)[^\s<>()\[\]|]+"
    r"|(?<![\w@.-])(?:[a-z0-9-]+\.)+"
    r"(?:com|net|org|gg|io|co|xyz|me|ru|info|tv|app|dev|ly|be|nl|fr|uk|de|link|shop|site|online)"
    r"(?![\w-])(?:[/?#:@][^\s<>()\[\]|]*)?",
    re.IGNORECASE,
)


def is_invite(link):
    link = link.rstrip(".,!?:;'\"*_~`")
    if "://" not in link:
        link = "https://" + link
    try:
        url = urlparse(link)
        if url.username is not None or url.port is not None:
            return False
        host = (url.hostname or "").removeprefix("www.")
    except ValueError:
        return False
    if host == "discord.gg":
        return re.fullmatch(r"/[A-Za-z0-9-]+/?", url.path) is not None
    if host == "discord.com":
        return re.fullmatch(r"/invite/[A-Za-z0-9-]+/?", url.path) is not None
    return False


def has_blocked_link(text):
    return any(not is_invite(match.group()) for match in LINK.finditer(text))


def has_bad_word(text, words):
    """Whole words and phrases only, ignoring capitals and extra spaces."""
    clean = unicodedata.normalize("NFKC", text).casefold()
    for word in words:
        parts = unicodedata.normalize("NFKC", word).casefold().split()
        if parts and re.search(r"(?<!\w)" + r"\s+".join(map(re.escape, parts)) + r"(?!\w)", clean):
            return True
    return False


class AutoMod(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.last_mass_mention = {}  # one shared cooldown per server

    async def send_log(self, guild, settings, action, member, reason, channel=None):
        channel_id = settings.get("log_channel_id")
        if not channel_id:
            return
        try:
            target = guild.get_channel(int(channel_id))
            if target is None:
                log.warning("Log channel missing in server %s", guild.id)
                return
            embed = discord.Embed(title=action, description=reason,
                                  color=0x7954E8, timestamp=discord.utils.utcnow())
            embed.add_field(name="Member", value=f"{member.mention} ({member.id})")
            if channel:
                embed.add_field(name="Channel", value=channel.mention)
            await target.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("Could not send moderation log")

    async def check_message(self, message, edited=False):
        if not message.guild or message.author.bot or message.webhook_id:
            return
        try:
            settings = load_settings(message.guild.id)
            if not settings["enabled"]:
                return
            channel = message.channel
            # Threads and forum posts follow their parent channel's settings.
            ids = {str(channel.id), str(getattr(channel, "parent_id", None))}
            reasons = []
            if settings["anti_links"] and not ids & set(settings["link_channels"]):
                if has_blocked_link(message.content):
                    reasons.append("Blocked link")
            if settings["bad_words_enabled"] and not ids & set(settings["bad_word_allowed_channels"]):
                if has_bad_word(message.content, settings["bad_words"]):
                    reasons.append("Bad word detected")

            if settings["mass_mentions"] and re.search(r"@(everyone|here)", message.content):
                perms = channel.permissions_for(message.author)
                if not (perms.manage_messages or perms.administrator):
                    reasons.append("Unauthorized mass mention")
                elif not edited and not reasons:
                    now = time.monotonic()
                    last = self.last_mass_mention.get(message.guild.id)
                    if last is not None and now - last < 60:
                        reasons.append("Mass mention during the 60-second server cooldown")
                    else:
                        self.last_mass_mention[message.guild.id] = now
                        await self.send_log(message.guild, settings, "Mass mention used",
                                            message.author, "Moderator mass mention", channel)

            if not reasons:
                return
            action = "Message deleted"
            try:
                await message.delete()
            except discord.NotFound:
                return
            except discord.HTTPException as error:
                action = "Could not delete message"
                log.warning("Delete failed: %s", error)
            await self.send_log(message.guild, settings, action, message.author,
                                ", ".join(reasons), channel)
        except Exception:
            log.exception("Auto Moderation message check failed")

    @commands.Cog.listener()
    async def on_message(self, message):
        await self.check_message(message)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        await self.check_message(payload.message, edited=True)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if member.bot:
            return
        try:
            settings = load_settings(member.guild.id)
            if not (settings["enabled"] and settings["anti_raid"]):
                return
            age = discord.utils.utcnow() - member.created_at
            if age >= timedelta(days=settings["min_account_age"]):
                return
            role_id = settings["quarantine_role_id"]
            role = member.guild.get_role(int(role_id)) if role_id else None
            action = "Quarantine failed"
            reason = f"Account is {age.days} days old (minimum {settings['min_account_age']})."
            if role is None:
                reason += " The quarantine role is missing."
            else:
                try:
                    await member.add_roles(role, reason="RoNetwork anti-raid")
                    action = "Member quarantined"
                except discord.HTTPException:
                    reason += " Check Manage Roles and that the bot's role is above this role."
            await self.send_log(member.guild, settings, action, member, reason)
        except Exception:
            log.exception("Anti-raid check failed")


async def setup(bot):
    init_db()
    await bot.add_cog(AutoMod(bot))
