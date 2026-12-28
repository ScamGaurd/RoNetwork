import os
import re
import sqlite3
import secrets
import hmac
import requests

from urllib.parse import urlencode
from flask import (
    Flask, redirect, request, session,
<<<<<<< HEAD
    render_template, render_template_string, url_for, abort
=======
    render_template, url_for, abort
>>>>>>> 6a63b6be0efc0c7eb24f02ffe44377b317e8da38
)
from dotenv import load_dotenv
from commands.automod import init_db, load_settings, save_settings

load_dotenv()

app = Flask(__name__)

app.secret_key = os.getenv("DASHBOARD_SECRET")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET")
BOT_TOKEN = (os.getenv("DISCORD_TOKEN") or "").strip()
REDIRECT_URI = os.getenv("DASHBOARD_REDIRECT_URI", "").strip()

API = "https://discord.com/api/v10"
DB = "ronetwork.db"

if not all([app.secret_key, CLIENT_ID, CLIENT_SECRET, BOT_TOKEN]):
    raise RuntimeError("Missing dashboard settings in .env")

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax"
)


<<<<<<< HEAD
def database():
=======
def database():
    connection = sqlite3.connect(DB)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    with database() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS guild_config (
                guild_id TEXT PRIMARY KEY,
                welcome_enabled INTEGER DEFAULT 0,
                welcome_channel_id TEXT,
                welcome_message TEXT DEFAULT
                'Welcome {user} to {server}!'
            )
        """)

        # This schema is compatible with commands/tickets.py.
        db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_config (
                guild_id TEXT PRIMARY KEY,
                support_role_id TEXT NOT NULL,
                category_id TEXT,
                log_channel_id TEXT NOT NULL
            )
        """)

        # Add dashboard-specific columns to an existing ticket_config table.
        columns = {
            row["name"]
            for row in db.execute("PRAGMA table_info(ticket_config)").fetchall()
        }
        if "panel_channel_id" not in columns:
            db.execute(
                "ALTER TABLE ticket_config ADD COLUMN panel_channel_id TEXT"
            )
        if "panel_message_id" not in columns:
            db.execute(
                "ALTER TABLE ticket_config ADD COLUMN panel_message_id TEXT"
            )

        # Leveling tables share the schema used by commands/leveling.py.
        db.execute("""
            CREATE TABLE IF NOT EXISTS leveling_config (
                guild_id TEXT PRIMARY KEY,
                enabled INTEGER DEFAULT 1,
                xp_min INTEGER DEFAULT 15,
                xp_max INTEGER DEFAULT 25,
                xp_cooldown INTEGER DEFAULT 60,
                reward_channel_id TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS level_rewards (
                guild_id TEXT NOT NULL,
                level INTEGER NOT NULL,
                role_id TEXT NOT NULL,
                PRIMARY KEY (guild_id, level)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS leveling_permissions (
                guild_id TEXT PRIMARY KEY,
                permission_type TEXT NOT NULL DEFAULT 'administrator',
                role_id TEXT
            )
        """)


def discord_request(method, path, token, payload=None):
    response = requests.request(
        method,
        API + path,
        headers={
            "Authorization": token,
            "Content-Type": "application/json"
        },
        json=payload,
        timeout=15
    )
    response.raise_for_status()
    if response.content:
        return response.json()
    return {}


def discord_get(path, token):
    return discord_request("GET", path, token)


def user_guilds():
    token = session.get("access_token")
    if not token:
        return []
    return discord_get("/users/@me/guilds?with_counts=true", "Bearer " + token)


def can_manage(guild):
    permissions = int(guild.get("permissions", 0))
    return bool(permissions & (8 | 32))


def bot_is_in_guild(guild_id):
    """Check whether Asyrthic+ can access the Discord server."""
    try:
        response = requests.get(
            f"{API}/guilds/{guild_id}",
            headers={"Authorization": "Bot " + BOT_TOKEN},
            timeout=15
        )

        if response.status_code == 200:
            return True

        if response.status_code in (403, 404):
            return False

        response.raise_for_status()
        return False

    except requests.RequestException as error:
        print(f"Discord request failed: {type(error).__name__}")
        raise

