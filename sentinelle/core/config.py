"""
Sentinelle Spatiale — Chargement centralisé de la configuration
Fusionne les variables du fichier d'environnement (secrets) et du
config.yaml (paramètres).
"""

import logging
import os
from pathlib import Path

import yaml

from .env_file import charger_env

# Racine du projet (sentinelle/core/config.py -> remonte de 2 niveaux)
BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_PATH = BASE_DIR / "config.yaml"

# Charge les variables d'environnement. Sans SENTINELLE_ENV_FILE, le
# comportement historique (BASE_DIR/.env) est conservé ; avec la variable,
# le fichier externe est obligatoire et aucun repli silencieux n'est fait.
ENV_FILE = charger_env()

logger = logging.getLogger(__name__)


def load_config(path="config.yaml"):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


#: Salons du serveur COMMUNAUTAIRE. Depuis la demande 05/11, cosmos
#: violent, exoplanètes, aurores et géocroiseurs n'ont PLUS de salon
#: dédié : tout est regroupé dans `detections`, sauf les grosses tempêtes
#: géomagnétiques (Kp ≥ 7) qui vont dans `alertes` (routage :
#: `diffusion_temps_reel.salon_public`). Chaque nom donne la variable
#: `WEBHOOK_PUBLIC_<NOM>` — absent = ce salon n'est pas alimenté.
SALONS_PUBLICS = (
    "lancements",
    "eclipses",
    "meteores",
    "cometes",
    "missions",
    # Suggestion 18/11 : l'APOD a désormais son salon public. Il reste
    # exclu du digest hebdomadaire (voir diffusion_publique).
    "apod",
    "anecdotes",
    "recap",
    "alertes",
    "detections",
    # Journal de bord EXCLUSIF du serveur public, réservé au rôle Admin.
    # Il ne reçoit pas le #logs privé : `core.logs_publics` y publie le
    # bilan des messages publics du jour et l'état du pont temps réel.
    "logs",
)

