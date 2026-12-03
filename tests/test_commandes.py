"""
Tests du module de commandes slash (05/11/2026, lots 1 et 2).

Aucune connexion Discord, aucun appel réseau : les callbacks sont appelés
directement et les réponses sont des AsyncMock. La BDD est la fausse base
posée par `conftest.py` (jamais la vraie `sentinelle.db`).
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sentinelle.core import commandes as cmd
from sentinelle.core import database as db
from sentinelle.core import niveaux
from sentinelle.core import roles_publics as rp


# ── Outils de test ────────────────────────────────────────────────

def _interaction(user_id: int = 1, guild=None):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id, roles=[], edit=AsyncMock()),
        guild=guild,
        response=SimpleNamespace(send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _appeler(callback, interaction, *args):
    """Exécute un callback async de commande sans passer par Discord."""
    asyncio.run(callback(interaction, *args))


def _texte(appel) -> str:
    """`send_message(texte, ephemeral=True)` → texte POSITIONNEL (args[0])."""
    return str(appel.args[0] if appel.args else appel.kwargs.get("content", ""))


@pytest.fixture(autouse=True)
def _throttle_propre():
    cmd.reinitialiser_throttle()
    yield
    cmd.reinitialiser_throttle()


def _creer_event(
    categorie: str,
    titre: str,
    dans_jours: int,
    statut: str = "prevu",
    sous_categorie: str | None = None,
    donnees_brutes: dict | None = None,
) -> int:
    date = (datetime.now(timezone.utc) + timedelta(days=dans_jours)).isoformat()
    return db.creer_event(
        categorie=categorie,
        titre=titre,
        description=f"Description de {titre}",
        date_evenement=date,
        statut=statut,
        sous_categorie=sous_categorie,
        donnees_brutes=donnees_brutes,
        source="test",
        external_id=f"test-{titre}-{dans_jours}",
    )


# ── Lecture BDD (le cœur : aucune API externe) ────────────────────

def test_quand_renvoie_le_prochain_evenement():
    _creer_event("lancements", "Tir lointain", 30)
    _creer_event("lancements", "Tir proche", 2)
    _creer_event("lancements", "Tir passé", -5)

    evenements = cmd.events_futurs("lancements")

    assert [ev["titre"] for _, ev in evenements] == ["Tir proche", "Tir lointain"]


def test_quand_ignore_les_evenements_annules_et_sans_date():
    _creer_event("eclipses", "Éclipse annulée", 10, statut="annule")
    db.creer_event(
        categorie="eclipses",
        titre="Éclipse sans date",
        description="pas de date",
        date_evenement=None,
        statut="prevu",
        source="test",
        external_id="test-sans-date",
    )
    _creer_event("eclipses", "Vraie éclipse", 10)

    titres = [ev["titre"] for _, ev in cmd.events_futurs("eclipses")]

    assert titres == ["Vraie éclipse"]


def test_prochain_limite_et_trie_par_date():
    for i in range(1, 9):
        _creer_event("meteores", f"Météore {i}", i)

    resultat = cmd.prochains_evenements(5)

    assert len(resultat) == 5
    dates = [dt for dt, _ in resultat]
    assert dates == sorted(dates)


def test_aucun_appel_reseau_dans_la_lecture(monkeypatch):
    """Le budget API est la contrainte n°1 du projet : une commande qui
    appellerait LL2 à chaque invocation ferait bannir la VM. On verrouille
    la règle : la lecture ne touche QUE la base."""
    import requests

    def boom(*a, **k):
        raise AssertionError("un appel réseau a été tenté par une commande")

    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(requests, "post", boom)
    _creer_event("lancements", "Tir", 3)

    assert cmd.prochains_evenements(5)


def test_date_naive_est_normalisee_en_utc():
    """Piège du projet (§5) : naïf vs aware = TypeError."""
    dt = cmd._date_aware("2027-01-15T10:30:00")

    assert dt.tzinfo is timezone.utc


def test_recherche_trouve_par_titre_et_par_description():
    _creer_event("cometes", "Comète Halley", 40)
    _creer_event("cometes", "Comète inconnue", 50)

    par_titre = cmd.rechercher("halley")
    par_description = cmd.rechercher("Description de Comète inconnue")

    assert [e["titre"] for e in par_titre] == ["Comète Halley"]
    assert [e["titre"] for e in par_description] == ["Comète inconnue"]


def test_recherche_ignore_les_textes_trop_courts():
    _creer_event("cometes", "Comète Halley", 40)

    assert cmd.rechercher("a") == []


def test_events_passes_trie_du_plus_recent():
    _creer_event("aurores", "Vieille tempête", -10)
    _creer_event("aurores", "Tempête récente", -1)

    passes = cmd.events_passes("aurores", 2)

    assert [ev["titre"] for _, ev in passes] == ["Tempête récente", "Vieille tempête"]


# ── Réponses Discord ──────────────────────────────────────────────

def test_quand_repond_en_ephemere():
    _creer_event("cometes", "Comète test", 4)
    interaction = _interaction()

    _appeler(cmd.cmd_quand, interaction, "cometes")

    appel = interaction.response.send_message.await_args
    assert appel.kwargs["ephemeral"] is True
    assert "Comète test" in appel.kwargs["embed"].title


def test_quand_sans_evenement_repond_un_message_clair():
    interaction = _interaction()

    _appeler(cmd.cmd_quand, interaction, "cosmos_violent")

    appel = interaction.response.send_message.await_args
    assert appel.kwargs["ephemeral"] is True
    assert "Aucun événement" in _texte(appel)


def test_throttle_refuse_le_deuxieme_appel_immediat():
    interaction = _interaction(user_id=42)
    _creer_event("aurores", "Tempête", 2)

    _appeler(cmd.cmd_quand, interaction, "aurores")
    _appeler(cmd.cmd_quand, interaction, "aurores")

    assert interaction.response.send_message.await_count == 2
    refus = [
        appel for appel in interaction.response.send_message.await_args_list
        if "Doucement" in _texte(appel)
    ]
    assert refus, interaction.response.send_message.await_args_list
    assert refus[0].kwargs["ephemeral"] is True


def test_profil_est_prive_et_sans_cooldown_horaire():
    """Demande 15/11 : le profil est privé, donc plus de quota horaire.

    Le throttle commun de 3 s reste actif. Après l'avoir laissé passer,
    une nouvelle consultation doit répondre normalement : c'est la preuve
    qu'aucun quota d'une heure ne subsiste.
    """
    interaction = _interaction(user_id=77)

    _appeler(cmd.cmd_profil, interaction)
    premier = interaction.response.send_message.await_args_list[0]
    assert "👤 Profil de" in premier.kwargs["embed"].title
    assert premier.kwargs["ephemeral"] is True
    assert "Profil privé" in premier.kwargs["embed"].footer.text

    # Deuxième appel immédiat : refusé par le throttle commun de 3 s.
    _appeler(cmd.cmd_profil, interaction)
    refus = interaction.response.send_message.await_args_list[1]
    assert refus.kwargs["ephemeral"] is True
    assert "Doucement" in _texte(refus)

    # Après la fenêtre de 3 s, le profil répond encore : pas de quota horaire.
    cmd.reinitialiser_throttle()
    _appeler(cmd.cmd_profil, interaction)
    troisieme = interaction.response.send_message.await_args_list[2]
    assert troisieme.kwargs["ephemeral"] is True
    assert "Profil privé" in troisieme.kwargs["embed"].footer.text
    assert interaction.response.send_message.await_count == 3


def test_apod_affiche_image_et_lien_nasa():
    _creer_event(
        "apod", "Encelade", 0, sous_categorie="image",
        donnees_brutes={
            "url": "https://exemple.test/image.jpg",
            "hdurl": "https://exemple.test/hd.jpg",
            "permalink": "https://science.nasa.gov/apod-test",
            "media_type": "image",
            "explanation": "Une lune de Saturne.",
        },
    )
    interaction = _interaction()

    _appeler(cmd.cmd_apod, interaction)

    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert embed.title == "Encelade"
    assert embed.image.url == "https://exemple.test/image.jpg"
    champs = {f.name: f.value for f in embed.fields}
    assert "science.nasa.gov" in champs["Page NASA"]


def test_transit_ne_garde_que_les_stations():
    _creer_event("transits", "Passage ISS", 1, sous_categorie="iss",
                 donnees_brutes={"lieu": "site_alpha", "altitude_deg": 62.0, "duree_s": 240})
    _creer_event("transits", "Transit de Mercure", 100, sous_categorie="mercure")
    interaction = _interaction()

    _appeler(cmd.cmd_transit, interaction)

    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert "**ISS**" in embed.description     # la station est NOMMÉE (pas juste une heure)
    assert "Site Alpha" in embed.description  # nom complet, pas la clé site_alpha
    assert "site_alpha" not in embed.description.lower()
    assert "62" in embed.description          # altitude remontée telle quelle
    assert "Mercure" not in embed.description  # les transits planétaires sont exclus


def test_quand_transit_affiche_le_nom_complet_du_lieu():
    """Une fiche de transit ancienne stocke son lieu en clé technique :
    /quand doit afficher Site Beta, jamais site_beta."""
    date = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    db.creer_event(
        categorie="transits",
        titre="Transit ISS",
        description='{"cible": "soleil", "lieu": "site_beta"}',
        date_evenement=date,
        statut="prevu",
        sous_categorie="iss",
        source="test",
        external_id="test-transit-lieu-complet",
    )
    interaction = _interaction()

    _appeler(cmd.cmd_quand, interaction, "transits")

    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert "Site Beta" in embed.description
    assert "site_beta" not in embed.description


def test_dernier_renvoie_l_evenement_passe():
    _creer_event("eclipses", "Éclipse future", 30)
    _creer_event("eclipses", "Éclipse passée", -3)
    interaction = _interaction()

    _appeler(cmd.cmd_dernier, interaction, "eclipses")

    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert embed.title == "Éclipse passée"


def test_recherche_sans_resultat_repond_un_message():
    interaction = _interaction()

    _appeler(cmd.cmd_recherche, interaction, "introuvable")

    assert "Aucun événement" in _texte(interaction.response.send_message.await_args)


def test_stats_agrege_la_base():
    _creer_event("cometes", "Comète A", 5)
    _creer_event("cometes", "Comète B", 6)
    interaction = _interaction()

    _appeler(cmd.cmd_stats, interaction)

    embed = interaction.response.send_message.await_args.kwargs["embed"]
    champs = {f.name: f.value for f in embed.fields}
    assert champs["Événements en base"] == "2"
    assert "cometes" in champs["Répartition"]


def test_sante_affiche_le_pont_swpc_et_le_curseur_public(monkeypatch):
    """Demande 13/11 : /sante doit répondre sans fouiller la BDD."""
    from sentinelle.modules.veille import veille_service

    maintenant = datetime.now(timezone.utc)
    etat = {
        "modules": [],
        "echecs": {},
        "ponts": {
            "swpc": {
                "dernier_fetch": maintenant,
                "alertes_vues": 12,
                "en_retard": False,
                "dernier_message": {
                    "date": maintenant,
                    "titre": "TYPE II — test",
                },
            },
            "public": {
                "configure": True,
                "curseur": 4,
                "dernier_id": 5,
                "a_jour": False,
                "dernier_message": {
                    "date": maintenant,
                    "titre": "Éclipse publique",
                    "salon": "alertes",
                },
                "digest_configure": True,
                "digest_semaine": "2026-S47",
                "digest_semaine_marquee": "2026-S46",
                "digest_traite": False,
            },
        },
    }
    monkeypatch.setattr(
        veille_service, "collecter_etat_sante", lambda now=None: etat
    )

    interaction = _interaction()
    _appeler(cmd.cmd_sante, interaction)

    embed = interaction.response.send_message.await_args.kwargs["embed"]
    champs = {f.name: f.value for f in embed.fields}
    assert "12" in champs["📡 Pont SWPC"]
    assert "TYPE II — test" in champs["📡 Pont SWPC"]
    assert "4 / 5" in champs["🌍 Curseur public"]
    assert "Semaine 2 — en attente" in champs["🌍 Curseur public"]
    assert "dernière traitée : Semaine 1" in champs["🌍 Curseur public"]


def test_aide_liste_les_commandes_sans_quotidien():
    interaction = _interaction()

    _appeler(cmd.cmd_aide, interaction)

    kwargs = interaction.response.send_message.await_args.kwargs
    assert kwargs["ephemeral"] is True
    for nom in (
        "/quand", "/apod", "/profil", "/niveau", "/classement",
    ):
        assert nom in kwargs["embed"].description
    assert "profil privé" in kwargs["embed"].description
    assert "1 fois par heure" not in kwargs["embed"].description
    # Les diagnostics et la maintenance restent hors de la vitrine publique.
    assert "/stats" not in kwargs["embed"].description
    assert "/sante" not in kwargs["embed"].description
    assert "/test_reset" not in kwargs["embed"].description
    assert "/quotidien" not in kwargs["embed"].description
    assert "BDD" not in kwargs["embed"].description
    assert "base locale" not in kwargs["embed"].description
    assert "API externe" not in kwargs["embed"].description


def test_niveau_et_classement_affichent_la_progression():
    niveaux.ajouter_xp(11, "Ada", 120)
    niveaux.ajouter_xp(12, "Bob", 50)

    interaction = _interaction(user_id=11)
    _appeler(cmd.cmd_niveau, interaction)
    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert "Phobos" in embed.title
    assert "120 XP" in embed.description
    assert any("Progression" in f.name for f in embed.fields)
    assert "BDD" not in (embed.footer.text or "")

    cmd.reinitialiser_throttle()
    interaction = _interaction(user_id=11)
    _appeler(cmd.cmd_classement, interaction)
    embed = interaction.response.send_message.await_args.kwargs["embed"]
    assert "Classement" in embed.title
    assert "Ada" in embed.description
    assert "BDD" not in (embed.footer.text or "")
    assert "lecture de messages" not in (embed.footer.text or "")


def test_panneau_tickets_naffiche_aucune_info_staff():
    from sentinelle.core import tickets

    texte = tickets.TEXTE_PANNEAU.lower()
    assert "admin" not in texte
    assert "staff" not in texte
    assert "test" not in texte
    assert "permission" not in texte
    assert "l'équipe" in texte


# ── Arbre et cycle de vie ─────────────────────────────────────────

def test_guildes_a_synchroniser_ajoute_le_serveur_public(monkeypatch):
    """Un seul bot, deux serveurs : le privé reste toujours synchronisé,
    le public s'ajoute quand DISCORD_GUILD_ID_PUBLIC est renseigné."""
    monkeypatch.setattr(cmd.config, "DISCORD_GUILD_ID", 111)
    monkeypatch.setattr(cmd.config, "PUBLIC_GUILD_ID", 222)

    # Décision 05/11 : personne n'a encore accès aux commandes publiques.
    monkeypatch.setattr(cmd.config, "COMMANDES_PUBLIQUES", False)
    assert cmd.guildes_a_synchroniser() == [111]

    monkeypatch.setattr(cmd.config, "COMMANDES_PUBLIQUES", True)
    assert cmd.guildes_a_synchroniser() == [111, 222]

    monkeypatch.setattr(cmd.config, "PUBLIC_GUILD_ID", 111)  # doublon
    assert cmd.guildes_a_synchroniser() == [111]

    monkeypatch.setattr(cmd.config, "PUBLIC_GUILD_ID", 0)
    assert cmd.guildes_a_synchroniser() == [111]


