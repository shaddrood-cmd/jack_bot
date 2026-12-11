# ================================================================
#  Jack – Événement de Noël : "l'étoile" (image mystère)
#  Hébergement : Render
#
#  JOUEURS (en message privé au bot) :
#   !réponse  → donner sa réponse (MAX_ESSAIS par période de 24 h, de midi à midi ; 2 par défaut)
#   Le bot répond seulement "Bonne réponse" ou "Mauvaise réponse".
#
#  ADMINS (ID dans ADMIN_IDS), en message privé aussi :
#   !admin                     affiche le menu des commandes admin
#   !star all                  liste des joueurs, essais, trouvé ou non
#   !star ans <pseudo ou id>   toutes les propositions d'un joueur
#   !star ans all              toutes les propositions de tous les joueurs
#   !star reset <pseudo ou id> efface l'historique d'un joueur (il peut rejouer)
#   !star reset hist           efface TOUT l'historique des joueurs
#   !star reset timer all      remet les timers de tout le monde à zéro (historique gardé)
#   !add timer <pseudo ou id> <nombre>   ajoute ce nombre d'essais supplémentaires à un joueur (jusqu'à midi)
#   !add timer all <nombre>              ajoute ce nombre d'essais supplémentaires à tout le monde (jusqu'à midi)
#
#  Variables d'environnement (Render → Environment) :
#   DISCORD_TOKEN    le token du bot
#   SERVER_ID        l'ID du serveur de la guilde
#   REPONSES         réponses acceptées, séparées par ";"  ex : grenouille; une grenouille
#   LOG_CHANNEL_ID   salon de gestion : le bot y copie TOUTES les réponses et s'en sert
#                    de MÉMOIRE (il relit ce salon à chaque démarrage)
#   ADMIN_IDS        ID Discord des admins, séparés par des virgules
#   GUILDE_ROLE_IDS  (optionnel) ID du/des rôles qui veulent dire "membre de la guilde"
#   MAX_ESSAIS       (optionnel) nb de réponses par joueur et par période de 24 h, 2 par défaut
#   MAX_MOTS         (optionnel) nb max de mots par message, 20 par défaut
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
def lire_ids(nom: str) -> list[int]:
    """'123, 456' -> [123, 456] (variable d'environnement `nom`)."""
    brut = os.environ.get(nom, "").replace(" ", "")
    return [int(x) for x in brut.split(",") if x.isdigit()]


def charger_reponses(brut: str) -> list[str]:
    """'grenouille; une grenouille' -> ['grenouille', 'une grenouille']"""
    return [r.strip() for r in (brut or "").split(";") if r.strip()]


TOKEN = os.environ.get("DISCORD_TOKEN")
SERVER_ID = int(os.environ.get("SERVER_ID", "0"))
LOG_CHANNEL_ID = int(os.environ.get("LOG_CHANNEL_ID", "0") or 0)  # 0 = pas de salon de log
MAX_MOTS = int(os.environ.get("MAX_MOTS", "20"))
MAX_ESSAIS = max(1, int(os.environ.get("MAX_ESSAIS", "2") or 2))
ADMIN_IDS = set(lire_ids("ADMIN_IDS"))
GUILDE_ROLE_IDS = set(lire_ids("GUILDE_ROLE_IDS"))
REPONSES = charger_reponses(os.environ.get("REPONSES", ""))

FUSEAU = ZoneInfo("Europe/Paris")
HEURE_RESET = 12  # chaque jour à 12h, tout le monde peut rejouer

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
# OUTILS : texte et réponses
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


def periode_de(ts: int) -> str:
    return periode_id(datetime.fromtimestamp(ts, FUSEAU))


# ================================================================
# DISCORD
# ================================================================
intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.dm_messages = True

client = discord.Client(intents=intents)
AUCUN_PING = discord.AllowedMentions.none()

BONNE, MAUVAISE, REFUSEE = "bonne", "mauvaise", "refusee"

