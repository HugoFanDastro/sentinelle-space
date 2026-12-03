"""P10-B — clôture de la fiabilité communautaire (03/12/2026).

Cinq familles de garanties, toutes adossées à un défaut démontré ou à une
limite explicitement testée :

1. **Annonces de niveau** : un marqueur persistant `(environnement, membre,
   niveau)` tranche avant l'envoi ; deux événements simultanés ne produisent
   qu'une annonce, une livraison incertaine n'est jamais republiée tout de
   suite, et une réparation de rôle au-delà du niveau 1 reste silencieuse.
2. **Économie** : un crédit sans réclamation (événement) est réparé sans
   re-versement ; une reprise de clôture de saison ne recompte rien et ne
   rééquipe pas un badge choisi depuis.
3. **Traçabilité** : les suppressions initiées par Sentinelle et celles
   reçues de Discord sont enregistrées avec leurs identifiants, sans contenu
   ni auteur inventé ; une confirmation gateway ne crée pas de doublon.
4. **Rétention** : les traces anciennes sont purgées.
5. **Interruptions longues** : après 48 h d'arrêt, la période courante garde
   une quête utilisable sans republier d'annonce historique.

Aucun réseau, aucun message réel, aucune base de production : la fixture
autouse de `conftest.py` fournit une SQLite jetable par test.
"""

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from sentinelle.core import annonces_niveaux
from sentinelle.core import database as db
from sentinelle.core import evenements
from sentinelle.core import journal_suppressions as journal
from sentinelle.core import niveaux
from sentinelle.core import niveaux_activite as activite
from sentinelle.core import niveaux_public
from sentinelle.core import quetes
from sentinelle.core import quetes_public
from sentinelle.core import roles_publics
from sentinelle.core import saisons
from sentinelle.core.config import config

TZ_PARIS = quetes.TZ_PARIS