def authorized_guild(guild_id):
    for guild in user_guilds():
        if (
            guild["id"] == guild_id
            and can_manage(guild)
            and bot_is_in_guild(guild_id)
        ):
            return guild
    abort(403)


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@app.get("/internal/welcome-config/<int:guild_id>")
def shared_welcome_config(guild_id):
    key = (os.getenv("RONETWORK_SYNC_KEY") or "").strip()
    supplied = request.headers.get("Authorization", "")
    if not key or not hmac.compare_digest(supplied.encode(), ("Bearer " + key).encode()):
        abort(403)
    with database() as db:
        row = db.execute(
            "SELECT welcome_enabled, welcome_channel_id, welcome_message FROM guild_config WHERE guild_id = ?",
            (str(guild_id),)
        ).fetchone()
    if row is None:
        return {"config": None}
    return {"config": {"enabled": bool(row["welcome_enabled"]),
                       "channel_id": row["welcome_channel_id"], "message": row["welcome_message"]}}


@app.get("/internal/level-rewards/<int:guild_id>")
def shared_level_rewards(guild_id):
    key = (os.getenv("RONETWORK_SYNC_KEY") or "").strip()
    supplied = request.headers.get("Authorization", "")
    if not key or not hmac.compare_digest(supplied.encode(), ("Bearer " + key).encode()):
        abort(403)
    with database() as db:
        rows = db.execute(
            "SELECT level, role_id FROM level_rewards WHERE guild_id = ? ORDER BY level",
            (str(guild_id),)
        ).fetchall()
    return {"rewards": [{"level": row["level"], "role_id": str(row["role_id"])} for row in rows]}


def publish_ticket_panel(guild_id, panel_channel_id, old_message_id=None):
    """Create or update the dropdown panel using the bot's Discord API token."""
    payload = {
        "embeds": [{
            "title": "🎫 Asyrthic+ Support",
            "description": (
                "Need help? Select a category below to open a private support "
                "ticket. Our support team will assist you as soon as possible."
            ),
            "color": 5793266,
            "footer": {"text": "Powered by Asyrthic+"}
        }],
        "components": [{
            "type": 1,
            "components": [{
                "type": 3,
                "custom_id": "ronetwork:ticket_category",
                "placeholder": "Choose a ticket category...",
                "min_values": 1,
                "max_values": 1,
                "options": [
                    {
                        "label": "General Support",
                        "value": "support",
                        "description": "Get help with something.",
                        "emoji": {"name": "🎫"}
                    },
                    {
                        "label": "Player Report",
                        "value": "report",
                        "description": "Report a player or member.",
                        "emoji": {"name": "🚨"}
                    },
                    {
                        "label": "Partnership",
                        "value": "partnership",
                        "description": "Ask about partnerships.",
                        "emoji": {"name": "🤝"}
                    },
                    {
                        "label": "Other",
                        "value": "other",
                        "description": "Something else.",
                        "emoji": {"name": "💬"}
                    }
                ]
            }]
        }]
    }

    if old_message_id:
        try:
            result = discord_request(
                "PATCH",
                f"/channels/{panel_channel_id}/messages/{old_message_id}",
                "Bot " + BOT_TOKEN,
                payload
            )
            return result["id"]
        except requests.HTTPError as error:
            if error.response is None or error.response.status_code != 404:
                raise
            # The saved message may have been deleted or be in another channel.
            # Continue below to publish a new panel in the selected channel.

    result = discord_request(
        "POST",
        f"/channels/{panel_channel_id}/messages",
        "Bot " + BOT_TOKEN,
        payload
    )
    return result["id"]




