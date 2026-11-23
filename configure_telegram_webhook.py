"""Register the Acadexa Telegram webhook using values from .env."""
import os, sys, secrets
from pathlib import Path
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).with_name(".env"))
except ImportError:
    pass
import requests
token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
secret=os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
base=os.environ.get("ACADEXA_PUBLIC_URL", "").strip().rstrip("/")
if not token or not secret or not base or not base.startswith("https://"):
    print("Set TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET and an HTTPS ACADEXA_PUBLIC_URL in .env first.")
    sys.exit(1)
if len(secret)<32:
    print("TELEGRAM_WEBHOOK_SECRET must be at least 32 characters.")
    sys.exit(1)
url=f"https://api.telegram.org/bot{token}/setWebhook"
r=requests.post(url,json={"url":base+"/telegram/webhook","secret_token":secret,"allowed_updates":["message","chat_member"]},timeout=20)
data=r.json()
if not r.ok or not data.get("ok"):
    print("Telegram rejected webhook setup:",data.get("description","unknown error"))
    sys.exit(1)
print("Acadexa Telegram webhook configured successfully:",base+"/telegram/webhook")
print("Ensure the bot is an administrator of the official channel and TELEGRAM_CHANNEL_ID is correct.")