# ---------- Mémoire ----------
# Reconstruite au démarrage depuis le salon de log (si LOG_CHANNEL_ID est défini).
historique: list[dict] = []    # toutes les propositions : ts, uid, nom, user, statut, texte
bonus: dict[int, int] = {}     # joueur -> essais supplémentaires accordés pour la période en cours
bonus_tous: int = 0            # essais supplémentaires accordés à tout le monde pour la période en cours
essais: dict[int, int] = {}    # joueur -> nb d'essais déjà utilisés pendant la période en cours
attend_reponse: set[int] = set()  # a tapé !réponse et doit envoyer sa réponse
periode_courante: str = ""
verrou = asyncio.Lock()        # évite deux messages envoyés exactement en même temps
pret = asyncio.Event()         # levé quand la mémoire a été relue au démarrage

# ---------- Textes ----------
def libelle_quota() -> str:
    return "1 seule réponse" if MAX_ESSAIS == 1 else f"{MAX_ESSAIS} réponses maximum"


MENU = (
    "👋 Salut ! Je ne comprends que certaines commandes. Choisis-en une :\n"
    f"• `!réponse` → pour donner ta réponse ({libelle_quota()} par période de 24 h, de midi à midi)\n"
    "• `!admin` → menu réservé aux admins (organisateurs de l'événement)"
)

REFUS_ADMIN = "🔒 Cette commande est réservée aux admins."

MENU_ADMIN = (
    "🔒 **Menu admin**\n"
    "• `!star all` → la liste des joueurs (guilde ou non, essais, trouvé ou non, dernier essai)\n"
    "• `!star ans <pseudo ou identifiant>` → toutes les propositions d'un joueur\n"
    "• `!star ans all` → toutes les propositions de tous les joueurs\n"
    "• `!star reset <pseudo ou identifiant>` → efface l'historique d'un joueur (il peut rejouer)\n"
    "• `!star reset hist` → efface TOUT l'historique des joueurs\n"
    f"• `!star reset timer all` → remet les timers de tout le monde à zéro (chacun retrouve ses {MAX_ESSAIS} essais, l'historique est gardé)\n"
    "• `!add timer <pseudo ou identifiant> <nombre d'essais>` → ajoute ce nombre d'essais supplémentaires à un joueur\n"
    "• `!add timer all <nombre d'essais>` → ajoute ce nombre d'essais supplémentaires à tout le monde"
)

INVITE_REPONSE = (
    "✍️ Envoie maintenant ta réponse dans ton prochain message : un seul mot est attendu\n"
    f"⚠️ **{libelle_quota().capitalize()} par période de 24 h** (de midi à midi) : réfléchis bien !"
)


def limite_essais(uid: int) -> int:
    """Nombre d'essais autorisés à ce joueur sur la période en cours (quota + bonus)."""
    return MAX_ESSAIS + bonus.get(uid, 0) + bonus_tous


def essais_epuises(uid: int) -> bool:
    return essais.get(uid, 0) >= limite_essais(uid)


def rafraichir_periode() -> None:
    """Remet les compteurs à zéro quand une nouvelle période (midi) commence."""
    global periode_courante, bonus_tous
    actuelle = periode_id(maintenant())
    if actuelle != periode_courante:
        periode_courante = actuelle
        essais.clear()
        bonus.clear()
        bonus_tous = 0
        logger.info(f"Nouvelle période : {actuelle}")


def lire_commande(texte: str) -> tuple[str, str]:
    """'!Réponse  grenouille' -> ('!reponse', 'grenouille'). Pas une commande -> ('', texte)."""
    if not texte.startswith("!"):
        return "", texte
    morceaux = texte.split(maxsplit=1)
    commande = unicodedata.normalize("NFKD", morceaux[0].lower())
    commande = "".join(c for c in commande if not unicodedata.combining(c))
    return commande, (morceaux[1].strip() if len(morceaux) > 1 else "")


def message_deja_tente(uid: int) -> str:
    prochain = int(prochain_reset(maintenant()).timestamp())
    n = limite_essais(uid)
    quota = "ta tentative" if n == 1 else f"tes {n} tentatives"
    return f"⏳ Tu as déjà utilisé {quota}. Prochaine possible <t:{prochain}:R> (à midi)."


def est_guilde(member: discord.Member):
    """True / False selon GUILDE_ROLE_IDS ; None si non configuré."""
    if not GUILDE_ROLE_IDS:
        return None
    return any(r.id in GUILDE_ROLE_IDS for r in member.roles)


def guilde_de(guild, uid: int) -> str:
    """'guilde' / 'hors guilde' / '?' d'après les rôles ACTUELS du joueur sur le serveur."""
    membre = guild.get_member(uid) if guild else None
    return TEXTE_GUILDE[est_guilde(membre) if membre else None].lower()


