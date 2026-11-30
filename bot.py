# ================================================================
#  Jack – Événement de Noël : "l'image mystère"
#  Hébergement : Render
#
#  Règles :
#   - on parle au bot par MESSAGE PRIVÉ ; il propose un menu de commandes
#     (!réponse, !commande2, !commande3)
#   - 1 seule réponse par personne et par période de 24 h (de midi à midi)
#   - le bot répond seulement "Bonne réponse" ou "Mauvaise réponse"
#
#  Variables d'environnement (Render → Environment) :
#   DISCORD_TOKEN  le token du bot
#   SERVER_ID      l'ID du serveur de la guilde
#   REPONSES       réponses acceptées, séparées par ";"  ex : grenouille; une grenouille
#   MAX_MOTS       (optionnel) nb max de mots par message, 20 par défaut
#   ADMIN_IDS      (optionnel) ID Discord des organisateurs autorisés à utiliser
#                  la commande secrète !sudoshad (plusieurs : séparés par des virgules)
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
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()}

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

# Mémoire (remise à zéro si le bot redémarre)
deja_tente: set[int] = set()         # a déjà utilisé sa tentative pendant la période en cours
attend_reponse: set[int] = set()     # a tapé !réponse et doit envoyer sa réponse
periode_courante: str = ""
verrou = asyncio.Lock()              # évite deux messages envoyés exactement en même temps

MENU = (
    "👋 Salut ! Je ne comprends que certaines commandes. Choisis-en une :\n"
    "• `!réponse` → donner ta réponse\n"
    "• `!commande2` → bientôt disponible\n"
    "• `!commande3` → bientôt disponible"
)

INVITE_REPONSE = (
    "✍️ Envoie maintenant ta réponse dans ton prochain message : ce que tu vois sur l'image, "
    "et le nom de ton personnage si tu es de la guilde.\n"
    "⚠️ **1 seule réponse par période de 24 h** (de midi à midi) : réfléchis bien !"
)

BIENTOT = "🚧 Cette commande n'est pas encore disponible."


def rafraichir_periode() -> None:
    """Vide la liste des tentatives quand une nouvelle période (midi) commence."""
    global periode_courante
    actuelle = periode_id(maintenant())
    if actuelle != periode_courante:
        periode_courante = actuelle
        deja_tente.clear()
        logger.info(f"Nouvelle période : {actuelle}")


def lire_commande(texte: str) -> tuple[str, str]:
    """'!Réponse  grenouille' -> ('!reponse', 'grenouille'). Pas une commande -> ('', texte)."""
    if not texte.startswith("!"):
        return "", texte
    morceaux = texte.split(maxsplit=1)
    commande = unicodedata.normalize("NFKD", morceaux[0].lower())
    commande = "".join(c for c in commande if not unicodedata.combining(c))
    return commande, (morceaux[1].strip() if len(morceaux) > 1 else "")


def message_deja_tente() -> str:
    prochain = int(prochain_reset(maintenant()).timestamp())
    return f"⏳ Tu as déjà utilisé ta tentative. Prochaine possible <t:{prochain}:R> (à midi)."


async def trouver_membre(message: discord.Message):
    """Renvoie le membre du serveur, ou None (après avoir prévenu le joueur)."""
    guild = client.get_guild(SERVER_ID)
    if not guild:
        await message.channel.send("⚠️ Serveur introuvable, préviens un organisateur.")
        return None
    member = guild.get_member(message.author.id)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(message.author.id)
    except discord.NotFound:
        await message.channel.send("❌ Tu dois être membre du serveur pour participer.")
    except discord.HTTPException:
        await message.channel.send("⚠️ Erreur Discord, réessaie dans un instant (ta tentative n'est pas comptée).")
    return None


async def tenter_reponse(message: discord.Message, texte: str) -> None:
    """Enregistre la tentative du joueur et répond Bonne / Mauvaise réponse."""
    member = await trouver_membre(message)
    if member is None:
        return

    # Une seule tentative par période : on vérifie et on enregistre d'un bloc
    async with verrou:
        rafraichir_periode()
        if member.id in deja_tente:
            await message.channel.send(message_deja_tente())
            return
        correct = reponse_correcte(texte)
        deja_tente.add(member.id)  # la tentative est comptée tout de suite

    # Visible dans les logs Render (pour repérer les noms de personnages)
    logger.info(f"Tentative de {member} ({member.id}) : {'OK' if correct else 'faux'} — {texte!r}")

    await message.channel.send("Bonne réponse" if correct else "Mauvaise réponse")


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

    uid = message.author.id
    texte = (message.content or "").strip()
    commande, arguments = lire_commande(texte)

    # ---------- !sudoshad : commande secrète (pas dans le menu), réservée aux ADMIN_IDS ----------
    if commande == "!sudoshad" and uid in ADMIN_IDS:
        async with verrou:
            deja_tente.clear()
            attend_reponse.clear()
        logger.info(f"Période réinitialisée par {message.author} ({uid})")
        await message.channel.send("🔧 Période réinitialisée : tout le monde peut rejouer.")
        return

    # ---------- !réponse ----------
    if commande == "!reponse":
        attend_reponse.discard(uid)
        async with verrou:
            rafraichir_periode()
            if uid in deja_tente:
                await message.channel.send(message_deja_tente())
                return
        if arguments:                       # "!réponse grenouille" en un seul message
            await tenter_reponse(message, arguments)
        else:                               # "!réponse" seul : on attend le message suivant
            attend_reponse.add(uid)
            await message.channel.send(INVITE_REPONSE)
        return

    # ---------- commandes pas encore actives ----------
    if commande in ("!commande2", "!commande3"):
        attend_reponse.discard(uid)
        await message.channel.send(BIENTOT)
        return

    # ---------- autre commande inconnue ----------
    if commande:
        attend_reponse.discard(uid)
        await message.channel.send(MENU)
        return

    # ---------- message normal ----------
    if uid in attend_reponse and texte:     # le joueur vient de taper !réponse
        attend_reponse.discard(uid)
        await tenter_reponse(message, texte)
        return

    await message.channel.send(MENU)        # il parle "au hasard" : on lui montre les commandes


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
