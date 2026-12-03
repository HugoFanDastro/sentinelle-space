"""P10-A — fiabilité des mécanismes communautaires (03/12/2026).

Quatre familles de garanties, chacune adossée à un incident ou à un risque
démontré :

1. **Annonce de palier** : une attribution de rôle idempotente ne doit pas
   produire une seconde annonce. Le 30/11/2026, trois attributions du même
   rôle « ☄️ COMÈTES » ont été journalisées en trois secondes (P09-C1 §2.1).
2. **Récompense de quête** : le crédit (XP + Éclats) et la réclamation sont
   deux écritures ; une reprise ne doit ni re-verser ni re-annoncer.
3. **Messages de quêtes** : le nettoyage des anciens messages de sélection
   ne doit jamais supprimer le message courant.
4. **Cycles** : les bascules de semaine, de mois, d'année et de changement
   d'heure restent en heure de Paris et ne se chevauchent pas.

Aucun réseau, aucune publication Discord, aucune base réelle : la fixture
autouse de `conftest.py` fournit une SQLite jetable par test.
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sentinelle.core import database as db
from sentinelle.core import niveaux
from sentinelle.core import niveaux_activite as activite
from sentinelle.core import niveaux_public
from sentinelle.core import quetes
from sentinelle.core import quetes_public
from sentinelle.core import roles_publics
from sentinelle.core.config import config

TZ_PARIS = quetes.TZ_PARIS


@pytest.fixture(autouse=True)
def _monde_public(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(config, "SALON_NIVEAUX", 555)
    activite.reinitialiser_cooldowns()
    yield
    activite.reinitialiser_cooldowns()


def _membre(user_id=7, roles=None):
    return SimpleNamespace(
        id=user_id,
        display_name="Ada",
        name="Ada",
        bot=False,
        roles=list(roles or []),
        edit=AsyncMock(),
    )


# ── 1. Annonce de palier ─────────────────────────────────────────

def test_palier_deja_atteint_ne_reannonce_pas_malgre_un_cache_perime(monkeypatch):
    """30/11/2026 : trois attributions et deux annonces pour un seul palier.

    Le membre passé par le chemin quête/événement portait encore la liste de
    rôles d'avant le PATCH. L'annonce doit se fier à l'état réel du serveur,
    pas à cette copie périmée.
    """
    perime = _membre(81)
    frais = _membre(81, roles=[SimpleNamespace(name="☄️ COMÈTES")])

    async def _fetch(_identifiant):
        return frais

    guilde = SimpleNamespace(id=999, fetch_member=_fetch)
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: annonces.append(args)
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )
    monkeypatch.setattr(
        roles_publics,
        "attribuer_role_niveau",
        AsyncMock(return_value=("☄️ COMÈTES", True)),
    )

    etat = {"niveau": 5, "niveau_avant": 5, "titre": "Tchouri"}
    asyncio.run(activite._annoncer_palier(perime, guilde, etat))

    assert annonces == []
    roles_publics.attribuer_role_niveau.assert_not_awaited()


def test_premiere_attribution_reelle_annonce_une_seule_fois(monkeypatch):
    """Le niveau 1 reste annoncé à sa PREMIÈRE attribution (retour 15/11)."""
    membre = _membre(82)

    async def _fetch(_identifiant):
        return _membre(82)

    guilde = SimpleNamespace(id=999, fetch_member=_fetch)
    annonces = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: annonces.append((args, kwargs))
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )
    monkeypatch.setattr(
        roles_publics,
        "attribuer_role_niveau",
        AsyncMock(return_value=("🌙 LUNES", True)),
    )

    etat = {"niveau": 1, "niveau_avant": 1, "titre": "Lune"}
    asyncio.run(activite._annoncer_palier(membre, guilde, etat))

    assert annonces == [
        ((82, "Ada", 1, "Lune"), {"role": "🌙 LUNES", "role_change": True})
    ]
    roles_publics.attribuer_role_niveau.assert_awaited_once()


# ── 2. Récompense de quête ───────────────────────────────────────

def _etat_quete(quete: dict, periode: str = "2026-W49") -> dict:
    return {
        "jour": "2026-12-03",
        "semaine": periode,
        "mois": "2026-12",
        "quetes": [{
            "portee": "hebdo",
            "periode": periode,
            "quete": quete,
            "progression": quete["objectif"],
            "objectif": quete["objectif"],
            "complete": True,
            "recompensee": False,
            "selection_source": quetes.SOURCE_ROTATION,
            "choisie_par": None,
        }],
    }


QUETE_TEST = {
    "id": "hebdo_xp_120",
    "titre": "Cartographe du ciel",
    "metric": "xp",
    "objectif": 10,
    "xp": 50,
    "eclats": 7,
}


def test_recompense_de_quete_credite_une_seule_fois(monkeypatch):
    monkeypatch.setattr(
        quetes, "etat_quetes", lambda *a, **k: _etat_quete(QUETE_TEST)
    )

    premier = quetes.verifier_et_recompenser("u1", "Ada")
    second = quetes.verifier_et_recompenser("u1", "Ada")

    assert len(premier) == 1
    assert premier[0]["gagne"] == 50
    assert second == []
    etat = niveaux.stats_membre("u1")
    assert etat["xp"] == 50
    assert etat["eclats"] == 7


def test_recompense_deja_creditee_ne_reannonce_pas_et_repare_la_ligne(monkeypatch):
    """Coupure entre le crédit et la réclamation : ni doublon ni annonce.

    Le crédit (XP + Éclats, même transaction) avait bien eu lieu, mais la
    ligne de réclamation manquait. Ancien comportement : une récompense était
    retournée (donc annoncée) avec `gagne=0`, comme si elle venait d'être
    versée. La réclamation atomique répare la ligne sans rien re-verser ni
    re-annoncer.
    """
    reference = "quete:prod:u2:hebdo_xp_120:2026-W49"
    niveaux.ajouter_xp(
        "u2", "Ada", 50, source="quete", reference=reference,
        eclats=7, appliquer_plafond=False,
    )
    monkeypatch.setattr(
        quetes, "etat_quetes", lambda *a, **k: _etat_quete(QUETE_TEST)
    )

    recompenses = quetes.verifier_et_recompenser("u2", "Ada")

    assert recompenses == []
    etat = niveaux.stats_membre("u2")
    assert etat["xp"] == 50
    assert etat["eclats"] == 7
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            "SELECT 1 FROM quetes_recompensees WHERE user_id = 'u2'"
        ).fetchone()
    finally:
        conn.close()
    assert ligne is not None, "la réclamation manquante doit être réparée"


# ── 3. Nettoyage des messages de quêtes ──────────────────────────

class _Historique:
    def __init__(self, messages):
        self._messages = list(messages)

    def __aiter__(self):
        self._iter = iter(self._messages)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


def _message_salon(identifiant, contenu="", titre=None):
    embeds = [SimpleNamespace(title=titre)] if titre else []
    return SimpleNamespace(
        id=int(identifiant),
        author=SimpleNamespace(id=1),
        embeds=embeds,
        content=contenu,
        delete=AsyncMock(),
    )


def test_nettoyage_des_quetes_ne_supprime_jamais_le_message_courant():
    """Le message publié à l'instant est conservé, l'ancien est nettoyé."""
    courant = _message_salon(20, contenu="**Quête hebdomadaire · du 7 au 13**")
    ancien = _message_salon(10, contenu="**Quête hebdomadaire · du 30 au 6**")
    autre = _message_salon(30, contenu="Annonce sans rapport")
    salon = SimpleNamespace(history=lambda limit=50: _Historique([courant, ancien, autre]))
    client = SimpleNamespace(user=SimpleNamespace(id=1))

    supprimes = asyncio.run(
        quetes_public._supprimer_anciens_messages(
            client, salon, "hebdo", garder_id=courant.id
        )
    )

    assert supprimes == 1
    courant.delete.assert_not_awaited()
    autre.delete.assert_not_awaited()
    ancien.delete.assert_awaited_once()


def test_nettoyage_des_quetes_ne_touche_pas_au_panneau_public():
    """Un message titré « 🎯 Quêtes du moment » n'est jamais un ancien message."""
    panneau = _message_salon(40, titre=quetes_public.TITRE_PANNEAU)
    salon = SimpleNamespace(history=lambda limit=50: _Historique([panneau]))
    client = SimpleNamespace(user=SimpleNamespace(id=1))

    supprimes = asyncio.run(
        quetes_public._supprimer_anciens_messages(client, salon, "hebdo")
    )

    assert supprimes == 0
    panneau.delete.assert_not_awaited()


