# ================================================================
#  Jack – Événement de Noël : "l'image mystère"
#  Hébergement : Render
#
#  Règles :
#   - on répond par MESSAGE PRIVÉ au bot
#   - 1 seule réponse par personne et par période de 24 h (de midi à midi)
#   - le bot répond seulement "Bonne réponse" ou "Mauvaise réponse"
#
#  Variables d'environnement (Render → Environment) :
#   DISCORD_TOKEN  le token du bot
#   SERVER_ID      l'ID du serveur de la guilde
#   REPONSES       réponses acceptées, séparées par ";"  ex : grenouille; une grenouille
#   MAX_MOTS       (optionnel) nb max de mots par message, 20 par défaut
# ================================================================

import asyncio
import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from zoneinfo import ZoneInfo

import discord

from keep_alive import start_web

# ------------------------------------------------
# (Optionnel) .env en local
# ------------------------------------------------
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

# ================================================================
# CONFIGURATION
# ================================================================
TOKEN = os.environ.get("DISCORD_TOKEN")
SERVER_ID = int(os.environ.get("SERVER_ID", "0"))
MAX_MOTS = int(os.environ.get("MAX_MOTS", "20"))

FUSEAU = ZoneInfo("Europe/Paris")
HEURE_RESET = 12  # chaque jour à 12h, tout le monde peut rejouer


def charger_reponses(brut: str) -> list[str]:
    """'grenouille; une grenouille' -> ['grenouille', 'une grenouille']"""
    return [r.strip() for r in (brut or "").split(";") if r.strip()]


REPONSES = charger_reponses(os.environ.get("REPONSES", ""))

# ================================================================
# LOGGING
# ================================================================
os.makedirs("logs", exist_ok=True)
logger = logging.getLogger("bot")
logger.setLevel(logging.INFO)

fmt = logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s")

console = logging.StreamHandler()
console.setFormatter(fmt)

file = RotatingFileHandler("logs/bot.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
file.setFormatter(fmt)

logger.addHandler(console)
logger.addHandler(file)

# ================================================================
# OUTILS : réponses
# ================================================================
def mots(texte: str) -> list[str]:
    """Minuscules, sans accents ni ponctuation -> liste de mots."""
    if not texte:
        return []
    sans_accents = unicodedata.normalize("NFKD", texte)
    sans_accents = "".join(c for c in sans_accents if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", sans_accents.lower())


def reponse_correcte(message: str) -> bool:
    """Vrai si le message contient (en mots entiers) une des réponses acceptées.

    Le message peut aussi contenir le nom du personnage. Au-delà de MAX_MOTS
    mots on refuse, pour éviter d'envoyer une liste de propositions.
    """
    mots_message = mots(message)
    if not mots_message or len(mots_message) > MAX_MOTS:
        return False

    for reponse in REPONSES:
        cible = mots(reponse)
        if not cible:
            continue
        n = len(cible)
        for i in range(len(mots_message) - n + 1):
            if mots_message[i : i + n] == cible:
                return True
    return False


# ================================================================
# OUTILS : périodes de 24 h "midi -> midi" (heure de Paris)
# ================================================================
def maintenant() -> datetime:
    return datetime.now(FUSEAU)


def periode_id(moment: datetime) -> str:
    """Identifiant de la période (midi -> midi) qui contient `moment`.

    5 déc. 11h59 -> "2026-12-04" ; 5 déc. 12h00 -> "2026-12-05".
    """
    local = moment.astimezone(FUSEAU)
    return (local - timedelta(hours=HEURE_RESET)).date().isoformat()


def prochain_reset(moment: datetime) -> datetime:
    """Prochain midi (heure de Paris) strictement après `moment`."""
    local = moment.astimezone(FUSEAU)
    reset = local.replace(hour=HEURE_RESET, minute=0, second=0, microsecond=0)
    if local >= reset:
        reset += timedelta(days=1)
    return reset


# ================================================================
# DISCORD
# ================================================================
intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.dm_messages = True

client = discord.Client(intents=intents)

# Mémoire : qui a déjà utilisé sa tentative pendant la période en cours
# (remise à zéro si le bot redémarre)
deja_tente: set[int] = set()
periode_courante: str = ""
verrou = asyncio.Lock()  # évite deux messages envoyés exactement en même temps

AIDE = (
    "🎄 **Comment jouer**\n"
    "• Envoie-moi ici, en message privé, ce que tu vois sur l'image.\n"
    "• Si tu es de la guilde, précise le nom de ton personnage.\n"
    "• **1 seule réponse par période de 24 h** (de midi à midi) : réfléchis bien !\n"
    "• Je te dirai seulement si c'est bon ou faux.\n"
    "• Ne donne jamais ta réponse dans les salons publics."
)


def rafraichir_periode() -> None:
    """Vide la liste des tentatives quand une nouvelle période (midi) commence."""
    global periode_courante
    actuelle = periode_id(maintenant())
    if actuelle != periode_courante:
        periode_courante = actuelle
        deja_tente.clear()
        logger.info(f"Nouvelle période : {actuelle}")


@client.event
async def on_ready():
    logger.info(f"{client.user} connecté ✅")
    rafraichir_periode()
    if not client.get_guild(SERVER_ID):
        logger.error("Serveur introuvable : vérifie SERVER_ID et que le bot est bien invité.")


@client.event
async def on_message(message: discord.Message):
    # On ne traite QUE les messages privés des vrais utilisateurs
    if message.author.bot or message.guild is not None:
        return

    texte = (message.content or "").strip()

    if texte.lower().startswith(("!aide", "!regles", "!règles", "!help")):
        await message.channel.send(AIDE)
        return

    if not texte:
        await message.channel.send("📝 Envoie ta réponse **en texte**. Tape `!aide` pour les règles.")
        return

    guild = client.get_guild(SERVER_ID)
    if not guild:
        await message.channel.send("⚠️ Serveur introuvable, préviens un organisateur.")
        return

    member = guild.get_member(message.author.id)
    if member is None:
        try:
            member = await guild.fetch_member(message.author.id)
        except discord.NotFound:
            await message.channel.send("❌ Tu dois être membre du serveur pour participer.")
            return
        except discord.HTTPException:
            await message.channel.send("⚠️ Erreur Discord, réessaie dans un instant (ta tentative n'est pas comptée).")
            return

    # Une seule tentative par période : on vérifie et on enregistre d'un bloc
    async with verrou:
        rafraichir_periode()

        if member.id in deja_tente:
            prochain = int(prochain_reset(maintenant()).timestamp())
            await message.channel.send(
                f"⏳ Tu as déjà utilisé ta tentative. Prochaine possible <t:{prochain}:R> (à midi)."
            )
            return

        correct = reponse_correcte(texte)
        deja_tente.add(member.id)  # la tentative est comptée tout de suite

    # Visible dans les logs Render (pour repérer les noms de personnages)
    logger.info(f"Tentative de {member} ({member.id}) : {'OK' if correct else 'faux'} — {texte!r}")

    await message.channel.send("Bonne réponse" if correct else "Mauvaise réponse")


# ================================================================
# DÉMARRAGE
# ================================================================
if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Variable DISCORD_TOKEN manquante.")
    if not REPONSES:
        raise SystemExit("Variable REPONSES manquante (ex : grenouille; une grenouille).")

    start_web()  # mini serveur web pour Render
    client.run(TOKEN, log_handler=None)
