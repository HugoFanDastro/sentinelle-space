"""
Sentinelle Spatiale — Gestion de la base de données SQLite
Système de migrations numérotées + connexion réutilisable.

Défense en profondeur (alerte rouge 09/10, après la 2e perte de BDD prod) :
  1. CAPTEUR  — chaque erreur SQLite est comptée ; ≥3 consécutives → alarme
     🚨 envoyée au salon #logs (anti-spam : 1 alarme/15 min max).
  2. PORTE    — get_connection refuse d'OUVRIR une base qui n'est pas la
     bonne (chmod/rm raté, chemin temporaire, variable écrasée…).
  3. AVAL     — toute requête SQL passe par un wrapper qui REFUSE DROP
     TABLE et DELETE/UPDATE SANS WHERE touches aux tables critiques
     (events, source_state, posted_messages, alert_schedule) : impossible
     de vider la BDD par une requête SQL one-shot.
"""

import logging
import os
import sqlite3
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DB_PATH = BASE_DIR / "sentinelle.db"
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

logger = logging.getLogger("sentinelle.bdd")

# ── 1. CAPTEUR D'ALARME ──────────────────────────────────────────────
_SEUIL_ALARME = 3          # erreurs consécutives avant alarme
_PERIODICITE_ALARME = 900  # secondes (15 min) entre 2 alarmes identiques
_verrou = threading.Lock()
_nb_erreurs_consecutives = 0
_derniere_alarme = 0.0     # epoch UTC du dernier envoi anti-spam

_TABLES_CRITIQUES = ("events", "source_state", "posted_messages", "alert_schedule")


def signaler_erreur_bdd(erreur: Exception, contexte: str = "") -> None:
    """Compteur d'erreurs SQLite consécutives + alarme #logs au seuil.

    SANS BLOCAGE : jamais d'exception propagée vers l'appelant (l'alarme
    ne doit jamais empirer un incident), jamais d'appel Discord bloquant
    au-delà d'un timeout court (requests, 4 s)."""
    import time as _time

    global _nb_erreurs_consecutives, _derniere_alarme
    try:
        with _verrou:
            _nb_erreurs_consecutives += 1
            contexte_courant = contexte or type(erreur).__name__
            doit_alerter = (
                _nb_erreurs_consecutives >= _SEUIL_ALARME
                and (_time.time() - _derniere_alarme) >= _PERIODICITE_ALARME
            )
            if doit_alerter:
                _derniere_alarme = _time.time()
                nb_pour_message = _nb_erreurs_consecutives
    except Exception:  # pragma: no cover — le compteur ne peut pas casser l'appelant
        logger.exception("compteur d'erreurs s'est mué en incident")
        return

    if not doit_alerter:
        return

    # Hors verrou : réseau + Discord, jamais pendant que d'autres threads
    # ouvrent une connexion.
    msg = (
        f"🚨 ALARME BDD — {nb_pour_message} erreurs SQLite CONSÉCUTIVES\n"
        f"Dernière erreur : {type(erreur).__name__} : {erreur}\n"
        f"Contexte : {contexte_courant[:300]}\n"
        f"Suspect n°1 : la base a été vidée (no such table = incident connu "
        f"du 08-09/10). Vérifier {DB_PATH.name} + backups/ + "
        f"~/backup_sentinelle.log"
    )
    logger.critical(msg)
    try:
        from sentinelle.core.discord_log_handler import send_error_to_discord
        send_error_to_discord("BDD — ALARME ROUGE", msg)
    except Exception:  # pragma: no cover
        logger.exception("l'alarme Discord elle-même a échoué (incident en cours)")


def signaler_succes_bdd() -> None:
    """Remet le compteur à zéro (une écriture/lecture qui a marché)."""
    global _nb_erreurs_consecutives
    with _verrou:
        _nb_erreurs_consecutives = 0


def etat_sante_bdd() -> dict:
    """« Santé » lisible par les scripts de supervision : nb erreurs consécutives."""
    with _verrou:
        return {
            "erreurs_consecutives": _nb_erreurs_consecutives,
            "seuil": _SEUIL_ALARME,
            "db_path": str(DB_PATH),
        }