@pytest.fixture(autouse=True)
def _monde_public(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_GUILD_ID", 999)
    monkeypatch.setattr(config, "SALON_NIVEAUX", 555)
    monkeypatch.setattr(config, "SALON_ADMIN", 556)
    monkeypatch.setattr(config, "SALON_REGLES", 557)
    monkeypatch.setattr(config, "SALON_ABONNEMENTS", 558)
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


def _guilde(membre=None):
    async def _fetch(_identifiant):
        return membre

    return SimpleNamespace(id=999, fetch_member=_fetch)


class _Historique:
    def __init__(self, messages=()):
        self._messages = list(messages)

    def __aiter__(self):
        self._iter = iter(self._messages)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration:
            raise StopAsyncIteration


class _HistoriqueVide:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


# ── 1. Marqueur d'annonce de niveau ──────────────────────────────

T0 = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def test_marqueur_distingue_les_etats_et_ne_republie_pas_une_annonce_envoyee():
    assert (
        annonces_niveaux.reserver("prod", "u1", 5, maintenant=T0)
        == annonces_niveaux.ANNONCER
    )
    assert (
        annonces_niveaux.reserver(
            "prod", "u1", 5, maintenant=T0 + timedelta(seconds=10)
        )
        == annonces_niveaux.EN_COURS
    )
    annonces_niveaux.finaliser(
        "prod", "u1", 5, "envoyee", message_id="m1",
        maintenant=T0 + timedelta(seconds=20),
    )
    assert (
        annonces_niveaux.reserver(
            "prod", "u1", 5, maintenant=T0 + timedelta(days=3)
        )
        == annonces_niveaux.DEJA
    )
    etat = annonces_niveaux.etat("prod", "u1", 5)
    assert etat["statut"] == annonces_niveaux.STATUT_ENVOYEE
    assert etat["message_id"] == "m1"


def test_livraison_incertaine_n_est_pas_republiee_immediatement_et_reste_bornee():
    annonces_niveaux.reserver("prod", "u2", 5, maintenant=T0)
    annonces_niveaux.finaliser(
        "prod", "u2", 5, "incertaine", maintenant=T0 + timedelta(seconds=1)
    )

    assert (
        annonces_niveaux.reserver(
            "prod", "u2", 5,
            maintenant=T0 + timedelta(seconds=annonces_niveaux.DELAI_INCERTAIN_S - 1),
        )
        == annonces_niveaux.INCERTAINE
    )
    assert (
        annonces_niveaux.reserver(
            "prod", "u2", 5,
            maintenant=T0 + timedelta(seconds=annonces_niveaux.DELAI_INCERTAIN_S + 1),
        )
        == annonces_niveaux.ANNONCER
    )
    assert annonces_niveaux.etat("prod", "u2", 5)["tentatives"] == 2

    annonces_niveaux.finaliser(
        "prod", "u2", 5, "incertaine",
        maintenant=T0 + timedelta(seconds=annonces_niveaux.DELAI_INCERTAIN_S + 2),
    )
    assert (
        annonces_niveaux.reserver(
            "prod", "u2", 5,
            maintenant=T0 + timedelta(seconds=2 * annonces_niveaux.DELAI_INCERTAIN_S + 3),
        )
        == annonces_niveaux.ANNONCER
    )
    annonces_niveaux.finaliser(
        "prod", "u2", 5, "incertaine",
        maintenant=T0 + timedelta(seconds=2 * annonces_niveaux.DELAI_INCERTAIN_S + 4),
    )
    assert (
        annonces_niveaux.reserver(
            "prod", "u2", 5,
            maintenant=T0 + timedelta(seconds=3 * annonces_niveaux.DELAI_INCERTAIN_S + 5),
        )
        == annonces_niveaux.ABANDON
    )
    assert annonces_niveaux.etat("prod", "u2", 5)["statut"] == "echec"


def test_bail_expire_passe_en_incertain_sans_republication():
    annonces_niveaux.reserver("prod", "u3", 4, maintenant=T0)
    decision = annonces_niveaux.reserver(
        "prod", "u3", 4,
        maintenant=T0 + timedelta(seconds=annonces_niveaux.LEASE_EN_COURS_S + 1),
    )
    assert decision == annonces_niveaux.INCERTAINE
    assert annonces_niveaux.etat("prod", "u3", 4)["statut"] == "incertaine"


def test_finalisation_tardive_ne_touche_pas_une_reservation_plus_recente():
    """Le résultat d'une tentative expirée ne clôt pas la tentative suivante."""
    decision, bail_a = annonces_niveaux.reserver_avec_bail(
        "prod", "u4", 6, maintenant=T0
    )
    assert decision == annonces_niveaux.ANNONCER

    # Bail expiré : la ligne passe en incertaine, sans nouvelle annonce.
    assert (
        annonces_niveaux.reserver(
            "prod", "u4", 6,
            maintenant=T0 + timedelta(seconds=annonces_niveaux.LEASE_EN_COURS_S + 1),
        )
        == annonces_niveaux.INCERTAINE
    )
    # Après le délai, une nouvelle réservation est ouverte.
    decision, bail_b = annonces_niveaux.reserver_avec_bail(
        "prod", "u4", 6,
        maintenant=T0 + timedelta(
            seconds=annonces_niveaux.LEASE_EN_COURS_S
            + annonces_niveaux.DELAI_INCERTAIN_S + 2
        ),
    )
    assert decision == annonces_niveaux.ANNONCER
    assert bail_b != bail_a

    # Le résultat tardif de la première tentative est ignoré.
    annonces_niveaux.finaliser(
        "prod", "u4", 6, "echec", bail=bail_a,
        maintenant=T0 + timedelta(
            seconds=annonces_niveaux.LEASE_EN_COURS_S
            + annonces_niveaux.DELAI_INCERTAIN_S + 3
        ),
    )
    etat = annonces_niveaux.etat("prod", "u4", 6)
    assert etat["statut"] == annonces_niveaux.STATUT_EN_COURS
    assert etat["tentatives"] == 2

    annonces_niveaux.finaliser(
        "prod", "u4", 6, "envoyee", message_id="m4", bail=bail_b,
        maintenant=T0 + timedelta(
            seconds=annonces_niveaux.LEASE_EN_COURS_S
            + annonces_niveaux.DELAI_INCERTAIN_S + 4
        ),
    )
    assert (
        annonces_niveaux.etat("prod", "u4", 6)["statut"]
        == annonces_niveaux.STATUT_ENVOYEE
    )


def test_retry_after_de_discord_prime_sur_le_delai_de_securite():
    annonces_niveaux.reserver("prod", "u6", 8, maintenant=T0)
    annonces_niveaux.finaliser(
        "prod", "u6", 8, "incertaine", retry_apres=3600,
        maintenant=T0 + timedelta(seconds=1),
    )

    assert (
        annonces_niveaux.reserver(
            "prod", "u6", 8,
            maintenant=T0 + timedelta(
                seconds=annonces_niveaux.DELAI_INCERTAIN_S + 2
            ),
        )
        == annonces_niveaux.INCERTAINE
    )
    assert annonces_niveaux.etat("prod", "u6", 8)["retry_apres"] == 3600.0
    assert (
        annonces_niveaux.reserver(
            "prod", "u6", 8, maintenant=T0 + timedelta(seconds=3602)
        )
        == annonces_niveaux.ANNONCER
    )


def test_un_429_transmet_le_retry_after_au_marqueur(monkeypatch):
    class _Reponse:
        status_code = 429
        headers = {"Retry-After": "42"}

        def json(self):
            return {"retry_after": 3600, "global": False}

    monkeypatch.setattr(
        niveaux_public, "webhook",
        lambda: "https://discord.com/api/webhooks/1/jeton",
    )
    monkeypatch.setattr(
        niveaux_public.requests, "post", lambda *args, **kwargs: _Reponse()
    )

    statut, message_id, attente = niveaux_public.annoncer_niveau_statut(1, "Ada", 5)

    assert statut == niveaux_public.ENVOI_INCERTAINE
    assert message_id is None
    assert attente == 3600.0


def test_deux_evenements_simultanes_n_annoncent_qu_une_fois(monkeypatch):
    """Le marqueur tranche la course que la relecture du membre ne couvrait pas."""
    membre = _membre(90, roles=[SimpleNamespace(name="☄️ COMÈTES")])
    guilde = _guilde(membre)
    envois = []

    def _envoi(*args, **kwargs):
        envois.append(args)
        time.sleep(0.05)
        return niveaux_public.ENVOI_ENVOYEE, f"m{len(envois)}"

    monkeypatch.setattr(niveaux_public, "annoncer_niveau_statut", _envoi)
    monkeypatch.setattr(
        roles_publics,
        "attribuer_role_niveau",
        AsyncMock(return_value=("☄️ COMÈTES", True)),
    )
    etat = {"niveau": 5, "niveau_avant": 4, "titre": "Tchouri"}

    async def _deux():
        await asyncio.gather(
            activite._annoncer_palier(membre, guilde, etat),
            activite._annoncer_palier(membre, guilde, etat),
        )

    asyncio.run(_deux())

    assert len(envois) == 1
    assert annonces_niveaux.etat("prod", "90", 5)["statut"] == "envoyee"


def test_reparation_de_role_au_dela_du_niveau_1_est_silencieuse(monkeypatch):
    membre = _membre(91)
    guilde = _guilde(membre)
    envois = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *args, **kwargs: envois.append(args)
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )
    monkeypatch.setattr(
        roles_publics,
        "attribuer_role_niveau",
        AsyncMock(return_value=("☄️ COMÈTES", True)),
    )
    etat = {"niveau": 5, "niveau_avant": 5, "titre": "Tchouri"}

    asyncio.run(activite._annoncer_palier(membre, guilde, etat))

    assert envois == []
    roles_publics.attribuer_role_niveau.assert_awaited_once()
    assert annonces_niveaux.etat("prod", "91", 5) is None