# ================================================================
# SALON DE LOG = journal + mémoire du bot
# ================================================================
STYLE_LOG = {
    BONNE: (discord.Color.green(), "✅ BONNE RÉPONSE"),
    MAUVAISE: (discord.Color.red(), "❌ Mauvaise réponse"),
    REFUSEE: (discord.Color.light_grey(), "⏳ Réponse refusée (quota d'essais atteint sur cette période)"),
}
TEXTE_GUILDE = {True: "Guilde", False: "Hors guilde", None: "?"}
CHAMP_HEURE, CHAMP_PSEUDO, CHAMP_GRADE = "🕐 Heure", "👤 Pseudo", "🎖️ Grade"
CHAMP_REPONSE = "💬 Réponse"


def _echapper(texte: str) -> str:
    return discord.utils.escape_markdown(discord.utils.escape_mentions(texte))


def _deseschapper(texte: str) -> str:
    return re.sub(r"\\(.)", r"\1", texte.replace("​", ""), flags=re.S)


async def envoyer_log(guild: discord.Guild, member: discord.Member, entree: dict) -> None:
    """Copie la réponse dans le salon de log : heure, pseudo, grade, réponse."""
    if not LOG_CHANNEL_ID:
        return
    canal = guild.get_channel(LOG_CHANNEL_ID)
    if canal is None:
        logger.warning("Salon de log introuvable (LOG_CHANNEL_ID).")
        return

    couleur, titre = STYLE_LOG[entree["statut"]]
    role = member.top_role  # le rôle le plus haut = le grade affiché sur le serveur
    grade = "Aucun grade" if role.is_default() else _echapper(role.name)
    quand = datetime.fromtimestamp(entree["ts"], FUSEAU)

    embed = discord.Embed(title=titre, color=couleur)
    embed.add_field(name=CHAMP_HEURE, value=quand.strftime("%d/%m/%Y à %H:%M:%S"), inline=True)
    embed.add_field(
        name=CHAMP_PSEUDO,
        value=f"{_echapper(entree['nom'])} (@{entree['user']}) {member.mention}",
        inline=True,
    )
    embed.add_field(name=CHAMP_GRADE, value=grade, inline=True)
    embed.add_field(name=CHAMP_REPONSE, value=_echapper(entree["texte"])[:1000] or "(vide)", inline=False)
    embed.set_footer(text=f"id {entree['uid']} · {entree['ts']}")  # lu au redémarrage : ne pas modifier

    try:
        await canal.send(embed=embed, allowed_mentions=AUCUN_PING)
    except discord.HTTPException as e:  # inclut Forbidden
        logger.error(f"Impossible d'écrire dans le salon de log : {e}")


async def envoyer_marqueur(guild: discord.Guild, titre: str, auteur, pied: str, detail: str = "") -> None:
    """Écrit dans le salon de log un événement d'administration (reset, effacement...).

    Au redémarrage, le bot relit ces marqueurs pour ne pas "ressusciter" ce qui a été effacé.
    """
    if not LOG_CHANNEL_ID or guild is None:
        return
    canal = guild.get_channel(LOG_CHANNEL_ID)
    if canal is None:
        return
    embed = discord.Embed(title=titre, color=discord.Color.light_grey())
    embed.add_field(name="Par", value=_echapper(getattr(auteur, "display_name", str(auteur))))
    if detail:
        embed.add_field(name="Détail", value=_echapper(detail)[:500])
    embed.set_footer(text=pied)
    try:
        await canal.send(embed=embed, allowed_mentions=AUCUN_PING)
    except discord.HTTPException as e:
        logger.error(f"Impossible d'écrire dans le salon de log : {e}")