# ── 4. Cycles et conventions temporelles ─────────────────────────

def test_bascule_d_annee_iso_reste_sur_la_semaine_precedente():
    """Le 1er janvier 2027 appartient à la semaine ISO 2026-W53."""
    debut = quetes._debut_periode("hebdo", datetime(2027, 1, 1, 12, tzinfo=TZ_PARIS))
    assert debut == datetime(2026, 12, 28, 0, 0, tzinfo=TZ_PARIS)
    assert quetes._cle_periode("hebdo", debut) == "2026-W53"
    assert quetes._debut_suivante("hebdo", datetime(2027, 1, 1, 12, tzinfo=TZ_PARIS)) \
        == datetime(2027, 1, 4, 0, 0, tzinfo=TZ_PARIS)


def test_bascule_de_mois_et_de_fuseau_d_hiver_a_ete():
    janvier = quetes._debut_suivante(
        "mensuel", datetime(2026, 12, 31, 23, 30, tzinfo=TZ_PARIS)
    )
    assert janvier == datetime(2027, 1, 1, 0, 0, tzinfo=TZ_PARIS)

    # Passage à l'heure d'été (29/03/2027) : la semaine suivante reste à
    # minuit heure de Paris, avec le nouvel offset.
    lundi = quetes._debut_periode("hebdo", datetime(2027, 3, 28, 12, tzinfo=TZ_PARIS))
    suivante = quetes._debut_suivante(
        "hebdo", datetime(2027, 3, 28, 12, tzinfo=TZ_PARIS)
    )
    assert lundi == datetime(2027, 3, 22, 0, 0, tzinfo=TZ_PARIS)
    assert suivante == datetime(2027, 3, 29, 0, 0, tzinfo=TZ_PARIS)
    assert lundi.utcoffset().total_seconds() == 3600
    assert suivante.utcoffset().total_seconds() == 7200


def test_periodes_d_une_meme_journee_ne_se_chevauchent_pas():
    moment = datetime(2026, 12, 31, 23, 59, tzinfo=TZ_PARIS)
    courante = quetes.periode_courante("hebdo", moment)
    suivante = quetes.periode_suivante("hebdo", moment)
    assert courante["debut"] <= moment < suivante["debut"]
    assert suivante["debut"] - courante["debut"] == quetes.timedelta(days=7)
    assert suivante["ouverture"] == suivante["debut"] - quetes.timedelta(hours=24)
    assert courante["periode"] != suivante["periode"]