# ── 2. Économie : reprise sans double crédit ni double annonce ────

def test_evenement_credite_sans_reclamation_est_repare_sans_recredit():
    aujourdhui = datetime.now(TZ_PARIS).date().isoformat()
    fin = (datetime.now(TZ_PARIS).date() + timedelta(days=5)).isoformat()
    creation = evenements.creer(
        "Test réparation", "messages", 1, aujourdhui, fin,
        recompense_xp=30, recompense_eclats=9,
    )
    assert creation["ok"] is True
    evenement = creation["evenement"]
    assert evenements.demarrer(evenement["id"])["ok"] is True

    niveaux.ajouter_xp("ep", "Ada", 2, source="message")
    reference = f"evenement:prod:{evenement['id']}:ep"
    niveaux.ajouter_xp(
        "ep", "Ada", 30, source="evenement", reference=reference,
        eclats=9, appliquer_plafond=False, appliquer_multiplicateur=False,
    )

    recompenses = evenements.verifier_et_recompenser("ep", "Ada")

    assert len(recompenses) == 1
    assert recompenses[0]["reparation"] is True
    assert recompenses[0]["gagne"] == 0
    assert recompenses[0]["eclats"] == 0
    assert recompenses[0]["role_id"] is None
    assert niveaux.stats_membre("ep")["xp"] == 32
    assert niveaux.stats_membre("ep")["eclats"] == 9
    conn = db.get_connection()
    try:
        ligne = conn.execute(
            "SELECT xp, eclats FROM evenements_recompenses "
            "WHERE evenement_id = ? AND user_id = 'ep'",
            (evenement["id"],),
        ).fetchone()
    finally:
        conn.close()
    assert ligne is not None, "la réclamation manquante doit être réparée"
    assert int(ligne[0]) == 30 and int(ligne[1]) == 9