def test_arbre_declare_toutes_les_commandes():
    import discord

    client = discord.Client(intents=discord.Intents.none())
    arbre = cmd.construire_arbre(client)

    attendues = {
        "quand", "prochain", "apod", "transit", "lancements", "eclipses",
        "meteores", "cometes", "geocroiseurs", "aurores", "dernier",
                    "recherche", "stats", "sante", "niveau", "classement",
        "profil", "daily", "quiz", "quetes", "boutique",
        "saison", "classement_saison", "evenement",
        "saison_staff", "evenement_staff", "quetes_staff",
        "test_reset", "aide",
    }
    assert {c.name for c in arbre.get_commands()} == attendues
    assert len(attendues) == 29


def test_sans_token_la_gateway_ne_demarre_pas(monkeypatch):
    """Désactivé par défaut : sans token, aucun thread, aucun réseau."""
    monkeypatch.setattr(cmd.config, "DISCORD_TOKEN", None)
    bot = cmd.BotCommandes()

    assert bot.actif() is False
    assert bot.demarrer() is False
    assert bot._thread is None


def test_avec_token_et_guilde_le_demarrage_est_tente(monkeypatch):
    monkeypatch.setattr(cmd.config, "DISCORD_TOKEN", "faux-token-de-test")
    monkeypatch.setattr(cmd.config, "DISCORD_GUILD_ID", 123456789)
    bot = cmd.BotCommandes()
    lance = []

    monkeypatch.setattr(
        cmd.threading, "Thread",
        lambda **kwargs: SimpleNamespace(start=lambda: lance.append(kwargs), is_alive=lambda: False),
    )

    assert bot.demarrer() is True
    assert lance and lance[0]["daemon"] is True

