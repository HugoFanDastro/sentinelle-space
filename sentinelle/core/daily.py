"""Rituel quotidien : une récompense par jour, avec série.

Le jour est calculé à Paris (comme le reste de la progression). La
référence du journal XP rend le clic idempotent : un redémarrage ou un
rejeu ne peut pas créditer deux fois le même jour.

Le mode #tests utilise `serie_test` et `derniere_quotidien_test` ; il ne
touche jamais la série de production.
"""

from datetime import date, timedelta

from sentinelle.core import database as db
from sentinelle.core import niveaux

XP_BASE = 10
ECLATS = 5
BONUS_PAR_JOUR = 2
XP_MAX = 30


def _env(environnement: str | None) -> str:
    return "test" if environnement == "test" else "prod"


def _colonnes(env: str) -> tuple[str, str]:
    if env == "test":
        return "serie_test", "derniere_quotidien_test"
    return "serie", "derniere_quotidien"


def xp_pour_serie(serie: int) -> int:
    """XP du jour pour une série de 1, 2, 3... (plafonnée à 30)."""
    return min(XP_MAX, XP_BASE + BONUS_PAR_JOUR * (max(1, int(serie)) - 1))


def xp_prochain_jour(serie: int) -> int:
    """XP annoncé pour le lendemain, si la série continue."""
    return min(XP_MAX, XP_BASE + BONUS_PAR_JOUR * max(0, int(serie)))


def _etat_deja(
    user_id: str, nom: str | None, env: str, serie: int, deja: bool = True
) -> dict:
    etat = niveaux.stats_membre(user_id, nom, environnement=env)
    return {
        "deja": deja,
        "serie": max(0, int(serie)),
        "xp_prevu": 0,
        "xp_gagne": 0,
        "eclats": 0,
        "plafonne": False,
        "prochain_xp": xp_prochain_jour(serie),
        "etat": etat,
        "etat_gain": None,
    }


def reclamer(
    user_id: str | int,
    nom: str | None = None,
    *,
    environnement: str = "prod",
    jour: str | None = None,
) -> dict:
    """Réclame le daily. `deja=True` si le jour est déjà réclamé."""
    env = _env(environnement)
    identifiant = str(user_id)
    jour = jour or niveaux.jour_paris()
    reference = f"daily:{env}:{identifiant}:{jour}"
    serie_col, date_col = _colonnes(env)

    conn = db.get_connection()
    try:
        deja = conn.execute(
            "SELECT 1 FROM xp_journal WHERE reference = ?", (reference,)
        ).fetchone()
        ligne = conn.execute(
            f"""
            SELECT {serie_col}, {date_col}, total_quotidiens
            FROM membres_niveaux WHERE user_id = ?
            """,
            (identifiant,),
        ).fetchone()
        if deja is not None:
            serie = int(ligne[0] or 0) if ligne else 0
            return _etat_deja(identifiant, nom, env, serie)
        ancienne_serie = int(ligne[0] or 0) if ligne else 0
        derniere = str(ligne[1]) if ligne and ligne[1] else None
        total = int(ligne[2] or 0) if ligne else 0
        if derniere == jour:
            # Ancienne donnée ou double clic avant l'écriture du journal.
            return _etat_deja(identifiant, nom, env, ancienne_serie)
        hier = (date.fromisoformat(jour) - timedelta(days=1)).isoformat()
        serie = ancienne_serie + 1 if derniere == hier else 1
        xp_prevu = xp_pour_serie(serie)
    finally:
        conn.close()

    etat = niveaux.ajouter_xp(
        identifiant,
        nom,
        xp_prevu,
        source="daily" if env == "prod" else "test_daily",
        reference=reference,
        eclats=ECLATS,
        appliquer_plafond=True,
        environnement=env,
    )
    if etat.get("doublon"):
        return _etat_deja(identifiant, nom, env, serie)
    gain = int(etat.get("gagne") or 0)
    plafonne = bool(etat.get("plafonne"))

    # La série et le compteur ne sont mis à jour qu'après le crédit : si
    # l'écriture XP échoue, aucune série fantôme n'est enregistrée.
    conn = db.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if env == "prod":
            conn.execute(
                f"""
                UPDATE membres_niveaux
                SET {serie_col} = ?, {date_col} = ?,
                    total_quotidiens = ?, date_maj = datetime('now')
                WHERE user_id = ?
                """,
                (serie, jour, total + 1, identifiant),
            )
        else:
            conn.execute(
                f"""
                UPDATE membres_niveaux
                SET {serie_col} = ?, {date_col} = ?,
                    date_maj = datetime('now')
                WHERE user_id = ?
                """,
                (serie, jour, identifiant),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    etat_final = niveaux.stats_membre(identifiant, nom, environnement=env)
    return {
        "deja": False,
        "serie": serie,
        "xp_prevu": xp_prevu,
        "xp_gagne": gain,
        "eclats": ECLATS,
        "plafonne": plafonne,
        "prochain_xp": xp_prochain_jour(serie),
        "etat": etat_final,
        # État rendu par `ajouter_xp`, avec `niveau_avant` : indispensable
        # pour annoncer un palier depuis une commande (retour 22/11).
        "etat_gain": etat,
    }