# ── 2. PORTE BLINDÉE ────────────────────────────────────────────────

def _verifier_chemin_autorise(chemin: Path) -> None:
    """Porte 2 : INTERDIT de recréer la base racine prod si elle a disparu.

    Le mécanisme du 09/10 : prod vidée de nuit → sqlite3.connect a recréé
    un fichier VIDE (0/122 octets) sans râler, et 71 redémarrages plus
    tard le service « récupérait » avec une base neuve : 129 events,
    posted_messages et backoffs LL2 à jamais perdus.

    Règles :
      - la base jetable data/sentinelle.db reste ouvrable/créable
        (règle établie des tests VM) ;
      - toute base hors prod (monkeypatch tests, tmp_path) passe ;
      - la base racine ABSENTE = incident grave : alarme + exception,
        JAMAIS de recréation silencieuse ;
      - une PREMIÈRE installation peut l'initialiser explicitement avec
        SENTINELLE_INIT_DB=1 (opt-in unique, jamais posé en production)."""
    chemin = Path(chemin)
    chemin_prod = (BASE_DIR / "sentinelle.db").resolve()
    chemin_jetable = (BASE_DIR / "data" / "sentinelle.db").resolve()
    resolu = chemin.resolve()
    if resolu in (chemin_prod, chemin_jetable) or not resolu.is_relative_to(BASE_DIR):
        base_prod_absente = resolu == chemin_prod and not chemin_prod.exists()
        if base_prod_absente:
            if os.getenv("SENTINELLE_INIT_DB") == "1":
                logger.warning(
                    "Initialisation explicite de la base absente %s "
                    "(SENTINELLE_INIT_DB=1)",
                    chemin_prod,
                )
                return
            raise RuntimeError(
                "🚨 ALARME : la base de données PROD "
                f"{chemin_prod} N'EXISTE PLUS. Refus de la recréer en silence "
                "(elle reviendrait vide, comme dans la nuit du 08-09/10). "
                "Restaurer depuis backups/ — voir ~/backup_sentinelle.log "
                "puis ~/bin_backup_sentinelle.sh."
            )


def get_connection() -> sqlite3.Connection:
    """Ouvre une connexion SQLite avec les clés étrangères activées.

    Passe par la PORTE (2) : refus de recréer une prod devenue absente.
    En cas d'échec d'ouverture, alimente le CAPTEUR (1) — mais laisse
    l'exception remonter : un get_connection qui échoue doit rester un
    appelant qui plante (comportement avant alerte rouge), pas un
    appelant silencieux."""
    chemin = Path(DB_PATH)
    try:
        _verifier_chemin_autorise(chemin)
    except RuntimeError as e:
        signaler_erreur_bdd(e, contexte=f"get_connection({chemin})")
        raise

    try:
        conn = sqlite3.connect(chemin)
    except (sqlite3.OperationalError, sqlite3.DatabaseError, OSError) as e:
        signaler_erreur_bdd(e, contexte=f"sqlite3.connect({chemin})")
        raise

    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row  # permet d'accéder aux colonnes par nom
    return _ConnexionBlindee(conn)