def test_reparation_evenement_reessaye_le_role_sans_annonce(monkeypatch):
    """Une réparation réattribue le rôle, sans faux message de récompense."""
    marqueur = {
        "evenement": {"id": 9, "role_id": "77", "role_nom": "Rôle"},
        "gagne": 0, "eclats": 0, "role_id": "77", "role_nom": "Rôle",
        "reparation": True,
    }
    monkeypatch.setattr(
        evenements, "verifier_et_recompenser", lambda *a, **k: [marqueur]
    )
    role = AsyncMock(return_value=True)
    monkeypatch.setattr(evenements, "attribuer_role", role)
    envois = []
    monkeypatch.setattr(
        niveaux_public,
        "annoncer_niveau_statut",
        lambda *a, **k: envois.append(a)
        or (niveaux_public.ENVOI_ENVOYEE, None),
    )

    asyncio.run(
        activite._verifier_evenements(_membre(93), _guilde(), "prod")
    )

    role.assert_awaited_once()
    assert envois == []


def test_reprise_de_cloture_de_saison_ne_recompte_rien_et_ne_requipe_pas():
    debut = (datetime.now(TZ_PARIS).date() - timedelta(days=5)).isoformat()
    fin = (datetime.now(TZ_PARIS).date() + timedelta(days=5)).isoformat()
    saison = saisons.creer(
        "Saison reprise", debut, fin,
        theme="Les confins", badge_nom="Badge des confins",
        badge_emoji="🌌",
    )["saison"]
    niveaux.ajouter_xp(
        "reprise", "Ada", 600, source="message", appliquer_plafond=False
    )
    premiere = saisons.cloturer(saison["id"])
    assert premiere["ok"] is True
    assert premiere["recompenses"] == 3
    assert premiere["badges"] == 1

    # Simule une coupure entre le versement des paliers et le passage en
    # `close`, puis un membre qui choisit un autre badge entre-temps.
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE saisons SET statut = 'active' WHERE id = ?", (saison["id"],)
        )
        conn.execute(
            "UPDATE membres_niveaux SET badge = 'autre' WHERE user_id = 'reprise'"
        )
        conn.commit()
    finally:
        conn.close()

    seconde = saisons.cloturer(saison["id"])

    assert seconde["ok"] is True
    assert seconde["recompenses"] == 0
    assert seconde["badges"] == 0
    assert niveaux.stats_membre("reprise")["badge"] == "autre"
    assert niveaux.stats_membre("reprise")["eclats"] == 85


# ── 3. Traçabilité des suppressions ──────────────────────────────

def _lignes():
    conn = db.get_connection()
    try:
        return [
            dict(ligne)
            for ligne in conn.execute(
                "SELECT * FROM journal_suppressions ORDER BY id"
            ).fetchall()
        ]
    finally:
        conn.close()