def lire_embed(embed):
    """Relit un embed écrit par envoyer_log. Renvoie ('reset', ts) ou ('essai', entree) ou None."""
    pied = getattr(getattr(embed, "footer", None), "text", None) or ""
    m = re.fullmatch(r"reset · (\d+)", pied)
    if m:
        return "reset", int(m.group(1))
    m = re.fullmatch(r"bonus (\d+) \+(\d+) · (\d+)", pied)
    if m:
        return "bonus_joueur", (int(m.group(1)), int(m.group(3)), int(m.group(2)))
    m = re.fullmatch(r"bonus all \+(\d+) · (\d+)", pied)
    if m:
        return "bonus_tous", (int(m.group(2)), int(m.group(1)))
    m = re.fullmatch(r"bonus (\d+) · (\d+)", pied)           # ancien format : 1 essai
    if m:
        return "bonus_joueur", (int(m.group(1)), int(m.group(2)), 1)
    m = re.fullmatch(r"bonus all · (\d+)", pied)               # ancien format : 1 essai
    if m:
        return "bonus_tous", (int(m.group(1)), 1)
    m = re.fullmatch(r"timer (\d+) · (\d+)", pied)
    if m:
        return "timer_joueur", (int(m.group(1)), int(m.group(2)))
    if re.fullmatch(r"purge · \d+", pied):
        return "purge_tout", None
    m = re.fullmatch(r"purge (\d+) · \d+", pied)
    if m:
        return "purge_joueur", int(m.group(1))
    m = re.fullmatch(r"id (\d+) · (\d+)", pied)
    if not m:
        return None

    titre = embed.title or ""
    statut = BONNE if titre.startswith("✅") else REFUSEE if titre.startswith("⏳") else MAUVAISE
    champs = {f.name: f.value for f in embed.fields}
    pseudo = re.fullmatch(r"(.*) \(@([^)]*)\) <@\d+>", champs.get(CHAMP_PSEUDO, ""), flags=re.S)
    return "essai", {
        "ts": int(m.group(2)),
        "uid": int(m.group(1)),
        "nom": _deseschapper(pseudo.group(1)) if pseudo else "?",
        "user": pseudo.group(2) if pseudo else "?",
        "statut": statut,
        "texte": _deseschapper(champs.get(CHAMP_REPONSE, "")),
    }


async def restaurer_historique(guild: discord.Guild) -> None:
    """Relit le salon de log pour retrouver tout l'historique après un redémarrage.

    Sur l'offre gratuite de Render le bot redémarre de temps en temps et perd sa
    mémoire : grâce à ça il sait toujours qui a déjà joué.
    """
    rafraichir_periode()
    if not LOG_CHANNEL_ID:
        logger.warning("LOG_CHANNEL_ID absent : l'historique est perdu à chaque redémarrage !")
        return
    canal = guild.get_channel(LOG_CHANNEL_ID)
    if canal is None:
        logger.warning("Salon de log introuvable : impossible de restaurer l'historique.")
        return

    global bonus_tous
    historique.clear()
    essais.clear()
    bonus.clear()
    bonus_tous = 0
    try:
        async for msg in canal.history(limit=None, oldest_first=True):
            if msg.author != client.user or not msg.embeds:
                continue
            lu = lire_embed(msg.embeds[0])
            if lu is None:
                continue
            genre, valeur = lu
            if genre == "reset":
                if periode_de(valeur) == periode_courante:
                    essais.clear()
                    bonus.clear()
                    bonus_tous = 0
                continue
            if genre == "timer_joueur":
                uid_t, ts_t = valeur
                if periode_de(ts_t) == periode_courante:
                    essais.pop(uid_t, None)
                continue
            if genre == "bonus_joueur":
                uid_b, ts_b, n_b = valeur
                if periode_de(ts_b) == periode_courante:
                    bonus[uid_b] = bonus.get(uid_b, 0) + n_b
                continue
            if genre == "bonus_tous":
                ts_b, n_b = valeur
                if periode_de(ts_b) == periode_courante:
                    bonus_tous += n_b
                continue
            if genre == "purge_tout":
                historique.clear()
                essais.clear()
                bonus.clear()
                bonus_tous = 0
                continue
            if genre == "purge_joueur":
                historique[:] = [e for e in historique if e["uid"] != valeur]
                essais.pop(valeur, None)
                bonus.pop(valeur, None)
                continue
            historique.append(valeur)
            if valeur["statut"] != REFUSEE and periode_de(valeur["ts"]) == periode_courante:
                essais[valeur["uid"]] = essais.get(valeur["uid"], 0) + 1
    except discord.Forbidden:
        logger.error("Le bot ne peut pas lire l'historique du salon de log (permission 'Voir les anciens messages').")
        return
    logger.info(
        f"Historique restauré : {len(historique)} propositions, "
        f"{len(essais)} joueurs ont déjà tenté sur la période en cours ({sum(essais.values())} essais utilisés, "
        f"bonus : {bonus_tous} pour tous, {sum(bonus.values())} individuels)"
    )