class Config:
    """
    Singleton simple qui centralise toute la configuration du projet :
    - secrets (.env)
    - paramètres (config.yaml)
    """

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._load()
        return cls._instance

    def _load(self):
        # --- Clés API (secrets) ---
        # APOD : OPTIONNELLE depuis le 26/11/2026 (P01). WordPress est la
        # source officielle sans clé ; la clé ne sert qu'au repli
        # api.nasa.gov, archivé le 01/12/2026. Absente = repli désactivé,
        # démarrage nominal (ne plus la rendre bloquante).
        self.NASA_API_KEY = os.getenv("NASA_API_KEY")
        self.GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
        # TNS (Transient Name Server, IAU) — OPTIONNELLE mais gratuite :
        # sans elle, les supernovae arrivent via ATel seulement (moins direct).
        self.TNS_API_KEY = os.getenv("TNS_API_KEY")
        # X (Twitter) — OPTIONNELLE : sans ce Bearer Token, la raison
        # d'échec d'un lancement reste lue dans LL2 uniquement.
        self.X_BEARER_TOKEN = os.getenv("X_BEARER_TOKEN")
        # Space-Track (TIP) — identifiants de session, pas de clé API.
        # Optionnels : sans eux, le module rentrees signale l'absence dans
        # #logs et ne tape aucune API ; le reste de la Sentinelle vit.
        self.SPACETRACK_IDENTITY = os.getenv("SPACETRACK_IDENTITY")
        self.SPACETRACK_PASSWORD = os.getenv("SPACETRACK_PASSWORD")
        self.SPACETRACK_BASE_URL = os.getenv("SPACETRACK_BASE_URL")

        # --- Webhooks Discord (secrets) ---
        self.WEBHOOKS = {
            "lancements": os.getenv("WEBHOOK_LANCEMENTS"),
            "missions": os.getenv("WEBHOOK_MISSIONS"),
            "exoplanetes": os.getenv("WEBHOOK_EXOPLANETES"),
            "cosmos_violent": os.getenv("WEBHOOK_COSMOS_VIOLENT"),
            "cometes": os.getenv("WEBHOOK_COMETES"),
            "meteores": os.getenv("WEBHOOK_METEORES"),
            "eclipses": os.getenv("WEBHOOK_ECLIPSES"),
            "transits": os.getenv("WEBHOOK_TRANSITS"),
            "aurores": os.getenv("WEBHOOK_AURORES"),
            "geocroiseurs": os.getenv("WEBHOOK_GEOCROISEURS"),
            "apod": os.getenv("WEBHOOK_APOD"),
            "ciel_du_jour": os.getenv("WEBHOOK_CIEL_DU_JOUR"),
            "anecdotes": os.getenv("WEBHOOK_ANECDOTES"),
            "logs": os.getenv("WEBHOOK_LOGS"),
        }

        # --- Paramètres généraux (config.yaml) ---
        if not CONFIG_PATH.exists():
            raise FileNotFoundError(f"❌ config.yaml introuvable : {CONFIG_PATH}")

        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            self._yaml_data = yaml.safe_load(f)

        self.LIEUX = self._yaml_data.get("lieux", {})
        self.SEUILS = self._yaml_data.get("seuils", {})
        self.PALIERS = self._yaml_data.get("paliers", {})
        self.HORAIRES = self._yaml_data.get("horaires", {})
        self.CATEGORIES = self._yaml_data.get("categories", {})
        self.FILTRES = self._yaml_data.get("filtres", {})
        # Mentions `<:radar_...:id>` des émojis personnalisés du serveur
        # public. Table séparée de `categories.*.emoji` (Unicode, privé) :
        # les IDs Discord changent si un émoji est recréé.
        self.EMOJIS_PUBLICS = self._yaml_data.get("emojis_publics", {})
        self.SCHEDULER_CONFIG = self._yaml_data.get("scheduler", {})
        # P09-C2 : seuils, filtrage et cycle de vie des rentrées. Section
        # optionnelle : une config sans `rentrees_alertes` garde les défauts
        # du module (aucun démarrage cassé).
        self.RENTREES_ALERTES = self._yaml_data.get("rentrees_alertes", {})

        # --- Jour J : protocole d'inauguration (6.2) ---
        # Ces secrets ne servent QUE pour le démarrage officiel sur la VM :
        # le jour J, la passerelle discord.py reçoit le clic sur le bouton,
        # purge les salons puis lance le cycle initial. Inutiles ensuite
        # (fonctionnement nominal 100 % webhooks).
        self.DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
        self.DISCORD_SALON_INAUGURATION = os.getenv("DISCORD_SALON_INAUGURATION")
        self.DISCORD_GUILD_ID = int(os.getenv("DISCORD_GUILD_ID", 0))

        # --- Mode test (5.2.2, retour 29/09 : "salon de test séparé") ---
        # WEBHOOK_TEST (secret .env) : si défini ET MODE_TEST=1, TOUS les
        # envois/éditions de TOUS les modules sont redirigés vers CE webhook
        # unique (le salon #test) — zéro risque pour les salons publics.
        # Les webhooks sont résolus paresseusement (au moment de l'envoi) :
        # on peut activer/désactiver le mode en changeant .env + restart,
        # sans toucher au code.
        self.WEBHOOK_TEST = os.getenv("WEBHOOK_TEST")
        self.MODE_TEST = os.getenv("MODE_TEST", "0") == "1" and bool(self.WEBHOOK_TEST)

        # ── Serveur communautaire (05/11/2026) ───────────────────
        # Second serveur, entièrement OPTIONNEL : ces webhooks ne sont
        # JAMAIS exigés par validate() — absents = diffusion publique
        # désactivée. Une instance privée sans serveur public doit
        # démarrer exactement comme avant.
        self.PUBLIC_GUILD_ID = int(os.getenv("DISCORD_GUILD_ID_PUBLIC") or 0)
        # Décision 05/11 : AUCUNE commande publique tant que les rôles ne
        # sont pas en place (« personne, pour l'instant »).
        self.COMMANDES_PUBLIQUES = os.getenv("COMMANDES_PUBLIQUES", "0") == "1"
        # Salon #rôles où publier le panneau d'abonnements à boutons (0 =
        # pas de panneau). Le bot y poste une fois, puis met à jour par
        # interaction. Décision 05/11 : salon DÉDIÉ, plus #alertes.
        self.SALON_ABONNEMENTS = int(os.getenv("DISCORD_SALON_ABONNEMENTS") or 0)
        # Salon #rules, cité par la bienvenue depuis le 07/11 : le message
        # pointe les DEUX étapes du parcours (lire les règles, puis accepter
        # dans #rôles). 0 = lien omis, le message reste valable (repli).
        self.SALON_REGLES = int(os.getenv("DISCORD_SALON_REGLES") or 0)
        # Salon des suggestions (#suggestions-retours) : porte le panneau de
        # TICKETS (07/11), chaque demande ouvrant un salon privé auteur +
        # Admin. 0 = panneau non publié, les tickets restent inactifs.
        self.SALON_SUGGESTIONS = int(os.getenv("DISCORD_SALON_SUGGESTIONS") or 0)
        # Salon d'accueil (#landing-pad) : le bot y souhaite la bienvenue aux
        # nouveaux membres, en UNE ligne, avec un lien vers #rôles. 0 =
        # bienvenue désactivée — et donc AUCUNE demande de l'intent
        # `members`, qui est privilégié (cf. commandes.py).
        self.SALON_BIENVENUE = int(os.getenv("DISCORD_SALON_BIENVENUE") or 0)
        # Salon des messages d'XP (#🏅-niveaux, catégorie « arrivants »).
        # 0 = messages de niveau désactivés.
        self.SALON_NIVEAUX = int(os.getenv("DISCORD_SALON_NIVEAUX") or 0)
        # Salons créés par l'utilisateur le 17/11/2026 (#sondages et le
        # vocal « Pour-parler ») : ils ne doivent apparaître qu'aux membres
        # ayant accepté les règles. 0 = pas de verrou (instance sans ces
        # salons). Les IDs sont renseignés dans le `.env` de la VM.
        self.SALON_SONDAGES = int(os.getenv("DISCORD_SALON_SONDAGES") or 0)
        self.SALON_VOCAL = int(os.getenv("DISCORD_SALON_VOCAL") or 0)
        # Salons STAFF (15/11/2026) : #admin et #tests sont privés (Admin +
        # bot). Le bot les crée au boot s'ils manquent, puis mémorise leurs
        # IDs dans `source_state`. 0 = laisser l'installateur les retrouver
        # ou les créer par leur nom.
        self.SALON_ADMIN = int(os.getenv("DISCORD_SALON_ADMIN") or 0)
        self.SALON_TESTS = int(os.getenv("DISCORD_SALON_TESTS") or 0)
        # Webhook du même salon : le récap hebdomadaire part sans dépendre
        # de la gateway, et les félicitations restent centralisées.
        self.WEBHOOK_PUBLIC_NIVEAUX = os.getenv("WEBHOOK_PUBLIC_NIVEAUX")
        # Un salon par catégorie : `recap` (digest) et `alertes` (gros
        # événements) sont transverses, les autres suivent config.yaml.
        self.WEBHOOKS_PUBLIC = {
            nom: os.getenv(f"WEBHOOK_PUBLIC_{nom.upper()}")
            for nom in SALONS_PUBLICS
        }

    def get_webhook(self, categorie: str) -> str:
        """Retourne l'URL du webhook pour une catégorie donnée.

        Mode test (5.2.2) actif : TOUT est routé vers WEBHOOK_TEST.
        Exception : le webhook "logs" reste lui-même (les erreurs système
        doivent rester dans le vrai salon privé, même en test).
        """
        if self.MODE_TEST and categorie != "logs":
            if not self.WEBHOOK_TEST:
                raise ValueError("❌ MODE_TEST actif mais WEBHOOK_TEST absent du .env")
            url = self.WEBHOOK_TEST
        else:
            url = self.WEBHOOKS.get(categorie)
            if not url:
                raise ValueError(f"❌ Aucun webhook configuré pour la catégorie '{categorie}'")

        # Garde-fou d'indépendance : un envoi privé ne doit jamais partir
        # sur un webhook public, même si les deux variables ont été
        # recopiées par erreur dans le .env.
        if self.est_webhook_public(url):
            raise ValueError(
                f"❌ Le webhook privé '{categorie}' pointe vers un webhook public"
            )
        return url

    def _webhooks_prives(self) -> set[str]:
        return {url for url in self.WEBHOOKS.values() if url}

    def _webhooks_publics(self) -> set[str]:
        urls = {url for url in self.WEBHOOKS_PUBLIC.values() if url}
        if self.WEBHOOK_PUBLIC_NIVEAUX:
            urls.add(self.WEBHOOK_PUBLIC_NIVEAUX)
        return urls

    def est_webhook_prive(self, url: str | None) -> bool:
        """Vrai si l'URL appartient à la configuration du serveur privé."""
        return bool(url) and url in self._webhooks_prives()

    def est_webhook_public(self, url: str | None) -> bool:
        """Vrai si l'URL appartient à la configuration du serveur public."""
        return bool(url) and url in self._webhooks_publics()

    def get_webhook_public(self, nom: str) -> str | None:
        """Webhook du serveur communautaire, ou None (jamais d'exception).

        Contrairement à `get_webhook`, l'absence est un ÉTAT NORMAL : la
        diffusion publique est optionnelle. Lever ici casserait le boot
        d'une instance privée qui n'a pas de serveur public.

        Aucun repli vers `WEBHOOKS` n'est possible : une URL publique qui
        serait identique à un webhook privé est refusée (retour None), pour
        qu'une erreur de copie dans le .env ne puisse pas publier dans le
        salon privé.
        """
        url = self.WEBHOOKS_PUBLIC.get(nom) or None
        if url and self.est_webhook_prive(url):
            logger.error(
                "WEBHOOK_PUBLIC_%s identique à un webhook privé — ignoré",
                nom.upper(),
            )
            return None
        return url

    def get_category_config(self, categorie: str) -> dict:
        """Retourne la config (couleur, emoji, sub_categories) d'une catégorie."""
        return self.CATEGORIES.get(categorie, {})

    def validate(self):
        """Vérifie que les secrets essentiels sont présents."""
        errors = []
        # NASA_API_KEY n'est plus essentielle : WordPress sert l'APOD sans
        # clé, et le repli legacy est archivé le 01/12/2026 (P01).
        if not self.GEMINI_API_KEY:
            errors.append("GEMINI_API_KEY manquante")
        for name, url in self.WEBHOOKS.items():
            if not url:
                errors.append(f"WEBHOOK_{name.upper()} manquant")

        if errors:
            raise ValueError("❌ Configuration invalide :\n" + "\n".join(f"  - {e}" for e in errors))
        return True

    # Discord — ATTN : ces attributs de CLASSE étaient évalués à
    # l'import (avant la lecture du fichier d'environnement par
    # charger_env, en haut de module) et doublaient ceux de _load() —
    # supprimés (fix 01/10).
    # Logs
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    LOG_MAX_SIZE = 5 * 1024 * 1024  # 5MB
    LOG_BACKUP_COUNT = 5


# Instance unique importable partout : `from sentinelle.core.config import config`
config = Config()