def test_suppression_sentinelle_est_tracee_avec_son_motif():
    courant = SimpleNamespace(
        id=20, author=SimpleNamespace(id=1), embeds=[],
        content="**Quête hebdomadaire · du 7 au 13**", delete=AsyncMock(),
    )
    ancien = SimpleNamespace(
        id=10, author=SimpleNamespace(id=1), embeds=[],
        content="**Quête hebdomadaire · du 30 au 6**", delete=AsyncMock(),
    )
    salon = SimpleNamespace(
        id=556, history=lambda limit=50: _Historique([courant, ancien])
    )
    client = SimpleNamespace(user=SimpleNamespace(id=1))

    asyncio.run(
        quetes_public._supprimer_anciens_messages(
            client, salon, "hebdo", garder_id=20, periode="2026-W49"
        )
    )

    lignes = _lignes()
    assert len(lignes) == 1
    ligne = lignes[0]
    assert ligne["message_id"] == "10"
    assert ligne["salon_id"] == "556"
    assert ligne["type_message"] == "selection_quetes_admin"
    assert ligne["periode"] == "2026-W49"
    assert ligne["origine"] == "sentinelle"
    assert ligne["motif"] == "nettoyage_ancienne_selection"
    assert ligne["resultat"] == "supprime"
    assert ligne["acteur_id"] is None


def test_suppression_externe_est_tracee_sans_auteur_invente():
    db.sauvegarder_state(
        module="panneau_quetes",
        donnees_etat={
            "message_id": "4242", "salon_id": "555",
            "semaine": "2026-W49", "mois": "2026-12",
        },
    )
    payload = SimpleNamespace(message_id=4242, channel_id=555, guild_id=999)

    resultat = journal.enregistrer_suppression_gateway(payload)

    assert resultat == journal.RESULTAT_RECU
    lignes = _lignes()
    assert len(lignes) == 1
    assert lignes[0]["origine"] == "discord"
    assert lignes[0]["type_message"] == "panneau_quetes_public"
    assert lignes[0]["periode"] == "2026-W49/2026-12"
    assert lignes[0]["acteur_id"] is None
    assert lignes[0]["resultat"] == "recu"


def test_confirmation_gateway_ne_double_pas_une_suppression_sentinelle():
    journal.enregistrer(
        message_id=77, salon_id=555, type_message="message_communautaire",
        origine=journal.ORIGINE_SENTINELLE, motif="test",
        resultat=journal.RESULTAT_SUPPRIME,
    )
    resultat = journal.enregistrer_suppression_gateway(
        SimpleNamespace(message_id=77, channel_id=555, guild_id=999)
    )

    assert resultat == journal.RESULTAT_CONFIRMEE
    lignes = _lignes()
    assert len(lignes) == 1
    assert lignes[0]["origine"] == "sentinelle"
    assert lignes[0]["resultat"] == "confirmee"


def test_suppressions_groupees_tracees_et_hors_perimetre_ignorees():
    payload = SimpleNamespace(message_ids=[11, 12, 13], channel_id=555, guild_id=999)
    assert journal.enregistrer_suppressions_groupees(payload) == 3
    assert len(_lignes()) == 3
    assert {ligne["resultat"] for ligne in _lignes()} == {"recu_groupe"}

    hors = SimpleNamespace(message_ids=[14], channel_id=123456, guild_id=999)
    assert journal.enregistrer_suppressions_groupees(hors) == 0
    assert len(_lignes()) == 3


