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