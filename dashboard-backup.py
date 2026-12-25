import os
import sqlite3
import secrets
import hmac
import requests

from urllib.parse import urlencode
from flask import (
    Flask, redirect, request, session,
    render_template_string, url_for, abort
)
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

app.secret_key = os.getenv("DASHBOARD_SECRET")
CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET")
BOT_TOKEN = os.getenv("DISCORD_TOKEN")
REDIRECT_URI = os.getenv(
    "DASHBOARD_REDIRECT_URI",
    "http://127.0.0.1:5000/callback"
)

API = "https://discord.com/api/v10"
DB = "ronetwork.db"

if not all([app.secret_key, CLIENT_ID, CLIENT_SECRET, BOT_TOKEN]):
    raise RuntimeError("Missing dashboard settings in .env")

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax"
)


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
    return discord_get("/users/@me/guilds", "Bearer " + token)


def can_manage(guild):
    permissions = int(guild.get("permissions", 0))
    return bool(permissions & (8 | 32))


def bot_is_in_guild(guild_id):
    try:
        discord_get(f"/guilds/{guild_id}", "Bot " + BOT_TOKEN)
        return True
    except requests.RequestException:
        return False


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


def publish_ticket_panel(guild_id, panel_channel_id, old_message_id=None):
    """Create or update the dropdown panel using the bot's Discord API token."""
    payload = {
        "embeds": [{
            "title": "🎫 RoNetwork Support",
            "description": (
                "Need help? Select a category below to open a private support "
                "ticket. Our support team will assist you as soon as possible."
            ),
            "color": 5793266,
            "footer": {"text": "Powered by RoNetwork"}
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
        result = discord_request(
            "PATCH",
            f"/channels/{panel_channel_id}/messages/{old_message_id}",
            "Bot " + BOT_TOKEN,
            payload
        )
        return result["id"]

    result = discord_request(
        "POST",
        f"/channels/{panel_channel_id}/messages",
        "Bot " + BOT_TOKEN,
        payload
    )
    return result["id"]


PAGE = """
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>RoNetwork Dashboard</title>
    <style>
        * { box-sizing: border-box; }
        body {
            margin: 0;
            background: #10111b;
            color: #f3f4f6;
            font-family: Arial, sans-serif;
        }
        header {
            padding: 22px 7%;
            background: #191a29;
            border-bottom: 1px solid #303146;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }
        header strong { font-size: 23px; color: #a78bfa; }
        main { max-width: 950px; margin: 45px auto; padding: 20px; }
        .card {
            background: #1b1d2c;
            border: 1px solid #34364d;
            border-radius: 15px;
            padding: 25px;
            margin-bottom: 20px;
        }
        h1 { font-size: 30px; }
        h2 { font-size: 21px; }
        p { color: #b6b8c9; line-height: 1.6; }
        a, button {
            display: inline-block;
            border: 0;
            border-radius: 9px;
            background: #7954e8;
            color: white;
            padding: 13px 19px;
            text-decoration: none;
            cursor: pointer;
            font-size: 15px;
        }
        a:hover, button:hover { background: #906ff5; }
        input, select, textarea {
            width: 100%;
            padding: 13px;
            margin: 9px 0 18px;
            border-radius: 8px;
            border: 1px solid #41435b;
            background: #111321;
            color: white;
        }
        input[type=checkbox] { width: auto; }
        label { display: block; margin-top: 15px; }
        .server {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 15px;
            padding: 16px 0;
            border-bottom: 1px solid #34364d;
        }
        .muted { color: #a5a6b8; font-size: 13px; }
        .notice {
            background: #263b32;
            border: 1px solid #397354;
            padding: 13px;
            border-radius: 9px;
            margin-bottom: 18px;
        }
        .secondary { background: #41435b; }
    </style>
</head>
<body>
<header>
    <strong>RoNetwork</strong>
    {% if user %}
        <span>{{ user.username }}</span>
    {% endif %}
</header>

<main>
{% if notice %}
    <div class="notice">{{ notice }}</div>
{% endif %}

{% if page == "login" %}
    <section class="card">
        <h1>Welcome to RoNetwork</h1>
        <p>Your all-in-one Discord server control panel.</p>
        <p>Manage welcome messages and configure your server.</p>
        <a href="{{ url_for('login') }}">Login with Discord</a>
    </section>

{% elif page == "servers" %}
    <h1>Your servers</h1>
    <p>Select a server to configure RoNetwork.</p>

    {% for guild in guilds %}
        <section class="card server">
            <div>
                <strong>{{ guild.name }}</strong>
                <div class="muted">Server ID: {{ guild.id }}</div>
            </div>
            <a href="{{ url_for('guild_dashboard', guild_id=guild.id) }}">
                Manage
            </a>
        </section>
    {% else %}
        <section class="card">
            <p>No manageable servers found where RoNetwork is installed.</p>
            <p>Make sure the bot is invited and you have Manage Server permission.</p>
        </section>
    {% endfor %}

    <a href="{{ url_for('logout') }}">Logout</a>

{% elif page == "guild" %}
    <a href="{{ url_for('home') }}">← Back to servers</a>
    <h1>{{ guild.name }}</h1>

    <section class="card">
        <h2>👋 Welcome settings</h2>
        <p>Configure what happens when someone joins your server.</p>

        <form method="POST">
            <input type="hidden" name="csrf" value="{{ csrf }}">
            <input type="hidden" name="form_type" value="welcome">

            <label>
                <input type="checkbox" name="enabled"
                    {% if config.welcome_enabled %}checked{% endif %}>
                Enable welcome messages
            </label>

            <label>Welcome channel</label>
            <select name="channel_id" required>
                <option value="">Select a channel</option>
                {% for channel in text_channels %}
                    <option value="{{ channel.id }}"
                        {% if config.welcome_channel_id == channel.id %}selected{% endif %}>
                        #{{ channel.name }}
                    </option>
                {% endfor %}
            </select>

            <label>Welcome message</label>
            <textarea name="message" rows="5" maxlength="1800"
                required>{{ config.welcome_message }}</textarea>

            <p class="muted">
                Available placeholders: {user}, {server}, {member_count}
            </p>
            <button type="submit">Save welcome settings</button>
        </form>
    </section>

    <section class="card">
        <h2>🎫 Ticket settings</h2>
        <p>
            Configure your support role, ticket category, transcript channel
            and the channel where members open tickets.
        </p>

        <form method="POST">
            <input type="hidden" name="csrf" value="{{ csrf }}">
            <input type="hidden" name="form_type" value="tickets">

            <label>Support role</label>
            <select name="support_role_id" required>
                <option value="">Select the support role</option>
                {% for role in roles %}
                    <option value="{{ role.id }}"
                        {% if ticket_config and ticket_config.support_role_id == role.id %}selected{% endif %}>
                        {{ role.name }}
                    </option>
                {% endfor %}
            </select>

            <label>Ticket category (where private tickets are created)</label>
            <select name="category_id" required>
                <option value="">Select a category</option>
                {% for channel in category_channels %}
                    <option value="{{ channel.id }}"
                        {% if ticket_config and ticket_config.category_id == channel.id %}selected{% endif %}>
                        {{ channel.name }}
                    </option>
                {% endfor %}
            </select>

            <label>Transcript log channel</label>
            <select name="log_channel_id" required>
                <option value="">Select a log channel</option>
                {% for channel in text_channels %}
                    <option value="{{ channel.id }}"
                        {% if ticket_config and ticket_config.log_channel_id == channel.id %}selected{% endif %}>
                        #{{ channel.name }}
                    </option>
                {% endfor %}
            </select>

            <label>Ticket panel channel (where members open tickets)</label>
            <select name="panel_channel_id" required>
                <option value="">Select a panel channel</option>
                {% for channel in text_channels %}
                    <option value="{{ channel.id }}"
                        {% if ticket_config and ticket_config.panel_channel_id == channel.id %}selected{% endif %}>
                        #{{ channel.name }}
                    </option>
                {% endfor %}
            </select>

            <button type="submit" name="action" value="save">
                Save ticket settings
            </button>
            <button type="submit" name="action" value="publish">
                Save &amp; publish ticket panel
            </button>
        </form>

        <p class="muted">
            The publish button creates the dropdown panel in the selected
            channel. If a panel was already published, it updates that message.
        </p>
    </section>
{% endif %}
</main>
</body>
</html>
"""


@app.route("/")
def home():
    notice = session.pop("notice", None)

    if "access_token" not in session:
        return render_template_string(
            PAGE, page="login", user=None, notice=notice
        )

    try:
        guilds = [
            guild for guild in user_guilds()
            if can_manage(guild) and bot_is_in_guild(guild["id"])
        ]
        return render_template_string(
            PAGE,
            page="servers",
            user=session.get("user"),
            guilds=guilds,
            notice=notice
        )
    except requests.RequestException:
        session.clear()
        return redirect(url_for("home"))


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

    with database() as db:
        row = db.execute(
            "SELECT * FROM guild_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()
        ticket_row = db.execute(
            "SELECT * FROM ticket_config WHERE guild_id = ?",
            (guild_id,)
        ).fetchone()

    config = dict(row) if row else {
        "welcome_enabled": 0,
        "welcome_channel_id": None,
        "welcome_message": "Welcome {user} to {server}!"
    }
    ticket_config = dict(ticket_row) if ticket_row else None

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

        abort(400, "Unknown settings form.")

    notice = session.pop("notice", None)
    return render_template_string(
        PAGE,
        page="guild",
        user=session.get("user"),
        guild=guild,
        text_channels=text_channels,
        category_channels=category_channels,
        roles=roles,
        config=config,
        ticket_config=ticket_config,
        csrf=csrf_token(),
        notice=notice
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


if __name__ == "__main__":
    initialize_database()
    print("RoNetwork Dashboard: http://127.0.0.1:5000")
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False
    )
