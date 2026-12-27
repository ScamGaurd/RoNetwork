import os
import re
import sqlite3
import secrets
import hmac
import requests

from urllib.parse import urlencode
from flask import (
    Flask, redirect, request, session,
    render_template, render_template_string, url_for, abort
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


PAGE = """
<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Asyrthic+ Dashboard</title>
    {% if bot_logo %}<link rel="icon" type="image/png" href="{{ bot_logo }}">{% endif %}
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
        /* Sidebar layout */
        body { background: #13141f; line-height: 1.4; }
        header { padding: 16px 28px; }
        main.guild { max-width: 1120px; margin: 24px auto; display: grid;
            grid-template-columns: 220px minmax(0, 1fr); column-gap: 32px; align-items: start; }
        main.guild > * { grid-column: 2; }
        main.guild > .side { grid-column: 1; grid-row: 1 / span 20; position: sticky; top: 20px; }
        .side h1 { font-size: 20px; overflow-wrap: anywhere; }
        .side a { display: block; background: none; color: #c4c6d8; margin-bottom: 4px; }
        .side a:hover { background: #24263a; }
        .side a.active { background: #7954e8; color: white; }
        .card { border-radius: 12px; padding: 30px; }
        .card h2 { margin-top: 0; }
        .card[hidden] { display: none; }
        form > label { font-weight: bold; }
        input[type=checkbox] { appearance: none; width: 42px; height: 24px; margin: 0 10px 0 0;
            padding: 0; border-radius: 12px; vertical-align: middle; cursor: pointer;
            background: radial-gradient(circle at 12px 50%, white 8px, #4a4c66 9px); }
        input[type=checkbox]:checked { background: radial-gradient(circle at 30px 50%, white 8px, #7954e8 9px); }
        a:focus-visible, button:focus-visible, input:focus-visible,
        select:focus-visible, textarea:focus-visible { outline: 3px solid #c4b5fd; outline-offset: 2px; }
        button { margin-right: 8px; }
        @media (max-width: 760px) {
            main.guild { display: block; }
            .side { margin-bottom: 18px; }
            .side nav { display: flex; flex-wrap: wrap; gap: 6px; }
            .card { padding: 20px; }
        }
        .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; }
        .side .tiles a, .tiles a { display: block; background: #24263a; padding: 18px; border-left: 4px solid #6b6d85; }
        .tiles a.on { border-left-color: #4ade80; }
        .tiles span { display: block; margin-top: 6px; color: #b6b8c9; font-size: 13px; }
        .warn { background: #3b3020; border: 1px solid #8a6a2f; border-radius: 9px; padding: 12px; margin-top: 12px; }
        .picker { border: 1px solid #41435b; border-radius: 9px; padding: 10px; margin: 8px 0 18px; }
        .picker .list { max-height: 220px; overflow-y: auto; }
        .picker label { margin: 0; padding: 6px; }
        .picker label[hidden] { display: none; }
        .picker input[type=checkbox] { appearance: auto; width: auto; height: auto; accent-color: #7954e8; }
        .preview { background: #313338; border-radius: 9px; padding: 14px; margin-bottom: 18px;
            white-space: pre-wrap; overflow-wrap: anywhere; }
        main.login { max-width: 1040px; }
        .hero { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
            gap: 48px; align-items: center; padding-top: 5vh; }
        .hero h1 { font-size: clamp(32px, 5vw, 52px); line-height: 1.1; margin-top: 0; }
        .hero a.discord { background: #5865f2; font-size: 18px; font-weight: bold; padding: 17px 30px; }
        .hero a.discord:hover { background: #4752c4; }
        .chat { background: #313338; border-radius: 16px; padding: 22px; border: 1px solid #45474f; }
        .msg { margin-top: 20px; color: #dbdee1; overflow-wrap: anywhere; }
        .msg b { display: block; color: #a78bfa; margin-bottom: 4px; }
        .msg s { color: #949ba4; }
        .server-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 18px; }
        .tile { text-align: center; margin: 0; }
        .tile[hidden] { display: none; }
        .tile h2 { overflow-wrap: anywhere; margin: 12px 0 0; }
        .icon { width: 88px; height: 88px; border-radius: 24px; margin: auto; background: #5865f2;
            display: flex; align-items: center; justify-content: center; font-size: 28px; font-weight: bold; }
        .pills { display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; margin-bottom: 18px; }
        .pills span { font-size: 12px; padding: 4px 9px; border-radius: 20px; background: #2b2d40; color: #b6b8c9; }
        .pills span.on { background: #1f4633; color: #bbf7d0; }
        .brand { display: flex; align-items: center; gap: 10px; }
        .brand img { width: 38px; height: 38px; border-radius: 50%; }
        main.servers { max-width: 1120px; margin-top: 24px; }
        .welcome { display: flex; align-items: center; gap: 20px; flex-wrap: wrap; padding: 26px;
            border-radius: 18px; background: linear-gradient(120deg, #4c2fb0, #5865f2); }
        .welcome img { width: 80px; height: 80px; border-radius: 50%; }
        .welcome h1, .welcome p { margin: 4px 0; color: white; }
        .toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 22px 0; }
        .toolbar input { flex: 1 1 220px; width: auto; margin: 0; }
        .toolbar button { margin: 0; background: #2b2d40; }
        .toolbar button[aria-pressed=true] { background: #7954e8; }
        .tile { padding: 0; overflow: hidden; background: #1b1d2c; border: 1px solid #34364d; border-radius: 18px; }
        .tile:hover { border-color: #a78bfa; }
        .banner { height: 90px; overflow: hidden; background: linear-gradient(120deg, #4c2fb0, #5865f2); }
        .banner img { width: 100%; height: 100%; object-fit: cover; filter: blur(14px); transform: scale(1.3); }
        .tile .body { padding: 0 20px 24px; }
        .tile .icon { position: relative; display: flex; margin: -44px auto 0; border: 5px solid #1b1d2c; object-fit: cover; }
        progress { width: 100%; height: 8px; margin: 8px 0 14px; accent-color: #4ade80; }
        /* Animations: only when the computer allows motion */
        @media (prefers-reduced-motion: no-preference) {
            a, button { position: relative; overflow: hidden;
                transition: transform .18s cubic-bezier(.34,1.56,.64,1), background-color .2s, box-shadow .2s; }
            main a:hover, button:hover { transform: translateY(-3px); box-shadow: 0 8px 20px #7954e855; }
            main a:active, button:active { transform: scale(.94); }
            .side a:hover { transform: translateX(6px); box-shadow: none; }
            .ripple { position: absolute; width: 20px; height: 20px; margin: -10px; border-radius: 50%;
                background: #ffffff88; pointer-events: none; animation: ripple .6s ease-out forwards; }
            .card, .tile, .welcome { animation: rise .45s ease-out backwards; }
            .tile { transition: transform .25s, border-color .25s, box-shadow .25s; }
            .tile:hover { transform: translateY(-8px); box-shadow: 0 16px 32px #00000066; }
            .tile:nth-child(2) { animation-delay: .07s; }
            .tile:nth-child(3) { animation-delay: .14s; }
            .tile:nth-child(n+4) { animation-delay: .21s; }
            .tile .icon { transition: transform .3s cubic-bezier(.34,1.56,.64,1); }
            .tile:hover .icon { transform: rotate(-7deg) scale(1.1); }
            .brand img, .welcome img { animation: wave 1.2s ease-in-out .3s; }
            .brand:hover img { animation: spin .7s ease-in-out; }
            input[type=checkbox]:active { transform: scale(1.25); }
            .notice { animation: pop .5s cubic-bezier(.34,1.56,.64,1); }
            .msg { animation: rise .5s ease-out backwards; }
            .msg:nth-of-type(2) { animation-delay: .4s; }
            .msg:nth-of-type(3) { animation-delay: 1.1s; }
            .msg:nth-of-type(4) { animation-delay: 1.7s; }
            .msg:nth-of-type(5) { animation-delay: 2.4s; }
        }
        @keyframes ripple { to { transform: scale(12); opacity: 0; } }
        @keyframes rise { from { opacity: 0; transform: translateY(18px); } }
        @keyframes pop { from { opacity: 0; transform: scale(.8); } }
        @keyframes spin { to { transform: rotate(360deg); } }
        @keyframes wave { 25% { transform: rotate(-18deg); } 50% { transform: rotate(14deg); } 75% { transform: rotate(-8deg); } }
        .header-links { display: flex; align-items: center; gap: 12px; }
        .header-links a { background: #41435b; }
        .pricing-card { max-width: 850px; margin: auto; }
        .pricing-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 16px; }
        .premium-card { border-color: #a78bfa; }
        .price { color: #fff; font-size: 32px; font-weight: bold; }
        .price small { color: #b6b8c9; font-size: 14px; font-weight: normal; }
        .pricing-grid li { color: #b6b8c9; margin: 10px 0; }
        button:disabled { opacity: .65; cursor: not-allowed; }
    </style>
</head>
<body>
<header>
    <strong class="brand">{% if bot_logo %}<img src="{{ bot_logo }}" alt="">{% endif %}Asyrthic+</strong>
    <div class="header-links">
        <a href="{{ url_for('pricing') }}">Pricing</a>
        {% if user %}<span>{{ user.username }}</span>{% endif %}
    </div>
</header>

<main class="{{ page }}">
{% if notice %}
    <div class="notice">{{ notice }}</div>
{% endif %}

{% if page == "login" %}
    <div class="hero">
        <section>
            <h1>Run your Discord server from one place</h1>
            <p>Connect your Discord account, pick a server and set up Asyrthic+ in a few clicks.</p>
            <a class="discord" href="{{ url_for('login') }}">Login with Discord</a>
            <p class="muted">You sign in on Discord's own page, so Asyrthic+ never sees your password.
                It asks to see your profile and server list.</p>
        </section>
        <section class="chat" aria-label="Example of Asyrthic+ in a chat">
            <div class="muted"># general (example)</div>
            <div class="msg"><b>Asyrthic+</b>Welcome @Alex to your server! 👋</div>
            <div class="msg"><b>Sam</b><s>free stuff at bad-site.example</s></div>
            <div class="msg"><b>Asyrthic+</b>🛡️ Blocked link removed and logged.</div>
            <div class="msg"><b>Asyrthic+</b>⭐ Alex reached level 5!</div>
        </section>
    </div>

{% elif page == "pricing" %}
    <section class="card pricing-card">
        <p class="muted">Asyrthic+ plans</p>
        <h1>Server pricing</h1>
        <p>Choose the plan that fits your Discord server.</p>
        <div class="pricing-grid">
            <article class="card">
                <h2>Free</h2>
                <p class="price">$0</p>
                <ul><li>Moderation commands</li><li>Welcome messages</li><li>Tickets</li><li>Leveling and AutoMod</li></ul>
                <a class="secondary" href="{{ url_for('home') }}">Go to dashboard</a>
            </article>
            <article class="card premium-card">
                <p class="muted">Server subscription</p>
                <h2>Asyrthic+ Premium</h2>
                <p class="price">$3 <small>USD / month per server</small></p>
                <ul><li>Unlock the /embed command for your server</li><li>Post custom titles, messages and colors</li><li>Manage access with Discord permissions</li></ul>
                {% if premium_store_url %}
                    <a href="{{ premium_store_url }}" target="_blank" rel="noopener noreferrer">Open Discord checkout</a>
                    <p class="muted">Choose the server to subscribe in Discord. Billing renews monthly until canceled.</p>
                {% else %}
                    <button disabled type="button">Checkout not available yet</button>
                    <p class="muted">Premium checkout will appear once the Discord subscription is configured.</p>
                {% endif %}
            </article>
        </div>
    </section>

{% elif page == "servers" %}
    <div class="welcome">
        {% if bot_logo %}<img src="{{ bot_logo }}" alt="">{% endif %}
        <div>
            <h1>Hi {{ user.global_name or user.username }}, pick a server</h1>
            <p>Asyrthic+ is in {{ guilds|selectattr('installed')|list|length }} of the {{ guilds|length }} servers you manage.</p>
        </div>
    </div>
    <div class="toolbar">
        <input type="search" id="find" placeholder="Search your servers" aria-label="Search your servers">
        <button type="button" data-show="all" aria-pressed="true">All</button>
        <button type="button" data-show="yes" aria-pressed="false">Added</button>
        <button type="button" data-show="no" aria-pressed="false">Not added</button>
    </div>

    <div class="server-grid">
    {% for guild in guilds %}
        {% set art = "https://cdn.discordapp.com/icons/" ~ guild.id ~ "/" ~ guild.icon ~ ".png?size=256" if guild.icon else "" %}
        <section class="tile" data-name="{{ guild.name|lower }}" data-added="{{ 'yes' if guild.installed else 'no' }}">
            <div class="banner">{% if art %}<img src="{{ art }}" alt="">{% endif %}</div>
            <div class="body">
                {% if art %}<img class="icon" src="{{ art }}" alt="">
                {% else %}<div class="icon" aria-hidden="true">{{ guild.name[:2]|upper }}</div>{% endif %}
                <h2>{{ guild.name }}</h2>
                <p>{{ "👑 Owner" if guild.owner else "🛠️ Manager" }}{% if guild.approximate_member_count %}<br>👥 {{ guild.approximate_member_count }} members, 🟢 {{ guild.approximate_presence_count }} online{% endif %}</p>
                {% if guild.installed %}
                    {% set active = guild.features|selectattr(1)|list|length %}
                    <div class="muted">{{ active }} of {{ guild.features|length }} features on</div>
                    <progress value="{{ active }}" max="{{ guild.features|length }}"></progress>
                    <div class="pills">
                        {% for name, on in guild.features %}<span class="{{ 'on' if on }}">{{ name }}: {{ "on" if on else "off" }}</span>{% endfor %}
                    </div>
                    <a href="{{ url_for('guild_dashboard', guild_id=guild.id) }}">Manage server</a>
                {% else %}
                    <p class="muted">Add Asyrthic+ to start setting up this server.</p>
                    <a class="secondary" target="_blank" rel="noopener"
                       href="https://discord.com/oauth2/authorize?client_id={{ client_id }}&scope=bot%20applications.commands&permissions=268561424&guild_id={{ guild.id }}&disable_guild_select=true">Add Asyrthic+</a>
                {% endif %}
            </div>
        </section>
    {% else %}
        <section class="card"><p>You need the Manage Server permission in a server to see it here.</p></section>
    {% endfor %}
    </div>
    <p id="none" hidden>No servers match. Clear the search or choose All.</p>
    <p class="muted">Just added the bot? Refresh this page.</p>
    <a class="secondary" href="{{ url_for('logout') }}">Logout</a>
    <script>
        const find = document.getElementById('find');
        const buttons = document.querySelectorAll('[data-show]');
        let show = 'all';
        function filterServers() {
            let visible = 0;
            document.querySelectorAll('.tile').forEach(tile => {
                tile.hidden = !tile.dataset.name.includes(find.value.toLowerCase())
                    || (show !== 'all' && tile.dataset.added !== show);
                if (!tile.hidden) visible++;
            });
            document.getElementById('none').hidden = visible > 0;
        }
        find.addEventListener('input', filterServers);
        buttons.forEach(button => button.addEventListener('click', () => {
            show = button.dataset.show;
            buttons.forEach(b => b.setAttribute('aria-pressed', b === button));
            filterServers();
        }));
    </script>

{% elif page == "guild" %}
    <aside class="side">
        <h1>{{ guild.name }}</h1>
        <nav aria-label="Settings">
            <a href="#overview">🏠 Overview</a>
            <a href="#welcome">👋 Welcome</a>
            <a href="#tickets">🎫 Tickets</a>
            <a href="#leveling">⭐ Leveling</a>
            <a href="#automod">🛡️ Auto Moderation</a>
            <a href="{{ url_for('home') }}">← All servers</a>
        </nav>
    </aside>

    <section class="card" data-tab="overview">
        <h2>Server overview</h2>
        <p>Click a feature to change its settings. A green edge means it is on.</p>
        <div class="tiles">
            {% for tab, name, on, detail in [
                ('welcome', 'Welcome', config.welcome_enabled, 'Greets new members'),
                ('tickets', 'Tickets', ticket_config and ticket_config.panel_message_id, 'On once a panel is published'),
                ('leveling', 'Leveling', leveling_config.enabled, level_rewards|length ~ ' reward roles'),
                ('automod', 'Auto Moderation', automod.enabled, automod.bad_words|length ~ ' bad words')] %}
                <a href="#{{ tab }}" class="{{ 'on' if on }}"><b>{{ name }}: {{ 'On' if on else 'Off' }}</b><span>{{ detail }}</span></a>
            {% endfor %}
        </div>
        {% if automod.enabled and automod.log_channel_id not in text_channels|map(attribute='id') %}
            <div class="warn">Auto Moderation has no working log channel. Choose one in the Auto Moderation tab.</div>
        {% endif %}
        {% if automod.enabled and automod.anti_raid and automod.quarantine_role_id not in roles|map(attribute='id') %}
            <div class="warn">Anti-raid is on, but the quarantine role is missing.</div>
        {% endif %}
    </section>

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

    <section class="card">
        <h2>⭐ Leveling settings</h2>
        <p>Configure message XP, cooldowns, level-up announcements, and who can manage leveling commands.</p>

        <form method="POST">
            <input type="hidden" name="csrf" value="{{ csrf }}">
            <input type="hidden" name="form_type" value="leveling">

            <label>
                <input type="checkbox" name="enabled"
                    {% if leveling_config.enabled %}checked{% endif %}>
                Enable the leveling system
            </label>

            <label>Minimum XP per message</label>
            <input type="number" name="xp_min" min="1" max="10000"
                value="{{ leveling_config.xp_min }}" required>

            <label>Maximum XP per message</label>
            <input type="number" name="xp_max" min="1" max="10000"
                value="{{ leveling_config.xp_max }}" required>

            <label>XP cooldown (seconds)</label>
            <input type="number" name="xp_cooldown" min="0" max="86400"
                value="{{ leveling_config.xp_cooldown }}" required>

            <label>Who can use all leveling admin commands?</label>
            <select name="permission_type" id="permission_type" required>
                <option value="owner" {% if leveling_permissions.permission_type == 'owner' %}selected{% endif %}>Server owner only</option>
                <option value="administrator" {% if leveling_permissions.permission_type == 'administrator' %}selected{% endif %}>Administrator</option>
                <option value="manage_guild" {% if leveling_permissions.permission_type == 'manage_guild' %}selected{% endif %}>Manage Server</option>
                <option value="manage_messages" {% if leveling_permissions.permission_type == 'manage_messages' %}selected{% endif %}>Manage Messages</option>
                <option value="custom_role" {% if leveling_permissions.permission_type == 'custom_role' %}selected{% endif %}>Custom role</option>
            </select>

            <label>Custom permission role (only used for Custom role)</label>
            <select name="permission_role_id">
                <option value="">Select a role</option>
                {% for role in roles %}
                    <option value="{{ role.id }}"
                        {% if leveling_permissions.role_id == role.id %}selected{% endif %}>
                        {{ role.name }}
                    </option>
                {% endfor %}
            </select>

            <button type="submit">Save leveling settings</button>
        </form>
    </section>

    <section class="card">
        <h2>🏅 Level reward roles</h2>
        <p>Give members a role when they reach a specific level. The bot needs Manage Roles, and its highest role must be above each reward role.</p>

        <form method="POST">
            <input type="hidden" name="csrf" value="{{ csrf }}">
            <input type="hidden" name="form_type" value="level_reward">

            <label>Level required</label>
            <input type="number" name="reward_level" min="1" max="100000" required>

            <label>Reward role</label>
            <select name="reward_role_id" required>
                <option value="">Select a role</option>
                {% for role in roles %}
                    <option value="{{ role.id }}">{{ role.name }}</option>
                {% endfor %}
            </select>

            <button type="submit">Add or update reward</button>
        </form>

        {% if level_rewards %}
            <h3>Configured rewards</h3>
            {% for reward in level_rewards %}
                <form method="POST" class="server">
                    <input type="hidden" name="csrf" value="{{ csrf }}">
                    <input type="hidden" name="form_type" value="level_reward_remove">
                    <input type="hidden" name="reward_level" value="{{ reward.level }}">
                    <span>Level {{ reward.level }} — {{ reward.role_name }}</span>
                    <button class="secondary" type="submit">Remove</button>
                </form>
            {% endfor %}
        {% else %}
            <p class="muted">No level rewards configured yet.</p>
        {% endif %}
    </section>
    <section class="card">
        <h2>🛡️ Auto Moderation</h2>
        <p>On Windows, hold Ctrl and click to select or unselect several channels.</p>
        <form method="POST">
            <input type="hidden" name="csrf" value="{{ csrf }}">
            <input type="hidden" name="form_type" value="automod">

            {% for key, text in [('enabled', 'Enable Auto Moderation (master switch)'),
                                 ('anti_links', 'Block links (Discord invites stay allowed)'),
                                 ('bad_words_enabled', 'Enable the bad-word filter'),
                                 ('mass_mentions', 'Protect @everyone and @here'),
                                 ('anti_raid', 'Quarantine new accounts (anti-raid)')] %}
                <label><input type="checkbox" name="{{ key }}" {% if automod[key] %}checked{% endif %}> {{ text }}</label>
            {% endfor %}

            {% for key, text in [('link_channels', 'Channels where links are allowed'),
                                 ('bad_word_allowed_channels', 'Channels where bad words are allowed')] %}
                <label>{{ text }}</label>
                <select name="{{ key }}" multiple size="8">
                    {% for channel in automod_channels %}
                        <option value="{{ channel.id }}" {% if channel.id in automod[key] %}selected{% endif %}>#{{ channel.name }}</option>
                    {% endfor %}
                </select>
            {% endfor %}

            <label>Bad words or phrases (one per line)</label>
            <textarea name="bad_words" rows="6">{{ automod.bad_words | join('\\n') }}</textarea>

            <label>Minimum account age (days)</label>
            <input type="number" name="min_account_age" min="0" max="3650" value="{{ automod.min_account_age }}" required>

            <label>Quarantine role</label>
            <select name="quarantine_role_id">
                <option value="">None</option>
                {% for role in roles if not role.managed %}
                    <option value="{{ role.id }}" {% if automod.quarantine_role_id == role.id %}selected{% endif %}>{{ role.name }}</option>
                {% endfor %}
            </select>

            <label>Moderation log channel</label>
            <select name="log_channel_id">
                <option value="">None (no logging)</option>
                {% for channel in text_channels %}
                    <option value="{{ channel.id }}" {% if automod.log_channel_id == channel.id %}selected{% endif %}>#{{ channel.name }}</option>
                {% endfor %}
            </select>

            <button type="submit">Save Auto Moderation</button>
        </form>
    </section>
{% endif %}
</main>
{% if page == "guild" %}
<script>
    const links = document.querySelectorAll('.side a[href^="#"]');
    const cards = document.querySelectorAll('main > section.card');
    function showTab() {
        let tab = location.hash.slice(1) || sessionStorage.getItem('tab');
        if (![...links].some(a => a.hash === '#' + tab)) tab = 'overview';
        sessionStorage.setItem('tab', tab);
        cards.forEach(card => {
            // The reward roles card belongs to the Leveling tab.
            const type = card.dataset.tab || card.querySelector('[name=form_type]').value;
            card.hidden = (type.startsWith('level') ? 'leveling' : type) !== tab;
        });
        links.forEach(a => a.classList.toggle('active', a.hash === '#' + tab));
    }
    window.addEventListener('hashchange', showTab);
    showTab();

    // Click-to-select channel lists. The hidden <select> is still what gets saved.
    document.querySelectorAll('select[multiple]').forEach(select => {
        const box = document.createElement('div');
        box.className = 'picker';
        box.innerHTML = '<input type="search" placeholder="Search channels" aria-label="Search channels"><div class="list"></div><div class="muted"></div>';
        const [search, list, count] = box.children;
        const update = () => count.textContent = select.selectedOptions.length + ' selected';
        for (const option of select.options) {
            const row = document.createElement('label');
            const tick = document.createElement('input');
            tick.type = 'checkbox';
            tick.checked = option.selected;
            tick.addEventListener('change', () => { option.selected = tick.checked; update(); });
            row.append(tick, option.textContent);
            list.append(row);
        }
        search.addEventListener('input', event => {
            event.stopPropagation();
            for (const row of list.children)
                row.hidden = !row.textContent.toLowerCase().includes(search.value.toLowerCase());
        });
        search.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });
        select.hidden = true;
        select.after(box);
        update();
    });

    // Live welcome preview with sample values.
    const message = document.querySelector('textarea[name=message]');
    const preview = document.createElement('div');
    preview.className = 'preview';
    const serverName = document.querySelector('.side h1').textContent;
    const render = () => preview.textContent = message.value
        .replaceAll('{user}', () => '@NewMember')
        .replaceAll('{server}', () => serverName)
        .replaceAll('{member_count}', () => '128');
    message.after(preview);
    message.addEventListener('input', render);
    render();

    // Warn before leaving with unsaved changes (saving one form discards edits in the others).
    const changed = new Set();
    document.querySelectorAll('main form').forEach(form => {
        form.addEventListener('input', () => changed.add(form));
        form.addEventListener('submit', () => changed.delete(form));
    });
    window.addEventListener('beforeunload', event => {
        if (changed.size) event.preventDefault();
    });
</script>
{% endif %}
<script>
    // A ripple spreads from the spot you click.
    document.addEventListener('pointerdown', event => {
        const button = event.target.closest('a, button');
        if (!button) return;
        const box = button.getBoundingClientRect();
        const ripple = document.createElement('span');
        ripple.className = 'ripple';
        ripple.style.left = event.clientX - box.left + 'px';
        ripple.style.top = event.clientY - box.top + 'px';
        button.append(ripple);
        setTimeout(() => ripple.remove(), 600);
    });
</script>
<footer style="max-width: 1200px; margin: 24px auto; padding: 16px; display: flex; gap: 18px;">
    <a href="{{ url_for('privacy_policy') }}">Privacy Policy</a>
    <a href="{{ url_for('terms_of_service') }}">Terms of Service</a>
</footer>
</body>
</html>
"""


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


bot_logo_cache = {}


@app.context_processor
def inject_bot_logo():
    """The bot's own profile picture. Only the public image URL reaches the page."""
    if "url" not in bot_logo_cache:
        try:
            bot_user = discord_get("/users/@me", "Bot " + BOT_TOKEN)
            avatar = bot_user.get("avatar")
            bot_logo_cache["url"] = (
                f"https://cdn.discordapp.com/avatars/{bot_user['id']}/{avatar}.png?size=128"
                if avatar else "https://cdn.discordapp.com/embed/avatars/0.png"
            )
        except (requests.RequestException, KeyError):
            return {"bot_logo": None}
    return {"bot_logo": bot_logo_cache["url"]}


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
    return render_template_string(PAGE, page="pricing", user=session.get("user"), premium_store_url=store_url)


@app.route("/")
def home():
    notice = session.pop("notice", None)

    if "access_token" not in session:
        return render_template_string(
            PAGE, page="login", user=None, notice=notice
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

        return render_template_string(
            PAGE,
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