# ================================================================
# COMMANDES ADMIN : !star ... et !add timer ...
# ================================================================
def fmt_heure(ts: int) -> str:
    return datetime.fromtimestamp(ts, FUSEAU).strftime("%d/%m %H:%M")


def court(texte: str, n: int = 150) -> str:
    texte = " ".join(texte.split())
    return texte if len(texte) <= n else texte[: n - 1] + "…"


ETIQUETTE = {BONNE: "✅ bonne", MAUVAISE: "❌ fausse", REFUSEE: "⏳ refusée (quota atteint)"}


async def envoyer_long(channel, lignes: list[str], entete: str = "") -> None:
    """Envoie des lignes en plusieurs messages (Discord limite à 2000 caractères)."""
    morceau = entete
    for ligne in lignes:
        if morceau and len(morceau) + len(ligne) + 1 > 1900:
            await channel.send(morceau, allowed_mentions=AUCUN_PING)
            morceau = ""
        morceau += ("\n" if morceau else "") + ligne
    if morceau:
        await channel.send(morceau, allowed_mentions=AUCUN_PING)


def joueurs_connus() -> dict[int, dict]:
    """uid -> dernières infos connues (nom, user) + stats."""
    res: dict[int, dict] = {}
    for e in historique:
        j = res.setdefault(e["uid"], {"uid": e["uid"], "essais": 0, "trouve": False, "dernier": 0})
        j.update(nom=e["nom"], user=e["user"])
        if e["statut"] != REFUSEE:
            j["essais"] += 1
        if e["statut"] == BONNE:
            j["trouve"] = True
        j["dernier"] = max(j["dernier"], e["ts"])
    return res


def chercher_joueurs(requete: str) -> list[int]:
    """Cherche par identifiant, <@mention>, pseudo ou nom d'utilisateur."""
    connus = joueurs_connus()
    m = re.search(r"<@!?(\d+)>", requete) or re.search(r"\b(\d{15,20})\b", requete)
    if m:
        return [int(m.group(1))] if int(m.group(1)) in connus else []

    q = " ".join(mots(requete))
    if not q:
        return []
    noms = {uid: (" ".join(mots(j["nom"])), " ".join(mots(j["user"]))) for uid, j in connus.items()}
    exact = [uid for uid, n in noms.items() if q in n]
    if exact:
        return exact
    return [uid for uid, (nom, user) in noms.items() if q in nom or q in user]


async def cmd_joueurs(channel, guild) -> None:
    connus = sorted(joueurs_connus().values(), key=lambda j: j["dernier"], reverse=True)
    if not connus:
        await channel.send("Aucun joueur pour l'instant.")
        return
    trouveurs = sum(1 for j in connus if j["trouve"])
    lignes = [
        f"• **{court(j['nom'], 40)}** (@{j['user']}) — {guilde_de(guild, j['uid'])} — "
        f"{j['essais']} essai{'s' if j['essais'] > 1 else ''} — "
        f"{'✅ a trouvé' if j['trouve'] else '❌ pas trouvé'} — dernier : {fmt_heure(j['dernier'])}"
        for j in connus
    ]
    await envoyer_long(channel, lignes, f"👥 **{len(connus)} joueurs** dont {trouveurs} ont trouvé (du plus récent au plus ancien) :")


async def cmd_joueur(channel, guild, requete: str) -> None:
    if not requete:
        await channel.send("Utilisation : `!star ans <pseudo ou identifiant>` (ou `!star ans all` pour tout le monde)")
        return
    trouves = chercher_joueurs(requete)
    if not trouves:
        await channel.send("Aucun joueur trouvé. Essaie avec le pseudo, le nom d'utilisateur ou l'identifiant (`!star all` pour la liste).")
        return
    connus = joueurs_connus()
    if len(trouves) > 1:
        lignes = [f"• {connus[u]['nom']} (@{connus[u]['user']}) — `{u}`" for u in trouves[:20]]
        await envoyer_long(channel, lignes, "Plusieurs joueurs correspondent, précise avec l'identifiant :")
        return

    uid = trouves[0]
    j = connus[uid]
    lignes = [
        f"{fmt_heure(e['ts'])} — {ETIQUETTE[e['statut']]} — « {court(e['texte'])} »"
        for e in historique if e["uid"] == uid
    ]
    entete = (
        f"👤 **{j['nom']}** (@{j['user']}) — {guilde_de(guild, uid)} — "
        f"{'✅ a trouvé' if j['trouve'] else '❌ pas trouvé'} — {len(lignes)} proposition(s) :"
    )
    await envoyer_long(channel, lignes, entete)