def feature_status(guild_id):
    """Which features are switched on, for the server cards."""
    with database() as db:
        welcome = db.execute(
            "SELECT welcome_enabled FROM guild_config WHERE guild_id = ?", (guild_id,)
        ).fetchone()
        tickets = db.execute(
            "SELECT panel_message_id FROM ticket_config WHERE guild_id = ?", (guild_id,)
        ).fetchone()
        leveling = db.execute(
            "SELECT enabled FROM leveling_config WHERE guild_id = ?", (guild_id,)
        ).fetchone()
    return [
        ("Welcome", bool(welcome and welcome[0])),
        ("Tickets", bool(tickets and tickets[0])),
        ("Leveling", bool(leveling[0]) if leveling else True),
        ("Automod", bool(load_settings(guild_id)["enabled"])),
    ]


def privacy_contact():
    value = (os.getenv("RONETWORK_PRIVACY_CONTACT") or "Asyrthicsupport@gmail.com").strip()
    pattern = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    return value if re.fullmatch(pattern, value) else None


@app.get("/privacy")
def privacy_policy():
    return render_template("privacy.html", contact=privacy_contact(), policy_date="December 27, 2026")


@app.get("/terms")
def terms_of_service():
    return render_template("terms.html", contact=privacy_contact(), policy_date="December 27, 2026")


@app.get("/pricing")
def pricing():
    sku = (os.getenv("RONETWORK_PREMIUM_SKU_ID") or "").strip()
    store_url = None
    if CLIENT_ID and CLIENT_ID.isascii() and CLIENT_ID.isdigit() and sku.isascii() and sku.isdigit() and int(sku) > 0:
        store_url = f"https://discord.com/application-directory/{CLIENT_ID}/store/{sku}"
    return render_template("dashboard.html", page="pricing", user=session.get("user"), premium_store_url=store_url)


@app.route("/")
def home():
    notice = session.pop("notice", None)

    if "access_token" not in session:
        return render_template("dashboard.html", page="login", user=None, notice=notice
        )

    try:
        guilds = []
        for guild in user_guilds():
            if not can_manage(guild):
                continue

            guild["installed"] = bot_is_in_guild(guild["id"])

            if guild["installed"]:
                guild["features"] = feature_status(guild["id"])

            guilds.append(guild)

        # Servers that already have the bot come first.
        guilds.sort(key=lambda g: (not g["installed"], g["name"].lower()))

        return render_template("dashboard.html",
            page="servers",
            user=session.get("user"),
            guilds=guilds,
            client_id=CLIENT_ID,
            notice=notice
        )

    except requests.RequestException as error:
        print(f"Discord request failed: {type(error).__name__}")

        return (
            "Discord is temporarily unavailable. "
            "Your login is saved. Please refresh in a moment.",
            503
        )


@app.route("/login")
def login():
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state

    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "identify guilds",
        "state": state
    }

    return redirect(
        "https://discord.com/oauth2/authorize?" + urlencode(params)
    )