# ── 3. AVAL : SQL destructeur interdit ─────────────────────────────
class _ConnexionBlindee:
    """Wrapper transparent autour d'une connexion SQLite.

    Intercepte execute/executemany/executescript et REFUSE :
      - DROP TABLE / DROP DATABASE sur les tables critiques ;
      - DELETE FROM <critique> sans clause WHERE (vidage complet) ;
      - UPDATE <critique> sans clause WHERE (écrasement global).

    Tout le reste (SELECT, INSERT, UPDATE ciblé, DELETE ciblé, pragmas
    et migrations) passe inchangé : le service ne fait jamais de vidage
    global par SQL one-shot — c'est exactement l'accident du 08-09/10
    qu'on rend STRUCTURELLEMENT impossible.

    Tout le reste des attributs/méthodes (cursor, commit, close) est
    délégué à la connexion réelle via __getattr__."""

    _DESTRUCTEURS = ("DROP TABLE", "DROP DATABASE")

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    # — noyau de vérification —
    def _verifier_sql(self, sql) -> None:
        if not isinstance(sql, str):
            return  # paramétrage bâtard : sqlite lèvera son erreur normale
        haut = sql.strip().upper()
        tables_critiques_MAJ = tuple(t.upper() for t in _TABLES_CRITIQUES)
        table_critique_visee = any(t in haut for t in tables_critiques_MAJ)

        # 1) DROP TABLE / DROP DATABASE sur une table critique
        for pattern in self._DESTRUCTEURS:
            if haut.startswith(pattern) and table_critique_visee:
                raise sqlite3.IntegrityError(
                    f"REFUS : SQL destructeur ({pattern}…) sur une table "
                    f"critique {_TABLES_CRITIQUES} — voir database.py "
                    "(alerte rouge 09/10)."
                )

        # 2) DELETE/UPDATE SANS WHERE sur une table critique = vidage global
        mots = haut.split()
        if mots and mots[0] in ("DELETE", "UPDATE"):
            if table_critique_visee and " WHERE " not in f" {haut} ":
                raise sqlite3.IntegrityError(
                    f"REFUS : {mots[0]} SANS WHERE sur une table critique "
                    f"{_TABLES_CRITIQUES} — vidage global interdit (alerte "
                    "rouge 09/10)."
                )

    # — interceptions —
    # NOTE capteur : la remise à zéro du compteur d'erreurs se fait sur
    # une REQUÊTE réussie (pas sur la connexion) : dans l'incident du
    # 08-09/10, le connect réussissait toujours vers la base vidée,
    # seules les requêtes tombaient en « no such table ».
    def execute(self, sql, params=()):
        self._verifier_sql(sql)
        try:
            retour = self._conn.execute(sql, params)
        except sqlite3.Error as e:
            signaler_erreur_bdd(e, contexte=sql[:200])
            raise
        signaler_succes_bdd()
        return retour

    def executemany(self, sql, seq):
        self._verifier_sql(sql)
        try:
            retour = self._conn.executemany(sql, seq)
        except sqlite3.Error as e:
            signaler_erreur_bdd(e, contexte=sql[:200])
            raise
        signaler_succes_bdd()
        return retour

    def executescript(self, sql):
        self._verifier_sql(sql)
        try:
            retour = self._conn.executescript(sql)
        except sqlite3.Error as e:
            signaler_erreur_bdd(e, contexte=sql[:200])
            raise
        signaler_succes_bdd()
        return retour

    # — délégation transparente —
    def __getattr__(self, nom):
        return getattr(self._conn, nom)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, *args):
        return self._conn.__exit__(*args)


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    """Crée la table qui garde la trace des migrations déjà appliquées."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            nom TEXT PRIMARY KEY,
            date_application TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    conn.commit()


def _get_migrations_appliquees(conn: sqlite3.Connection) -> set:
    rows = conn.execute("SELECT nom FROM schema_migrations").fetchall()
    return {row["nom"] for row in rows}


def appliquer_migrations() -> None:
    """Applique dans l'ordre tous les fichiers .sql non encore joués."""
    conn = get_connection()
    _ensure_migrations_table(conn)
    deja_appliquees = _get_migrations_appliquees(conn)

    fichiers = sorted(MIGRATIONS_DIR.glob("*.sql"))

    if not fichiers:
        print("⚠️  Aucun fichier de migration trouvé.")
        return

    nb_appliquees = 0
    for fichier in fichiers:
        nom = fichier.name
        if nom in deja_appliquees:
            continue

        print(f"📦 Application de la migration : {nom}")
        sql = fichier.read_text(encoding="utf-8")
        conn.executescript(sql)
        conn.execute(
            "INSERT INTO schema_migrations (nom) VALUES (?)", (nom,)
        )
        conn.commit()
        nb_appliquees += 1

    conn.close()

    if nb_appliquees == 0:
        print("✅ Base de données déjà à jour, aucune migration nécessaire.")
    else:
        print(f"✅ {nb_appliquees} migration(s) appliquée(s) avec succès.")


if __name__ == "__main__":
    # Windows : console cp1252 par défaut → les emojis des print() font crasher
    # le script AVANT la migration. On force l'UTF-8 (même pattern que scripts/).
    import sys
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    appliquer_migrations()