async def cmd_propositions(channel) -> None:
    """Toutes les propositions de tous les joueurs, de la plus ancienne à la plus récente."""
    if not historique:
        await channel.send("Aucune proposition pour l'instant.")
        return
    lignes = [
        f"{fmt_heure(e['ts'])} — **{court(e['nom'], 40)}** — {ETIQUETTE[e['statut']]} — « {court(e['texte'], 120)} »"
        for e in historique
    ]
    await envoyer_long(
        channel, lignes,
        f"📜 **{len(historique)} propositions** de {len(joueurs_connus())} joueurs, de la plus ancienne à la plus récente :",
    )


async def cmd_reset(channel, guild, auteur, requete: str) -> None:
    global bonus_tous
    if not requete:
        await channel.send(
            "Utilisation :\n• `!star reset <pseudo ou identifiant>` → efface un joueur\n"
            "• `!star reset hist` → efface tout l'historique\n"
            "• `!star reset timer all` → remet les timers de tout le monde à zéro"
        )
        return
    ts = int(maintenant().timestamp())

    if " ".join(mots(requete)) == "hist":
        async with verrou:
            nb, nj = len(historique), len(joueurs_connus())
            historique.clear()
            essais.clear()
            bonus.clear()
            bonus_tous = 0
            attend_reponse.clear()
        logger.info(f"Historique entièrement effacé par {auteur} ({nb} propositions)")
        await channel.send(f"🧹 Historique effacé : {nb} propositions de {nj} joueurs. Tout le monde peut rejouer.")
        await envoyer_marqueur(guild, "🧹 Historique entièrement effacé", auteur, f"purge · {ts}", f"{nb} propositions, {nj} joueurs")
        return

    if " ".join(mots(requete)) == "timer all":
        async with verrou:
            rafraichir_periode()
            nb = len(essais)
            essais.clear()
            bonus.clear()
            bonus_tous = 0
            attend_reponse.clear()
        logger.info(f"Timers de tout le monde réinitialisés par {auteur} ({nb} joueurs concernés)")
        await channel.send(
            f"⏱️ Timers de **tout le monde** réinitialisés : chacun retrouve ses {MAX_ESSAIS} essais "
            f"({nb} joueur{'s' if nb > 1 else ''} concerné{'s' if nb > 1 else ''}). L'historique est gardé."
        )
        await envoyer_marqueur(guild, "⏱️ Timers de tout le monde réinitialisés", auteur, f"reset · {ts}")
        return

    trouves = chercher_joueurs(requete)
    if not trouves:
        await channel.send("Aucun joueur trouvé (voir `!star all`).")
        return
    connus = joueurs_connus()
    if len(trouves) > 1:
        lignes = [f"• {connus[u]['nom']} (@{connus[u]['user']}) — `{u}`" for u in trouves[:20]]
        await envoyer_long(channel, lignes, "Plusieurs joueurs correspondent, précise avec l'identifiant :")
        return

    uid = trouves[0]
    nom = connus[uid]["nom"]
    async with verrou:
        nb = sum(1 for e in historique if e["uid"] == uid)
        historique[:] = [e for e in historique if e["uid"] != uid]
        essais.pop(uid, None)
        bonus.pop(uid, None)
        attend_reponse.discard(uid)
    logger.info(f"Historique de {nom} ({uid}) effacé par {auteur} ({nb} propositions)")
    await channel.send(f"🧹 Historique de **{nom}** effacé ({nb} propositions). Il peut rejouer tout de suite.")
    await envoyer_marqueur(guild, f"🧹 Historique effacé : {nom}", auteur, f"purge {uid} · {ts}", f"{nb} propositions")


NB_MAX_BONUS = 20  # garde-fou contre une faute de frappe (ex. un identifiant pris pour un nombre)


