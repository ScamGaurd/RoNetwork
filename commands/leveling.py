import asyncio
import os
import aiohttp
from urllib.parse import urlsplit

import discord
from discord.ext import commands
from discord import app_commands

import sqlite3
import random


DATABASE = "ronetwork.db"

XP_MIN = 15
XP_MAX = 25
XP_COOLDOWN = 60


# ==========================================
# DATABASE
# ==========================================

def get_connection():
    return sqlite3.connect(DATABASE)


def initialize_database():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS leveling_config (
            guild_id TEXT PRIMARY KEY,
            enabled INTEGER DEFAULT 1,
            xp_min INTEGER DEFAULT 15,
            xp_max INTEGER DEFAULT 25,
            xp_cooldown INTEGER DEFAULT 60,
            reward_channel_id TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_levels (
            guild_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            xp INTEGER DEFAULT 0,
            level INTEGER DEFAULT 0,
            PRIMARY KEY (guild_id, user_id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS level_rewards (
            guild_id TEXT NOT NULL,
            level INTEGER NOT NULL,
            role_id TEXT NOT NULL,
            PRIMARY KEY (guild_id, level)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS leveling_permissions (
            guild_id TEXT PRIMARY KEY,
            permission_type TEXT NOT NULL DEFAULT 'administrator',
            role_id TEXT
        )
    """)

    conn.commit()
    conn.close()


# ==========================================
# XP CALCULATIONS
# ==========================================

def xp_needed(level):
    return 100 * (level + 1) ** 2


def total_xp_from_level(level, xp):
    total = xp

    for current_level in range(level):
        total += xp_needed(current_level)

    return total


def calculate_level(total_xp):
    level = 0

    while total_xp >= xp_needed(level):
        total_xp -= xp_needed(level)
        level += 1

    return level, total_xp


# ==========================================
# LEVEL REWARD ROLES
# ==========================================

async def give_reward_roles(guild, member, level):
    base = (os.getenv("RONETWORK_DASHBOARD_URL") or "").strip().rstrip("/")
    key = (os.getenv("RONETWORK_SYNC_KEY") or "").strip()
    if base or key:
        parsed = urlsplit(base)
        if (not key or parsed.scheme != "https" or not parsed.netloc
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            print("Level rewards: configure an HTTPS dashboard URL and sync key.")
            return
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    f"{base}/internal/level-rewards/{guild.id}",
                    headers={"Authorization": "Bearer " + key},
                    allow_redirects=False
                ) as response:
                    if response.status != 200:
                        print(f"Level rewards dashboard returned HTTP {response.status}.")
                        return
                    data = await response.json()
            role_ids = [int(r["role_id"]) for r in data["rewards"] if int(r["level"]) <= level]
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError) as error:
            print(f"Level rewards sync failed: {type(error).__name__}")
            return
    else:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT role_id FROM level_rewards WHERE guild_id = ? AND level <= ?",
                (str(guild.id), level)
            ).fetchall()
        role_ids = [int(row[0]) for row in rows]
    roles = []
    for role_id in role_ids:
        role = guild.get_role(role_id)
        if role and role not in member.roles:
            roles.append(role)
    if not roles:
        return
    try:
        await member.add_roles(*roles, reason="RoNetwork level reward")
    except discord.Forbidden:
        print("Cannot assign level reward roles: check Manage Roles and role hierarchy.")
    except discord.HTTPException as error:
        print(f"Could not assign reward roles: {error}")


# ==========================================
# PERMISSION SYSTEM
# ==========================================

async def can_manage_leveling(interaction):
    if not interaction.guild or not isinstance(
        interaction.user, discord.Member
    ):
        return False

    guild = interaction.guild
    member = interaction.user

    # Server owner always has access.
    if guild.owner_id == member.id:
        return True

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT permission_type, role_id
        FROM leveling_permissions
        WHERE guild_id = ?
    """, (str(guild.id),))

    result = cursor.fetchone()
    conn.close()

    # Default permission if dashboard has not configured anything.
    permission_type, role_id = (
        result if result else ("administrator", None)
    )

    permissions = member.guild_permissions

    if permission_type == "owner":
        return False

    if permission_type == "administrator":
        return permissions.administrator

    if permission_type == "manage_guild":
        return permissions.manage_guild

    if permission_type == "manage_messages":
        return permissions.manage_messages

    if permission_type == "custom_role":
        if not role_id:
            return False

        return any(role.id == int(role_id) for role in member.roles)

    return False


async def check_leveling_permission(interaction):
    allowed = await can_manage_leveling(interaction)

    if not allowed:
        message = (
            "❌ You don't have permission to manage the leveling system."
        )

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

    return allowed


# ==========================================
# LEVELING COG
# ==========================================

class Leveling(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self.cooldowns = {}

    async def cog_load(self):
        initialize_database()
        print("RoNetwork leveling database initialized!")
        asyncio.create_task(self.check_reward_sync())

    async def check_reward_sync(self):
        await self.bot.wait_until_ready()
        base = (os.getenv("RONETWORK_DASHBOARD_URL") or "").strip().rstrip("/")
        key = (os.getenv("RONETWORK_SYNC_KEY") or "").strip()
        parsed = urlsplit(base)
        if not key or parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            print("Reward sync check: missing key or invalid HTTPS dashboard URL.")
            return
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                for guild in self.bot.guilds:
                    async with session.get(f"{base}/internal/level-rewards/{guild.id}",
                            headers={"Authorization": "Bearer " + key}, allow_redirects=False) as response:
                        if response.status != 200:
                            print(f"Reward sync check: guild {guild.id} HTTP {response.status}.")
                            continue
                        rewards = (await response.json())["rewards"]
                    me = guild.me
                    manageable = sum(1 for reward in rewards if me and (role := guild.get_role(int(reward["role_id"])))
                                     and not role.managed and role < me.top_role and me.guild_permissions.manage_roles)
                    print(f"Reward sync check: guild {guild.id} OK; {len(rewards)} rewards, {manageable} manageable.")
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError) as error:
            print(f"Reward sync check failed: {type(error).__name__}.")


    # ======================================
    # MESSAGE XP
    # ======================================

    @commands.Cog.listener()
    async def on_message(self, message):

        if message.author.bot or not message.guild:
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT enabled, xp_min, xp_max, xp_cooldown
            FROM leveling_config
            WHERE guild_id = ?
        """, (str(message.guild.id),))

        config = cursor.fetchone()

        if config is None:
            enabled, xp_min, xp_max, cooldown = (
                1, XP_MIN, XP_MAX, XP_COOLDOWN
            )
        else:
            enabled, xp_min, xp_max, cooldown = config

        if not enabled:
            conn.close()
            return

        xp_min = max(1, int(xp_min))
        xp_max = max(xp_min, int(xp_max))
        cooldown = max(0, int(cooldown))

        key = (message.guild.id, message.author.id)
        now = discord.utils.utcnow().timestamp()

        if now - self.cooldowns.get(key, 0) < cooldown:
            conn.close()
            return

        earned = random.randint(xp_min, xp_max)

        cursor.execute("""
            INSERT OR IGNORE INTO user_levels
            (guild_id, user_id, xp, level)
            VALUES (?, ?, 0, 0)
        """, (str(message.guild.id), str(message.author.id)))

        cursor.execute("""
            SELECT xp, level FROM user_levels
            WHERE guild_id = ? AND user_id = ?
        """, (str(message.guild.id), str(message.author.id)))

        xp, old_level = cursor.fetchone()

        total_xp = total_xp_from_level(old_level, xp)
        total_xp += earned

        new_level, remaining_xp = calculate_level(total_xp)

        cursor.execute("""
            UPDATE user_levels
            SET xp = ?, level = ?
            WHERE guild_id = ? AND user_id = ?
        """, (
            remaining_xp,
            new_level,
            str(message.guild.id),
            str(message.author.id)
        ))

        conn.commit()
        conn.close()

        self.cooldowns[key] = now

        if new_level > old_level:

            await give_reward_roles(
                message.guild,
                message.author,
                new_level
            )

            embed = discord.Embed(
                title="🎉 Level Up!",
                description=(
                    f"Congratulations {message.author.mention}!\n"
                    f"You reached **Level {new_level}**!"
                ),
                color=discord.Color.gold()
            )

            embed.set_thumbnail(
                url=message.author.display_avatar.url
            )

            await message.channel.send(embed=embed)

    # ======================================
    # RANK COMMAND
    # ======================================

    @app_commands.command(
        name="rank",
        description="Check your level and XP"
    )
    @app_commands.describe(
        member="The member whose rank you want to check"
    )
    async def rank(
        self,
        interaction: discord.Interaction,
        member: discord.Member = None
    ):

        if not interaction.guild:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True
            )
            return

        member = member or interaction.user

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT xp, level FROM user_levels
            WHERE guild_id = ? AND user_id = ?
        """, (str(interaction.guild_id), str(member.id)))

        result = cursor.fetchone()
        conn.close()

        xp, level = result if result else (0, 0)
        needed = xp_needed(level)

        percentage = int((xp / needed) * 100)
        filled = int(percentage / 10)

        progress_bar = "🟩" * filled + "⬛" * (10 - filled)

        embed = discord.Embed(
            title=f"{member.display_name}'s Rank",
            color=discord.Color.blurple()
        )

        embed.set_thumbnail(
            url=member.display_avatar.url
        )

        embed.add_field(
            name="Level",
            value=str(level),
            inline=True
        )

        embed.add_field(
            name="XP",
            value=f"{xp} / {needed}",
            inline=True
        )

        embed.add_field(
            name="Progress",
            value=f"{progress_bar} {percentage}%",
            inline=False
        )

        await interaction.response.send_message(embed=embed)

    # ======================================
    # LEADERBOARD COMMAND
    # ======================================

    @app_commands.command(
        name="leaderboard",
        description="Show the server XP leaderboard"
    )
    async def leaderboard(self, interaction: discord.Interaction):

        if not interaction.guild:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True
            )
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT user_id, level, xp
            FROM user_levels
            WHERE guild_id = ?
            ORDER BY level DESC, xp DESC
            LIMIT 10
        """, (str(interaction.guild_id),))

        results = cursor.fetchall()
        conn.close()

        if not results:
            await interaction.response.send_message(
                "Nobody has earned XP yet!"
            )
            return

        lines = []

        for position, (user_id, level, xp) in enumerate(
            results, start=1
        ):
            lines.append(
                f"**{position}.** <@{user_id}> "
                f"— Level {level} ({xp} XP)"
            )

        embed = discord.Embed(
            title="🏆 RoNetwork Leaderboard",
            description="\n".join(lines),
            color=discord.Color.gold()
        )

        await interaction.response.send_message(embed=embed)

    # ======================================
    # ADD XP COMMAND
    # ======================================

    @app_commands.command(
        name="addxp",
        description="Give XP to a member"
    )
    @app_commands.describe(
        member="Member receiving XP",
        amount="Amount of XP to add"
    )
    async def addxp(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: app_commands.Range[int, 1, 1000000]
    ):

        if not await check_leveling_permission(interaction):
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT OR IGNORE INTO user_levels
            (guild_id, user_id, xp, level)
            VALUES (?, ?, 0, 0)
        """, (str(interaction.guild_id), str(member.id)))

        cursor.execute("""
            SELECT xp, level FROM user_levels
            WHERE guild_id = ? AND user_id = ?
        """, (str(interaction.guild_id), str(member.id)))

        xp, level = cursor.fetchone()

        total_xp = total_xp_from_level(level, xp) + amount
        new_level, remaining_xp = calculate_level(total_xp)

        cursor.execute("""
            UPDATE user_levels
            SET xp = ?, level = ?
            WHERE guild_id = ? AND user_id = ?
        """, (
            remaining_xp,
            new_level,
            str(interaction.guild_id),
            str(member.id)
        ))

        conn.commit()
        conn.close()

        await give_reward_roles(
            interaction.guild,
            member,
            new_level
        )

        await interaction.response.send_message(
            f"✅ Added **{amount} XP** to {member.mention}.\n"
            f"New level: **{new_level}**.",
            ephemeral=True
        )

    # ======================================
    # REMOVE XP COMMAND
    # ======================================

    @app_commands.command(
        name="removexp",
        description="Remove XP from a member"
    )
    @app_commands.describe(
        member="Member losing XP",
        amount="Amount of XP to remove"
    )
    async def removexp(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: app_commands.Range[int, 1, 1000000]
    ):

        if not await check_leveling_permission(interaction):
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT xp, level FROM user_levels
            WHERE guild_id = ? AND user_id = ?
        """, (str(interaction.guild_id), str(member.id)))

        result = cursor.fetchone()

        if not result:
            conn.close()

            await interaction.response.send_message(
                "That member has no XP record yet.",
                ephemeral=True
            )
            return

        xp, level = result

        total_xp = total_xp_from_level(level, xp)
        total_xp = max(0, total_xp - amount)

        new_level, remaining_xp = calculate_level(total_xp)

        cursor.execute("""
            UPDATE user_levels
            SET xp = ?, level = ?
            WHERE guild_id = ? AND user_id = ?
        """, (
            remaining_xp,
            new_level,
            str(interaction.guild_id),
            str(member.id)
        ))

        conn.commit()
        conn.close()

        await interaction.response.send_message(
            f"✅ Removed **{amount} XP** from {member.mention}.\n"
            f"New level: **{new_level}**.",
            ephemeral=True
        )

    # ======================================
    # SET LEVEL COMMAND
    # ======================================

    @app_commands.command(
        name="setlevel",
        description="Set a member's level"
    )
    @app_commands.describe(
        member="Member whose level you want to change",
        level="New level"
    )
    async def setlevel(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        level: app_commands.Range[int, 0, 100000]
    ):

        if not await check_leveling_permission(interaction):
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT OR REPLACE INTO user_levels
            (guild_id, user_id, xp, level)
            VALUES (?, ?, 0, ?)
        """, (
            str(interaction.guild_id),
            str(member.id),
            level
        ))

        conn.commit()
        conn.close()

        await give_reward_roles(
            interaction.guild,
            member,
            level
        )

        await interaction.response.send_message(
            f"✅ Set {member.mention}'s level to **{level}**.",
            ephemeral=True
        )

    # ======================================
    # RESET LEVEL COMMAND
    # ======================================

    @app_commands.command(
        name="resetlevel",
        description="Reset a member's XP and level"
    )
    @app_commands.describe(
        member="Member whose progress you want to reset"
    )
    async def resetlevel(
        self,
        interaction: discord.Interaction,
        member: discord.Member
    ):

        if not await check_leveling_permission(interaction):
            return

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            DELETE FROM user_levels
            WHERE guild_id = ? AND user_id = ?
        """, (str(interaction.guild_id), str(member.id)))

        conn.commit()
        conn.close()

        await interaction.response.send_message(
            f"✅ Reset {member.mention}'s XP and level to zero.",
            ephemeral=True
        )


# ==========================================
# LOAD EXTENSION
# ==========================================

async def setup(bot):
    await bot.add_cog(Leveling(bot))