@app.route("/callback")
def callback():
    if request.args.get("error"):
        return "Discord login was cancelled.", 400

    state = request.args.get("state", "")
    expected = session.pop("oauth_state", "")

    if not expected or not hmac.compare_digest(state, expected):
        abort(403)

    code = request.args.get("code")
    if not code:
        abort(400)

    response = requests.post(
        API + "/oauth2/token",
        data={
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=15
    )
    response.raise_for_status()
    token = response.json()["access_token"]

    user = discord_get("/users/@me", "Bearer " + token)

    session.clear()
    session["access_token"] = token
    session["user"] = user
    session["csrf"] = secrets.token_urlsafe(32)

    return redirect(url_for("home"))


@app.route("/server/<guild_id>", methods=["GET", "POST"])
def guild_dashboard(guild_id):
    guild = authorized_guild(guild_id)

    all_channels = discord_get(
        f"/guilds/{guild_id}/channels",
        "Bot " + BOT_TOKEN
    )
    roles = discord_get(
        f"/guilds/{guild_id}/roles",
        "Bot " + BOT_TOKEN
    )

    text_channels = [
        channel for channel in all_channels
        if channel.get("type") in (0, 5)
    ]
    category_channels = [
        channel for channel in all_channels
        if channel.get("type") == 4
    ]
    roles = [
        role for role in roles
        if role.get("name") != "@everyone"
    ]

    # Text, voice, announcement and forum channels.
    automod_channels = [
        channel for channel in all_channels
        if channel.get("type") in (0, 2, 5, 15)
    ]

    with database() as db:
        row = db.execute(
            "SELECT * FROM guild_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()
        ticket_row = db.execute(
            "SELECT * FROM ticket_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()
        leveling_row = db.execute(
            "SELECT * FROM leveling_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()
        permissions_row = db.execute(
            "SELECT * FROM leveling_permissions WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()
        reward_rows = db.execute(
            "SELECT level, role_id FROM level_rewards WHERE guild_id = ? ORDER BY level",
            (guild_id,)
        ).fetchall()

    config = dict(row) if row else {
        "welcome_enabled": 0,
        "welcome_channel_id": None,
        "welcome_message": "Welcome {user} to {server}!"
    }
    ticket_config = dict(ticket_row) if ticket_row else None
    leveling_config = dict(leveling_row) if leveling_row else {
        "enabled": 1,
        "xp_min": 15,
        "xp_max": 25,
        "xp_cooldown": 60,
        "reward_channel_id": None
    }
    leveling_permissions = dict(permissions_row) if permissions_row else {
        "permission_type": "administrator",
        "role_id": None
    }
    role_names = {str(role["id"]): role["name"] for role in roles}
    level_rewards = [
        {
            "level": reward["level"],
            "role_id": reward["role_id"],
            "role_name": role_names.get(str(reward["role_id"]), "Deleted role")
        }
        for reward in reward_rows
    ]

    if request.method == "POST":
        submitted = request.form.get("csrf", "")
        if not hmac.compare_digest(submitted, session.get("csrf", "")):
            abort(403)

        form_type = request.form.get("form_type")

        if form_type == "welcome":
            enabled = 1 if request.form.get("enabled") == "on" else 0
            channel_id = request.form.get("channel_id", "")
            message = request.form.get("message", "").strip()

            valid_channels = {str(c["id"]) for c in text_channels}
            if channel_id not in valid_channels:
                abort(400, "Please select a valid welcome channel.")
            if not message or len(message) > 1800:
                abort(400, "Message must contain 1-1800 characters.")

            with database() as db:
                db.execute("""
                    INSERT INTO guild_config
                    (guild_id, welcome_enabled, welcome_channel_id, welcome_message)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id) DO UPDATE SET
                        welcome_enabled = excluded.welcome_enabled,
                        welcome_channel_id = excluded.welcome_channel_id,
                        welcome_message = excluded.welcome_message
                """, (guild_id, enabled, channel_id, message))

            session["notice"] = "Welcome settings saved."
            return redirect(url_for("guild_dashboard", guild_id=guild_id))

        if form_type == "tickets":
            support_role_id = request.form.get("support_role_id", "")
            category_id = request.form.get("category_id", "")
            log_channel_id = request.form.get("log_channel_id", "")
            panel_channel_id = request.form.get("panel_channel_id", "")
            action = request.form.get("action", "save")

            valid_roles = {str(role["id"]) for role in roles}
            valid_categories = {str(c["id"]) for c in category_channels}
            valid_text_channels = {str(c["id"]) for c in text_channels}

            if support_role_id not in valid_roles:
                abort(400, "Please select a valid support role.")
            if category_id not in valid_categories:
                abort(400, "Please select a valid ticket category.")
            if log_channel_id not in valid_text_channels:
                abort(400, "Please select a valid transcript log channel.")
            if panel_channel_id not in valid_text_channels:
                abort(400, "Please select a valid ticket panel channel.")

            with database() as db:
                db.execute("""
                    INSERT INTO ticket_config
                    (guild_id, support_role_id, category_id, log_channel_id,
                     panel_channel_id)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id) DO UPDATE SET
                        support_role_id = excluded.support_role_id,
                        category_id = excluded.category_id,
                        log_channel_id = excluded.log_channel_id,
                        panel_channel_id = excluded.panel_channel_id
                """, (
                    guild_id,
                    support_role_id,
                    category_id,
                    log_channel_id,
                    panel_channel_id
                ))

            if action == "publish":
                try:
                    with database() as db:
                        saved = db.execute(
                            "SELECT panel_message_id FROM ticket_config WHERE guild_id = ?",
                            (guild_id,)
                        ).fetchone()
                    old_message_id = saved["panel_message_id"] if saved else None

                    message_id = publish_ticket_panel(
                        guild_id,
                        panel_channel_id,
                        old_message_id
                    )

                    with database() as db:
                        db.execute("""
                            UPDATE ticket_config
                            SET panel_message_id = ?
                            WHERE guild_id = ?
                        """, (message_id, guild_id))

                    session["notice"] = "Ticket settings saved and panel published!"
                except requests.RequestException as error:
                    session["notice"] = (
                        "Ticket settings were saved, but Discord could not "
                        "publish the panel. Check the bot's channel permissions "
                        "and try again. Details: " + str(error)[:250]
                    )
            else:
                session["notice"] = "Ticket settings saved."

            return redirect(url_for("guild_dashboard", guild_id=guild_id))

        if form_type == "leveling":
            enabled = 1 if request.form.get("enabled") == "on" else 0
            try:
                xp_min = int(request.form.get("xp_min", "15"))
                xp_max = int(request.form.get("xp_max", "25"))
                xp_cooldown = int(request.form.get("xp_cooldown", "60"))
            except ValueError:
                abort(400, "XP settings must be whole numbers.")

            if not (1 <= xp_min <= 10000):
                abort(400, "Minimum XP must be between 1 and 10000.")
            if not (xp_min <= xp_max <= 10000):
                abort(400, "Maximum XP must be at least the minimum and no more than 10000.")
            if not (0 <= xp_cooldown <= 86400):
                abort(400, "Cooldown must be between 0 and 86400 seconds.")

            permission_type = request.form.get("permission_type", "")
            valid_permission_types = {
                "owner", "administrator", "manage_guild",
                "manage_messages", "custom_role"
            }
            if permission_type not in valid_permission_types:
                abort(400, "Select a valid leveling permission.")

            permission_role_id = request.form.get("permission_role_id", "") or None
            valid_roles = {str(role["id"]) for role in roles}
            if permission_type == "custom_role" and permission_role_id not in valid_roles:
                abort(400, "Select a valid custom permission role.")
            if permission_role_id and permission_role_id not in valid_roles:
                abort(400, "Select a valid role.")

            with database() as db:
                db.execute("""
                    INSERT INTO leveling_config
                    (guild_id, enabled, xp_min, xp_max, xp_cooldown)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id) DO UPDATE SET
                        enabled = excluded.enabled,
                        xp_min = excluded.xp_min,
                        xp_max = excluded.xp_max,
                        xp_cooldown = excluded.xp_cooldown
                """, (guild_id, enabled, xp_min, xp_max, xp_cooldown))

                db.execute("""
                    INSERT INTO leveling_permissions
                    (guild_id, permission_type, role_id)
                    VALUES (?, ?, ?)
                    ON CONFLICT(guild_id) DO UPDATE SET
                        permission_type = excluded.permission_type,
                        role_id = excluded.role_id
                """, (guild_id, permission_type, permission_role_id))

            session["notice"] = "Leveling settings and command permissions saved."
            return redirect(url_for("guild_dashboard", guild_id=guild_id))

        if form_type == "level_reward":
            try:
                reward_level = int(request.form.get("reward_level", "0"))
            except ValueError:
                abort(400, "Reward level must be a whole number.")

            reward_role_id = request.form.get("reward_role_id", "")
            valid_roles = {str(role["id"]) for role in roles}

            if not (1 <= reward_level <= 100000):
                abort(400, "Reward level must be between 1 and 100000.")
            if reward_role_id not in valid_roles:
                abort(400, "Select a valid reward role.")

            with database() as db:
                db.execute("""
                    INSERT INTO level_rewards (guild_id, level, role_id)
                    VALUES (?, ?, ?)
                    ON CONFLICT(guild_id, level) DO UPDATE SET
                        role_id = excluded.role_id
                """, (guild_id, reward_level, reward_role_id))

            session["notice"] = f"Reward role saved for level {reward_level}."
            return redirect(url_for("guild_dashboard", guild_id=guild_id))

        if form_type == "level_reward_remove":
            try:
                reward_level = int(request.form.get("reward_level", "0"))
            except ValueError:
                abort(400, "Invalid reward level.")

            with database() as db:
                db.execute("""
                    DELETE FROM level_rewards
                    WHERE guild_id = ? AND level = ?
                """, (guild_id, reward_level))

            session["notice"] = f"Reward for level {reward_level} removed."
            return redirect(url_for("guild_dashboard", guild_id=guild_id))

        if form_type == "automod":
            settings = {
                key: 1 if request.form.get(key) == "on" else 0
                for key in ("enabled", "anti_links", "bad_words_enabled",
                            "mass_mentions", "anti_raid")
            }
            valid_channels = {str(c["id"]) for c in automod_channels}
            for key in ("link_channels", "bad_word_allowed_channels"):
                chosen = request.form.getlist(key)
                if not set(chosen) <= valid_channels:
                    abort(400, "Select only channels from this server.")
                settings[key] = chosen

            words = [w.strip() for w in request.form.get("bad_words", "").splitlines()]
            words = list(dict.fromkeys(w for w in words if w))
            if len(words) > 500 or any(len(w) > 100 for w in words):
                abort(400, "Use at most 500 entries of 100 characters each.")
            settings["bad_words"] = words

            try:
                age = int(request.form.get("min_account_age", "7"))
            except ValueError:
                abort(400, "Account age must be a whole number.")
            if not 0 <= age <= 3650:
                abort(400, "Account age must be between 0 and 3650 days.")
            settings["min_account_age"] = age

            role_id = request.form.get("quarantine_role_id", "") or None
            if role_id:
                role = next((r for r in roles if str(r["id"]) == role_id), None)
                # Administrator, moderation and management permission bits.
                dangerous = 2 | 4 | 8 | 16 | 32 | 8192 | (1 << 28) | (1 << 40)
                if not role or role.get("managed") or int(role["permissions"]) & dangerous:
                    abort(400, "Choose a normal role without moderator permissions.")
            elif settings["anti_raid"]:
                abort(400, "Choose a quarantine role to use anti-raid.")
            settings["quarantine_role_id"] = role_id

            log_id = request.form.get("log_channel_id", "") or None
            if log_id and log_id not in {str(c["id"]) for c in text_channels}:
                abort(400, "Select a valid moderation log channel.")
            settings["log_channel_id"] = log_id

            save_settings(guild_id, settings)
            session["notice"] = "Auto Moderation settings saved."
            return redirect(url_for("guild_dashboard", guild_id=guild_id))

        abort(400, "Unknown settings form.")

    notice = session.pop("notice", None)
    return render_template("dashboard.html",
        page="guild",
        user=session.get("user"),
        guild=guild,
        text_channels=text_channels,
        category_channels=category_channels,
        roles=roles,
        config=config,
        ticket_config=ticket_config,
        leveling_config=leveling_config,
        leveling_permissions=leveling_permissions,
        level_rewards=level_rewards,
        automod=load_settings(guild_id),
        automod_channels=automod_channels,
        csrf=csrf_token(),
        notice=notice
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


if __name__ == "__main__":
    import os
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 10000)),
        debug=False
    )
>>>>>>> 6a63b6be0efc0c7eb24f02ffe44377b317e8da38