def separer_nombre(requete: str):
    """'jack 3' -> ('jack', 3) ; 'all 2' -> ('all', 2) ; 'jack' -> ('jack', None).

    Le nombre est le DERNIER mot, s'il est composé de 1 à 3 chiffres (un identifiant Discord n'est pas pris pour un nombre).
    """
    morceaux = requete.split()
    if len(morceaux) >= 2 and re.fullmatch(r"\+?\d{1,3}", morceaux[-1]):
        return " ".join(morceaux[:-1]), int(morceaux[-1])
    return requete.strip(), None


def pluriel_essais(n: int) -> str:
    return "Un essai supplémentaire a été ajouté" if n == 1 else f"{n} essais supplémentaires ont été ajoutés"


async def cmd_add_timer(channel, guild, auteur, requete: str) -> None:
    """Ajoute des essais supplémentaires (valables jusqu'à midi) à un joueur ou à tout le monde."""
    global bonus_tous
    cible, n = separer_nombre(requete)
    if not cible or n is None:
        await channel.send(
            "Utilisation :\n"
            "• `!add timer <pseudo ou identifiant> <nombre d'essais>` → ex : `!add timer Shad 2`\n"
            "• `!add timer all <nombre d'essais>` → ex : `!add timer all 1`"
        )
        return
    if not 1 <= n <= NB_MAX_BONUS:
        await channel.send(f"⚠️ Le nombre d'essais doit être compris entre 1 et {NB_MAX_BONUS}.")
        return
    ts = int(maintenant().timestamp())
    essais_txt = "essai" if n == 1 else "essais"

    if " ".join(mots(cible)) == "all":
        async with verrou:
            rafraichir_periode()
            bonus_tous += n
            total = MAX_ESSAIS + bonus_tous
        logger.info(f"+{n} essai(s) pour tout le monde, par {auteur}")
        await channel.send(
            f"➕ {pluriel_essais(n)} pour **tout le monde** (jusqu'à midi). "
            f"Chacun a maintenant {total} essais, plus les bonus individuels."
        )
        await envoyer_marqueur(guild, f"➕ +{n} {essais_txt} pour tout le monde", auteur, f"bonus all +{n} · {ts}")
        return

    connus = joueurs_connus()
    trouves = chercher_joueurs(cible)
    if not trouves:
        # joueur qui n'a encore rien proposé : on accepte son identifiant s'il est sur le serveur
        m = re.search(r"<@!?(\d+)>", cible) or re.search(r"\b(\d{15,20})\b", cible)
        membre = guild.get_member(int(m.group(1))) if (m and guild) else None
        if membre is None:
            await channel.send("Aucun joueur trouvé (voir `!star all`).")
            return
        trouves = [membre.id]
        connus[membre.id] = {"nom": membre.display_name, "user": membre.name}
    if len(trouves) > 1:
        lignes = [f"• {connus[u]['nom']} (@{connus[u]['user']}) — `{u}`" for u in trouves[:20]]
        await envoyer_long(channel, lignes, "Plusieurs joueurs correspondent, précise avec l'identifiant :")
        return

    uid = trouves[0]
    nom = connus[uid]["nom"]
    async with verrou:
        rafraichir_periode()
        bonus[uid] = bonus.get(uid, 0) + n
        utilises, total = essais.get(uid, 0), limite_essais(uid)
    logger.info(f"+{n} essai(s) pour {nom} ({uid}), par {auteur}")
    await channel.send(
        f"➕ {pluriel_essais(n)} à **{nom}** (jusqu'à midi). "
        f"Il a maintenant {total} essais, dont {utilises} déjà utilisé{'s' if utilises > 1 else ''}."
    )
    await envoyer_marqueur(guild, f"➕ +{n} {essais_txt} : {nom}", auteur, f"bonus {uid} +{n} · {ts}")