# ============================================
# CRUD — events
# ============================================

import json
from datetime import datetime, timezone


def creer_event(
    categorie: str,
    titre: str,
    sous_categorie: str | None = None,
    description: str | None = None,
    date_evenement: str | None = None,
    statut: str = "a_venir",
    donnees_brutes: dict | None = None,
    source: str | None = None,
    external_id: str | None = None,
) -> int:
    """Crée un nouvel événement et retourne son id."""
    conn = get_connection()
    cursor = conn.execute(
        """
        INSERT INTO events (categorie, sous_categorie, titre, description,
                             date_evenement, statut, donnees_brutes,
                             source, external_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            categorie,
            sous_categorie,
            titre,
            description,
            date_evenement,
            statut,
            json.dumps(donnees_brutes, ensure_ascii=False) if donnees_brutes else None,
            source,
            external_id,
        ),
    )
    conn.commit()
    event_id = cursor.lastrowid
    conn.close()
    return event_id


def get_event_par_source(source: str, external_id: str) -> dict | None:
    """Récupère un événement par sa source + identifiant externe (anti-doublon 1.5.5)."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM events WHERE source = ? AND external_id = ?",
        (source, external_id),
    ).fetchone()
    conn.close()
    return _row_to_dict(row) if row else None


def get_event(event_id: int) -> dict | None:
    """Récupère un événement par son id."""
    conn = get_connection()
    row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    conn.close()
    return _row_to_dict(row) if row else None


def get_ids_evenements() -> set[int]:
    """Instantané des ids d'événements (journal de cycle : ce qui a été
    CRÉÉ pendant le passage d'un module). Volumétrie faible (quelques
    milliers de lignes au plus) : un SELECT d'id' suffit et coûte moins
    cher qu'une comparaison de contenu."""
    conn = get_connection()
    rows = conn.execute("SELECT id FROM events").fetchall()
    conn.close()
    return {row[0] for row in rows}


def get_events_par_categorie(categorie: str, statut: str | None = None) -> list[dict]:
    """Récupère tous les événements d'une catégorie (optionnellement filtrés par statut)."""
    conn = get_connection()
    if statut:
        rows = conn.execute(
            "SELECT * FROM events WHERE categorie = ? AND statut = ? ORDER BY date_evenement",
            (categorie, statut),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM events WHERE categorie = ? ORDER BY date_evenement",
            (categorie,),
        ).fetchall()
    conn.close()
    return [_row_to_dict(r) for r in rows]


def get_events_recents(categorie: str, limite: int = 20) -> list[dict]:
    """Les N derniers événements d'une catégorie, du plus récent au plus ancien.

    Sert au rattrapage des résumés Gemini des cartes missions déjà
    publiées : on ne veut pas rescanner tout l'historique à chaque cycle.
    """
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM events WHERE categorie = ? ORDER BY id DESC LIMIT ?",
        (categorie, int(limite)),
    ).fetchall()
    conn.close()
    return [_row_to_dict(r) for r in rows]


def maj_event(event_id: int, **champs) -> None:
    """
    Met à jour un ou plusieurs champs d'un événement.
    Exemple : maj_event(5, statut="reporte", date_evenement="2026-10-01T14:00:00")
    """
    if not champs:
        return

    if "donnees_brutes" in champs and isinstance(champs["donnees_brutes"], dict):
        champs["donnees_brutes"] = json.dumps(champs["donnees_brutes"], ensure_ascii=False)

    champs["date_maj"] = datetime.now(timezone.utc).isoformat()

    colonnes = ", ".join(f"{cle} = ?" for cle in champs)
    valeurs = list(champs.values()) + [event_id]

    conn = get_connection()
    conn.execute(f"UPDATE events SET {colonnes} WHERE id = ?", valeurs)
    conn.commit()
    conn.close()


def supprimer_event(event_id: int) -> None:
    """Supprime un événement (et ses paliers/messages liés grâce au CASCADE)."""
    conn = get_connection()
    conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
    conn.commit()
    conn.close()