def test_purge_supprime_les_traces_anciennes_et_borne_le_volume():
    vieux = datetime.now(timezone.utc) - timedelta(
        days=journal.RETENTION_JOURS + 1
    )
    # Insertion directe : `enregistrer` purge déjà autour de sa propre date,
    # donc une trace ancienne ne peut être créée que hors de ce chemin.
    conn = db.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO journal_suppressions
                (message_id, salon_id, type_message, origine, motif,
                 resultat, date_evenement, date_creation)
            VALUES ('1', '555', 'message_communautaire', 'discord', 'test',
                    'recu', ?, ?)
            """,
            (journal._iso(vieux), journal._iso(vieux)),
        )
        conn.commit()
    finally:
        conn.close()
    supprimees = journal.purger()
    assert supprimees == 1
    assert _lignes() == []

    journal.enregistrer(
        message_id=2, salon_id=555, type_message="message_communautaire",
        origine="discord", motif="test", resultat="recu",
    )
    assert [ligne["message_id"] for ligne in _lignes()] == ["2"]
    assert journal.purger() == 0


def test_migration_018_est_idempotente_et_conserve_les_donnees(tmp_path, monkeypatch):
    """Une base existante reçoit deux tables, sans perte ni seconde annonce."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "migration.db")
    db.appliquer_migrations()
    niveaux.ajouter_xp("m", "Ada", 42, source="message")

    db.appliquer_migrations()

    assert niveaux.stats_membre("m")["xp"] == 42
    conn = db.get_connection()
    try:
        tables = {
            ligne[0]
            for ligne in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        appliquees = conn.execute(
            "SELECT COUNT(*) FROM schema_migrations"
        ).fetchone()[0]
    finally:
        conn.close()
    assert {"annonces_niveaux", "journal_suppressions"} <= tables
    assert int(appliquees) == 18


def test_recreation_du_panneau_public_est_tracee():
    salon = SimpleNamespace(
        id=555,
        send=AsyncMock(return_value=SimpleNamespace(id=9001)),
        history=lambda limit=50: _HistoriqueVide(),
    )
    guilde = SimpleNamespace(id=999, get_channel=lambda _id: salon)
    client = SimpleNamespace(get_guild=lambda _id: guilde)

    resultat = asyncio.run(quetes_public.rafraichir(client, jour="2026-12-03"))

    assert resultat["ok"] is True
    assert resultat["cree"] is True
    lignes = [l for l in _lignes() if l["type_message"] == "panneau_quetes_public"]
    assert len(lignes) == 1
    assert lignes[0]["message_id"] == "9001"
    assert lignes[0]["motif"] == "creation_panneau_absent"
    assert lignes[0]["resultat"] == "cree"


# ── 4. Interruptions longues et cycles ───────────────────────────

def test_arret_de_48h_au_changement_de_semaine_garde_une_quete_utilisable():
    # Semaine 2026-W50 commencée le 07/12 à 00:00 Paris ; reprise le 10/12
    # à 12:00, soit plus de 48 h après le début et plus de 24 h après la
    # fenêtre de repli.
    apres = datetime(2026, 12, 10, 12, 0, tzinfo=TZ_PARIS)

    etat = quetes.etat_quetes("u", jour="2026-12-10")

    hebdo = etat["quetes"][0]
    assert hebdo["periode"] == "2026-W50"
    assert hebdo["quete"]["id"]
    assert hebdo["selection_source"] == quetes.SOURCE_ROTATION
    assert quetes_public.nouvelles_quetes(apres) == []
    assert quetes.verrouiller_echeances(maintenant=apres) == []


def test_arret_de_48h_au_changement_de_mois_garde_une_quete_utilisable():
    apres = datetime(2027, 1, 3, 12, 0, tzinfo=TZ_PARIS)

    etat = quetes.etat_quetes("u", jour="2027-01-03")

    mois = etat["quetes"][1]
    assert mois["periode"] == "2027-01"
    assert mois["quete"]["id"]
    assert mois["selection_source"] == quetes.SOURCE_ROTATION
    assert quetes_public.nouvelles_quetes(apres) == []


def test_absence_de_discord_n_empeche_pas_le_cycle_de_rendre_la_main():
    salon = SimpleNamespace(
        id=555,
        send=AsyncMock(side_effect=discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "interdit"
        )),
        history=lambda limit=50: _HistoriqueVide(),
    )
    guilde = SimpleNamespace(id=999, get_channel=lambda _id: salon)
    client = SimpleNamespace(get_guild=lambda _id: guilde)

    resultat = asyncio.run(quetes_public.rafraichir(client, jour="2026-12-03"))

    assert resultat["ok"] is False
    assert "permission" in resultat["erreur"].lower()