async def commande_star(channel, arguments: str, guild=None, auteur=None) -> None:
    """!star all | !star ans <pseudo> | !star ans all | !star reset <pseudo> | !star reset hist | !star reset timer all"""
    arguments = arguments.strip()
    sous, _, reste = arguments.partition(" ")
    sous_norm = " ".join(mots(sous))
    if not arguments:
        await channel.send(MENU_ADMIN)
    elif " ".join(mots(arguments)) == "all":
        await cmd_joueurs(channel, guild)
    elif sous_norm == "ans":
        if " ".join(mots(reste)) == "all":
            await cmd_propositions(channel)
        else:
            await cmd_joueur(channel, guild, reste.strip())   # un pseudo ou un identifiant
    elif sous_norm == "reset":
        await cmd_reset(channel, guild, auteur, reste.strip())
    else:
        await channel.send(MENU_ADMIN)


async def commande_add(channel, arguments: str, guild=None, auteur=None) -> None:
    """!add timer <pseudo> | !add timer all"""
    sous, _, reste = arguments.strip().partition(" ")
    if " ".join(mots(sous)) == "timer":
        await cmd_add_timer(channel, guild, auteur, reste.strip())
    else:
        await channel.send(MENU_ADMIN)


# ================================================================
# TENTATIVES DES JOUEURS
# ================================================================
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
    guild = member.guild

    # Nombre d essais limité par période : on vérifie et on enregistre d un bloc
    async with verrou:
        rafraichir_periode()
        if essais_epuises(member.id):
            statut = REFUSEE
        else:
            statut = BONNE if reponse_correcte(texte) else MAUVAISE
            essais[member.id] = essais.get(member.id, 0) + 1  # l'essai est compté tout de suite
        entree = {
            "ts": int(maintenant().timestamp()),
            "uid": member.id,
            "nom": member.display_name,
            "user": member.name,
            "statut": statut,
            "texte": " ".join(texte.split())[:1000],
        }
        historique.append(entree)

    logger.info(f"Tentative de {member} ({member.id}) : {statut} — {texte!r}")

    if statut == REFUSEE:
        await message.channel.send(message_deja_tente(member.id))
    else:
        await message.channel.send("Bonne réponse" if statut == BONNE else "Mauvaise réponse")
    await envoyer_log(guild, member, entree)


# ================================================================
# EVENTS
# ================================================================
@client.event
async def on_ready():
    logger.info(f"{client.user} connecté ✅")
    if pret.is_set():
        return  # reconnexion : la mémoire est déjà en place
    rafraichir_periode()
    try:
        guild = client.get_guild(SERVER_ID)
        if not guild:
            logger.error("Serveur introuvable : vérifie SERVER_ID et que le bot est bien invité.")
        else:
            await restaurer_historique(guild)
    except Exception:
        logger.exception("Erreur pendant la restauration de l'historique")
    finally:
        pret.set()


@client.event
async def on_message(message: discord.Message):
    # On ne traite QUE les messages privés des vrais utilisateurs
    if message.author.bot or message.guild is not None:
        return
    await pret.wait()  # on attend que la mémoire soit relue au démarrage

    uid = message.author.id
    est_admin = uid in ADMIN_IDS
    texte = (message.content or "").strip()
    commande, arguments = lire_commande(texte)
    if commande:
        attend_reponse.discard(uid)  # toute commande annule une réponse en attente

    # ---------- commandes admin ----------
    if commande == "!admin":
        await message.channel.send(MENU_ADMIN if est_admin else REFUS_ADMIN)
        return

    if est_admin and commande == "!star":
        await commande_star(message.channel, arguments, client.get_guild(SERVER_ID), message.author)
        return

    if est_admin and commande == "!add":
        await commande_add(message.channel, arguments, client.get_guild(SERVER_ID), message.author)
        return

    # ---------- !réponse ----------
    if commande == "!reponse":
        if arguments:                       # "!réponse grenouille" en un seul message
            await tenter_reponse(message, arguments)
            return
        async with verrou:                  # "!réponse" seul : on attend le message suivant
            rafraichir_periode()
            deja = essais_epuises(uid)
        if deja:
            await message.channel.send(message_deja_tente(uid))
            return
        attend_reponse.add(uid)
        await message.channel.send(INVITE_REPONSE)
        return

    # ---------- autre commande inconnue (ou commande admin d'un non-admin) ----------
    if commande:
        await message.channel.send(MENU)
        return

    # ---------- message normal ----------
    if uid in attend_reponse and texte:     # le joueur vient de taper !réponse
        attend_reponse.discard(uid)
        await tenter_reponse(message, texte)
        return

    await message.channel.send(MENU)  # il parle "au hasard" : on lui montre les commandes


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