def _row_to_dict(row) -> dict:
    """Convertit une Row SQLite en dict Python, en parsant le JSON si présent."""
    d = dict(row)
    if d.get("donnees_brutes"):
        d["donnees_brutes"] = json.loads(d["donnees_brutes"])
    return d

# ============================================
# CRUD — alert_schedule
# ============================================

def creer_palier(event_id: int, palier: str, date_prevue_envoi: str) -> int:
    """Crée un palier de rappel pour un événement et retourne son id."""
    conn = get_connection()
    cursor = conn.execute(
        """
        INSERT INTO alert_schedule (event_id, palier, date_prevue_envoi)
        VALUES (?, ?, ?)
        """,
        (event_id, palier, date_prevue_envoi),
    )
    conn.commit()
    palier_id = cursor.lastrowid
    conn.close()
    return palier_id


def creer_paliers_multiples(event_id: int, paliers: list[tuple[str, str]]) -> list[int]:
    """
    Crée plusieurs paliers d'un coup.
    paliers = [("7j", "2026-10-08T14:30:00+00:00"), ("1j", "2026-10-14T14:30:00+00:00")]
    """
    ids = []
    for palier, date_prevue in paliers:
        ids.append(creer_palier(event_id, palier, date_prevue))
    return ids


def get_paliers_a_envoyer(avant_date: str) -> list[dict]:
    """
    Récupère tous les paliers non-envoyés dont la date prévue est passée (ou = avant_date).
    C'est cette fonction que le scheduler appellera régulièrement.
    """
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT * FROM alert_schedule
        WHERE envoye = 0 AND date_prevue_envoi <= ?
        ORDER BY date_prevue_envoi
        """,
        (avant_date,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_paliers_par_event(event_id: int) -> list[dict]:
    """Récupère tous les paliers d'un événement donné."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM alert_schedule WHERE event_id = ? ORDER BY date_prevue_envoi",
        (event_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def marquer_palier_envoye(palier_id: int) -> None:
    """Marque un palier comme envoyé, avec la date réelle d'envoi."""
    conn = get_connection()
    conn.execute(
        """
        UPDATE alert_schedule
        SET envoye = 1, date_envoi_reel = ?
        WHERE id = ?
        """,
        (datetime.now(timezone.utc).isoformat(), palier_id),
    )
    conn.commit()
    conn.close()


def supprimer_palier(palier_id: int) -> None:
    """Supprime un palier précis (migration douce des anciens rappels)."""
    conn = get_connection()
    conn.execute("DELETE FROM alert_schedule WHERE id = ?", (palier_id,))
    conn.commit()
    conn.close()


def supprimer_paliers_par_event(event_id: int) -> None:
    """
    Supprime tous les paliers d'un événement (utile si la date change
    et qu'on doit recalculer entièrement les paliers — cf. 1.5.4).
    """
    conn = get_connection()
    conn.execute("DELETE FROM alert_schedule WHERE event_id = ?", (event_id,))
    conn.commit()
    conn.close()


# ============================================
# CRUD — posted_messages
# ============================================

def enregistrer_message_discord(
        event_id: int,
        palier: str,
        message_id_discord: str,
        webhook_utilise: str,
) -> int:
    """Enregistre un message Discord envoyé pour pouvoir l'éditer plus tard."""
    conn = get_connection()
    cursor = conn.execute(
        """
        INSERT INTO posted_messages (event_id, palier, message_id_discord, webhook_utilise)
        VALUES (?, ?, ?, ?)
        """,
        (event_id, palier, message_id_discord, webhook_utilise),
    )
    conn.commit()
    msg_id = cursor.lastrowid
    conn.close()
    return msg_id


def get_messages_par_event(event_id: int) -> list[dict]:
    """Récupère tous les messages Discord postés pour un événement.

    Une ligne n'est écrite qu'APRÈS un envoi réussi (tous les appelants
    font `if message_id:` avant d'enregistrer) → une liste vide signifie
    « rien n'a encore été annoncé publiquement », ce que
    `core/journal_cycle.py` exploite pour les mouvements discrets.
    """
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM posted_messages WHERE event_id = ? ORDER BY date_envoi",
        (event_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def supprimer_message_discord(message_id_discord: str) -> None:
    """Supprime la trace d'un message Discord retiré (event conservé).

    Sert au retrait des cartes missions anglaises : la ligne
    `posted_messages` doit disparaître avec le message pour qu'aucune
    édition ultérieure ne vise un message supprimé, et pour que le
    journal de cycle ne le croie plus en ligne.
    """
    conn = get_connection()
    conn.execute(
        "DELETE FROM posted_messages WHERE message_id_discord = ?",
        (str(message_id_discord),),
    )
    conn.commit()
    conn.close()


def compter_messages_apres(webhook: str, date_iso: str) -> int:
    """Compte les traces du même salon après une date (accessibilité fiche).

    P09-C2 : sert à estimer l'éloignement d'une fiche dans le flux sans lire
    l'historique Discord. `datetime()` normalise le format SQLite historique
    (`YYYY-MM-DD HH:MM:SS`) et l'ISO des nouveaux états.
    """
    conn = get_connection()
    row = conn.execute(
        """
        SELECT COUNT(*) FROM posted_messages
        WHERE webhook_utilise = ? AND datetime(date_envoi) >= datetime(?)
        """,
        (str(webhook), str(date_iso)),
    ).fetchone()
    conn.close()
    return int(row[0]) if row else 0


def get_message_par_id_discord(message_id: str) -> dict | None:
    """Retrouve la trace d'un message Discord par son ID (notation des
    anecdotes : réaction sur le message du matin → event → anecdote)."""
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM posted_messages WHERE message_id_discord = ?",
        (str(message_id),),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_messages_par_periode(debut_iso: str, fin_iso: str) -> list[dict]:
    """Messages postés entre deux instants (UTC ISO), joint à leur événement.

    Sert au récap quotidien (3.6) : 'HHhMM — titre' par alerte du jour.
    """
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT pm.id, pm.event_id, pm.palier, pm.message_id_discord,
               pm.webhook_utilise, pm.date_envoi,
               e.titre, e.categorie, e.sous_categorie, e.donnees_brutes
        FROM posted_messages pm
        JOIN events e ON e.id = pm.event_id
        WHERE pm.date_envoi >= ? AND pm.date_envoi < ?
        ORDER BY pm.date_envoi
        """,
        (debut_iso, fin_iso),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def dernier_message_id() -> int:
    """Plus grand id de `posted_messages`.

    Sert de curseur INITIAL à la diffusion publique : sans lui, le premier
    passage rejouerait tout l'historique du serveur privé.
    """
    conn = get_connection()
    row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS max_id FROM posted_messages"
    ).fetchone()
    conn.close()
    return int(row[0]) if row else 0


def get_messages_apres_id(dernier_id: int, limite: int = 100) -> list[dict]:
    """Messages postés APRÈS un id (curseur de diffusion), du plus ancien."""
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT pm.id, pm.event_id, pm.palier, pm.message_id_discord,
               pm.webhook_utilise, pm.date_envoi,
               e.titre, e.description, e.categorie, e.sous_categorie,
               e.donnees_brutes, e.date_evenement
        FROM posted_messages pm
        JOIN events e ON e.id = pm.event_id
        WHERE pm.id > ?
        ORDER BY pm.id
        LIMIT ?
        """,
        (dernier_id, limite),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_message_par_palier(event_id: int, palier: str) -> dict | None:
    """
    Récupère le message Discord envoyé pour un palier spécifique d'un événement.
    Utile pour l'éditer en cas de report (ex: nouvelle date de lancement).
    """
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM posted_messages WHERE event_id = ? AND palier = ? LIMIT 1",
        (event_id, palier),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


# ============================================
# CRUD — source_state
# ============================================

def sauvegarder_state(
        module: str,
        dernier_id_traite: str | None = None,
        donnees_etat: dict | None = None,
) -> None:
    """
    Sauvegarde ou met à jour l'état d'un module.
    Exemple : source_state = {"dernier_id": "exoplanet_12345"}
    """
    conn = get_connection()

    state_json = json.dumps(donnees_etat, ensure_ascii=False) if donnees_etat else None

    # UPSERT (insert ou update selon si la clé existe)
    conn.execute(
        """
        INSERT INTO source_state (module, dernier_id_traite, derniere_execution, donnees_etat)
        VALUES (?, ?, ?, ?) ON CONFLICT(module) DO
        UPDATE SET
            dernier_id_traite = excluded.dernier_id_traite,
            derniere_execution = excluded.derniere_execution,
            donnees_etat = excluded.donnees_etat
        """,
        (
            module,
            dernier_id_traite,
            datetime.now(timezone.utc).isoformat(),
            state_json,
        ),
    )
    conn.commit()
    conn.close()


def charger_state(module: str) -> dict | None:
    """
    Récupère l'état sauvegardé d'un module.
    Retourne None si le module n'a jamais été sauvegardé.
    """
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM source_state WHERE module = ?",
        (module,),
    ).fetchone()
    conn.close()

    if not row:
        return None

    d = dict(row)
    if d.get("donnees_etat"):
        d["donnees_etat"] = json.loads(d["donnees_etat"])
    return d


def get_dernier_id_traite(module: str) -> str | None:
    """Raccourci : récupère directement le dernier ID traité d'un module."""
    state = charger_state(module)
    return state["dernier_id_traite"] if state else None


# ── Images associées aux anecdotes (migration 012, demande 16/11) ──

def get_anecdote_image(titre: str) -> dict | None:
    """Image DÉDIÉE à une anecdote, ou None si aucune association.

    La table `anecdote_images` est la source unique des visuels du pool
    public. Aucun repli générique : l'appelant ne doit rien afficher si
    cette fonction renvoie None (demande 16/11 : une image doit illustrer
    l'anecdote elle-même).
    """
    if not str(titre or "").strip():
        return None
    conn = get_connection()
    row = conn.execute(
        "SELECT titre, image_url, source_url, credit FROM anecdote_images "
        "WHERE titre = ? LIMIT 1",
        (str(titre).strip(),),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


# ── Notes des anecdotes (migration 004, demande 30/09) ────────────

def enregistrer_note_anecdote(
    index_anecdote: int,
    note: int,
    auteur_discord_id: str | None = None,
    message_id_discord: str | None = None,
) -> None:
    """Enregistre (ou remplace) la note 1-5 qu'un lecteur a mise sur une
    anecdote : 1 note par personne et par anecdote, la dernière gagne."""
    if not 1 <= int(note) <= 5:
        raise ValueError(f"note hors bornes : {note}")
    conn = get_connection()
    conn.execute(
        """INSERT INTO anecdote_notes
           (index_anecdote, note, auteur_discord_id, message_id_discord)
           VALUES (?, ?, ?, ?)
           ON CONFLICT (index_anecdote, auteur_discord_id)
           DO UPDATE SET note = excluded.note,
                        message_id_discord = excluded.message_id_discord,
                        date_note = datetime('now')""",
        (int(index_anecdote), int(note), auteur_discord_id, message_id_discord),
    )
    conn.commit()
    conn.close()


def notes_anecdotes() -> dict[int, list[int]]:
    """Toutes les notes : {index_anecdote: [note, note, ...]} (vide = aucune)."""
    conn = get_connection()
    rows = conn.execute("SELECT index_anecdote, note FROM anecdote_notes").fetchall()
    conn.close()
    notes: dict[int, list[int]] = {}
    for r in rows:
        notes.setdefault(int(r["index_anecdote"]), []).append(int(r["note"]))
    return notes


def moyenne_note(index_anecdote: int) -> float | None:
    """Moyenne des notes d'une anecdote (None si jamais notée)."""
    conn = get_connection()
    row = conn.execute(
        "SELECT AVG(note) FROM anecdote_notes WHERE index_anecdote = ?",
        (int(index_anecdote),),
    ).fetchone()
    conn.close()
    return round(float(row[0]), 2) if row and row[0] is not None else None


def reinitialiser_notes_anecdotes() -> int:
    """Efface TOUTES les notes (réinit à l'installation uniquement).
    Retourne le nombre de notes supprimées."""
    conn = get_connection()
    cur = conn.execute("DELETE FROM anecdote_notes")
    conn.commit()
    conn.close()
    return cur.rowcount
