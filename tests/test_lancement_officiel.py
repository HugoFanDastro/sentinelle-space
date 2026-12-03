"""
Sentinelle Spatiale — Tests du protocole d'inauguration (6.2)

Règles héritées du conftest : aucun Discord réel, BDD jetable par test.
La passerelle est mockée OU pilotée en mémoire (jamais connectée).
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sentinelle.core import database as db
from sentinelle.core import lancement_officiel as lo
from sentinelle.core import passerelle_discord as pd


# ════════════════════════════════════════════════════════════════
# État persistant
# ════════════════════════════════════════════════════════════════

def test_mission_pas_lancee_au_debut():
    assert lo.mission_deja_lancee() is False


def test_mission_lancee_est_gravee_et_idempotente():
    lo._graver_mission_lancee("999888777")
    assert lo.mission_deja_lancee() is True

    # Re-graver (redémarrage) ne change rien : toujours lancée
    lo._graver_mission_lancee("999888777")
    assert lo.mission_deja_lancee() is True

    etat = db.charger_state(lo.ETAT_MODULE)
    assert etat["donnees_etat"]["message_id"] == "999888777"


def test_protocole_inactif_sans_token(monkeypatch):
    monkeypatch.setattr(lo.config, "DISCORD_TOKEN", None, raising=False)
    assert lo.protocole_actif() is False


def test_protocole_inactif_sans_flag_manuel(monkeypatch):
    """Incident 08/10 : un token SEUL ne doit plus suffire — une BDD vide
    ne doit plus jamais déclencher la purge des salons au redémarrage."""
    monkeypatch.setattr(lo.config, "DISCORD_TOKEN", "XOXO-secret", raising=False)
    monkeypatch.delenv("SENTINELLE_JOUR_J", raising=False)
    assert lo.protocole_actif() is False


def test_protocole_inactif_meme_avec_token_et_flag(monkeypatch):
    """P08 : le flag historique ne suffit plus, même avec un token valide.

    Une variable d'environnement posée par erreur ne doit jamais pouvoir
    purger les salons ni réinitialiser les événements.
    """
    monkeypatch.setattr(lo.config, "DISCORD_TOKEN", "XOXO-secret", raising=False)
    monkeypatch.setenv("SENTINELLE_JOUR_J", "1")
    assert lo.PROTOCOLE_NEUTRALISE is True
    assert lo.protocole_actif() is False


# ════════════════════════════════════════════════════════════════
# Remise à zéro (purge anti-doublons)
# ════════════════════════════════════════════════════════════════

def test_reinitialiser_dedoublonnage_vide_events_et_state():
    db.creer_event("lancements", "Falcon 9 — Starlink", source="ll2",
                   external_id="abc")
    db.creer_event("cometes", "C/2026 A1", source="mpc", external_id="def")
    db.sauvegarder_state(module="cosmos_gw", dernier_id_traite="gw_42")

    nb = lo.reinitialiser_dedoublonnage()

    assert nb == 2
    assert db.get_events_par_categorie("lancements") == []
    assert db.get_events_par_categorie("cometes") == []
    assert db.charger_state("cosmos_gw") is None


def test_reinitialiser_dedoublonnage_sur_base_vide():
    assert lo.reinitialiser_dedoublonnage() == 0


def test_reinitialiser_preserve_etat_inauguration():
    """Le verrou 'mission lancée' survit à la remise à zéro."""
    lo._graver_mission_lancee("111")
    lo.reinitialiser_dedoublonnage()
    assert lo.mission_deja_lancee() is True


# ════════════════════════════════════════════════════════════════
# Message inaugural
# ════════════════════════════════════════════════════════════════

def test_embed_inauguration_respecte_les_limites_discord():
    embed = lo.construire_embed_inauguration()
    assert embed["title"]
    assert "bouton" in embed["description"].lower()
    assert len(embed["description"]) <= 4096   # limite Discord description
    assert len(embed["title"]) <= 256          # limite Discord titre
    assert isinstance(embed["color"], int)
    assert embed["footer"]["text"].startswith("SENTINELLE SPATIALE")


def test_embed_inauguration_cite_les_13_surveillances():
    desc = lo.construire_embed_inauguration()["description"]
    for mot in ("Fusées", "Missions", "Exoplanètes", "Cosmos violent",
                "Comètes", "Éclipses", "Aurores", "Géocroiseurs",
                "Image du jour", "Ciel du jour"):
        assert mot in desc, f"section manquante : {mot}"


def test_embed_mission_lancee_confirme_et_ne_dit_plus_dattendre():
    """Retour utilisateur 30/09 : au clic, le message doit confirmer la
    mise en service (plus de « attendez votre feu vert »)."""
    embed = lo.construire_embed_mission_lancee()
    desc = embed["description"]
    assert "MISSION LANCÉE" in embed["title"]
    assert "À L'AFFÛT" in desc
    assert "attend" not in desc.lower()          # plus d'attente de feu vert
    assert "bouton" not in desc.lower()          # le bouton n'a plus de sens
    for mot in ("Fusées", "Missions", "Exoplanètes", "Cosmos violent",
                "Comètes", "Éclipses", "Aurores", "Géocroiseurs",
                "Image du jour", "Ciel du jour"):
        assert mot in desc, f"section manquante : {mot}"
    assert embed["footer"]["text"].startswith("SENTINELLE SPATIALE")
    assert len(desc) <= 4096


# ════════════════════════════════════════════════════════════════
# Purge des salons (passerelle mockée)
# ════════════════════════════════════════════════════════════════

def test_purger_salons_passe_par_la_passerelle(monkeypatch):
    """Primitive historique testée isolément, sans chemin de démarrage."""
    mock = AsyncMock(return_value=7)
    monkeypatch.setattr(pd.passerelle, "purger_salon", mock)

    resultats = asyncio.run(lo.purger_salons())

    assert set(resultats) == set(lo.SALONS_PUBLICS)
    assert all(v == 7 for v in resultats.values())
    assert mock.await_count == len(lo.SALONS_PUBLICS)


def test_purger_salons_resilient_si_un_salon_plante(monkeypatch):
    """Un salon en erreur ne doit pas bloquer la purge des autres."""
    async def _mixed(categorie: str) -> int:
        if categorie == "apod":
            raise RuntimeError("boom")
        return 2

    monkeypatch.setattr(pd.passerelle, "purger_salon", _mixed)
    resultats = asyncio.run(lo.purger_salons())
    assert resultats["apod"] == -1
    assert resultats["lancements"] == 2


def test_logs_epargne_par_la_purge():
    assert "logs" not in lo.SALONS_PUBLICS


# ════════════════════════════════════════════════════════════════
# Le bouton : un clic, une mission (passerelle en mémoire)
# ════════════════════════════════════════════════════════════════

def _interaction_fake(message_id="424242"):
    return SimpleNamespace(
        message=SimpleNamespace(id=message_id, edit=AsyncMock()),
        response=SimpleNamespace(
            edit_message=AsyncMock(),
            defer=AsyncMock(),
            send_message=AsyncMock(),
        ),
    )


@pytest.fixture
def protocole_historique(monkeypatch):
    """Isole les tests de la mécanique historique du bouton.

    La production reste neutralisée : le test dédié ci-dessous vérifie le
    comportement par défaut. Ce fixture ne sert qu'à ne pas perdre la
    couverture des anciens callbacks, sans les rendre accessibles au boot.
    """
    monkeypatch.setattr(lo, "PROTOCOLE_NEUTRALISE", False)


def _bouton_fake():
    import discord
    return SimpleNamespace(disabled=False, label="LANCER LA MISSION",
                           style=discord.ButtonStyle.success)


def _cliquer(vue, interaction, bouton=None):
    """Simule le clic : le callback décoré de discord.py prend juste
    l'interaction (vue + bouton résolus en interne → le VRAI bouton de
    la vue, vue.lancer, est modifié)."""
    asyncio.run(vue.lancer.callback(interaction))


def test_clic_historique_neutralise_ne_grave_rien():
    """P08 : un ancien message inaugural ne peut plus lancer la mission."""
    passerelle_locale = pd.PasserelleDiscord()
    vue = pd.VueInauguration(passerelle_locale)
    interaction = _interaction_fake()

    _cliquer(vue, interaction)

    interaction.response.send_message.assert_awaited_once()
    interaction.response.edit_message.assert_not_awaited()
    interaction.response.defer.assert_not_awaited()
    assert lo.mission_deja_lancee() is False
    assert passerelle_locale._clic_recu is False


def test_clic_bouton_grave_etat_et_desactive_le_bouton(protocole_historique):
    passerelle_locale = pd.PasserelleDiscord()
    vue = pd.VueInauguration(passerelle_locale)
    interaction = _interaction_fake()
    bouton = _bouton_fake()

    _cliquer(vue, interaction, bouton)

    # État gravé : jamais deux fois l'inauguration
    assert lo.mission_deja_lancee() is True
    assert db.charger_state(lo.ETAT_MODULE)["donnees_etat"]["message_id"] == "424242"
    # Bouton désactivé + relibellé (le VRAI bouton de la vue)
    assert vue.lancer.disabled is True
    assert vue.lancer.label == "MISSION LANCÉE"
    # Le message entier est ré-édité avec l'embed « mission lancée »
    interaction.response.edit_message.assert_awaited_once()
    kwargs = interaction.response.edit_message.await_args.kwargs
    assert "MISSION LANCÉE" in kwargs["embed"].title
    # Le feu vert est levé
    assert passerelle_locale._clic_recu is True


def test_clic_survit_a_un_echec_dedition_du_message(protocole_historique):
    """Si Discord refuse l'édition du message inaugural, le feu vert
    part QUAND MÊME (la mission ne doit pas dépendre du cosmétique)."""
    import discord

    passerelle_locale = pd.PasserelleDiscord()
    vue = pd.VueInauguration(passerelle_locale)
    interaction = _interaction_fake()
    fausse_reponse = SimpleNamespace(status=500, reason="Internal Server Error")
    interaction.response.edit_message = AsyncMock(
        side_effect=discord.HTTPException(fausse_reponse, "boom")
    )

    _cliquer(vue, interaction)

    # Le repli (édition directe du message) a bien été exécuté, et surtout :
    interaction.message.edit.assert_awaited_once()
    assert lo.mission_deja_lancee() is True
    assert passerelle_locale._clic_recu is True


def test_double_clic_ignorer_silencieusement(protocole_historique):
    passerelle_locale = pd.PasserelleDiscord()
    vue = pd.VueInauguration(passerelle_locale)
    interaction = _interaction_fake()
    bouton = _bouton_fake()

    _cliquer(vue, interaction, bouton)
    _cliquer(vue, interaction, bouton)  # second clic

    # Le second clic ne re-modifie PAS le message (juste defer)
    interaction.response.edit_message.assert_awaited_once()
    interaction.response.defer.assert_awaited_once()


def test_attendre_feu_vert_bloque_puis_libere():
    passerelle_locale = pd.PasserelleDiscord()

    async def scenario():
        tache = asyncio.create_task(passerelle_locale.attendre_feu_vert(timeout=5))
        await asyncio.sleep(0.05)          # la tâche est bien bloquée
        assert not tache.done()
        passerelle_locale.marquer_feu_vert()
        await asyncio.wait_for(tache, timeout=2)

    asyncio.run(scenario())


def test_cycle_initial_appelle_tous_les_modules(monkeypatch):
    appels = []

    def _faux_module(nom):
        def _run(date=None, dry_run=False):
            appels.append(nom)
            return True
        return _run

    import sentinelle.main as main_module
    faux = {nom: _faux_module(nom) for nom in lo.MODULES_CYCLE_INITIAL}
    monkeypatch.setattr(main_module, "MODULES", faux)

    lo._lancer_cycle_initial()

    assert sorted(appels) == sorted(lo.MODULES_CYCLE_INITIAL)


def test_cycle_initial_survit_a_un_module_en_panique(monkeypatch):
    import sentinelle.main as main_module

    def _run_ko(date=None, dry_run=False):
        raise RuntimeError("API en feu")

    def _run_ok(date=None, dry_run=False):
        return True

    monkeypatch.setattr(main_module, "MODULES",
                        {"lancements": _run_ko, "apod": _run_ok})
    # Ne doit PAS lever : un module cassé n'empêche pas les autres
    lo._lancer_cycle_initial()


# ════════════════════════════════════════════════════════════════
# Fix 01/10 (jour J RÉEL) : la course temporelle du wait_until_ready
# faisait crash-boucler le service au premier boot avec token.
# ════════════════════════════════════════════════════════════════

def test_demarrer_client_attend_la_ready_sans_race(monkeypatch):
    """L'ancien wait_until_ready() immédiat gagnait la course contre le
    login() (Event interne _ready = MISSING → AttributeError). Désormais
    on sonde is_ready() (sûr si MISSING) : le client devient prêt → OK."""
    import asyncio

    async def _start_eternel(_token=None):
        # client.start() réel ne se termine JAMAIS (session gateway) —
        # un AsyncMock rendrait la tâche morte aussitôt (faux « token
        # invalide »), on simule donc une session qui tient.
        await asyncio.sleep(30)

    client = SimpleNamespace(
        is_closed=lambda: False,
        is_ready=lambda: False,
        start=_start_eternel,
    )
    monkeypatch.setattr(pd, "discord", SimpleNamespace(Client=object))
    monkeypatch.setattr(pd.PasserelleDiscord, "_creer_client",
                        lambda self: client)

    p = pd.PasserelleDiscord()

    async def _scenario():
        tache = asyncio.create_task(p._demarrer_client())
        # La passerelle tourne en parallèle : le client devient prêt
        # « plus tard » (simule le temps de login gateway).
        await asyncio.sleep(0.3)
        client.is_ready = lambda: True
        assert await asyncio.wait_for(tache, timeout=2) is client

    asyncio.run(_scenario())


def test_demarrer_client_token_invalide_erreur_claire(monkeypatch):
    """Token rejeté par Discord : la tâche meurt → RuntimeError EXPLICITE
    (au lieu d'un AttributeError mystérieux + crash-boucle systemd)."""
    import asyncio

    client = SimpleNamespace(
        is_closed=lambda: False,
        is_ready=lambda: False,
        start=AsyncMock(side_effect=RuntimeError("Login failure")),
    )
    monkeypatch.setattr(pd, "discord", SimpleNamespace(Client=object))
    monkeypatch.setattr(pd.PasserelleDiscord, "_creer_client",
                        lambda self: client)

    p = pd.PasserelleDiscord()

    async def _scenario():
        with pytest.raises(RuntimeError, match="token invalide"):
            await p._demarrer_client()

    asyncio.run(_scenario())


def test_executer_jour_j_ne_lance_plus_la_coroutine(monkeypatch):
    """P08 : même l'entrée synchrone historique ne doit plus rien lancer."""
    coroutine = AsyncMock(side_effect=AssertionError("ne doit pas être appelée"))
    monkeypatch.setattr(lo, "_jour_j_async", coroutine)

    assert lo.executer_jour_j() is None
    coroutine.assert_not_awaited()


def test_executer_protocole_ne_purge_ni_ne_publie(monkeypatch):
    """P08 : les opérations destructives ne sont plus accessibles."""
    reset = AsyncMock(side_effect=AssertionError("reset interdit"))
    purge = AsyncMock(side_effect=AssertionError("purge interdite"))
    publication = AsyncMock(side_effect=AssertionError("publication interdite"))
    monkeypatch.setattr(lo, "reinitialiser_dedoublonnage", reset)
    monkeypatch.setattr(lo, "purger_salons", purge)
    monkeypatch.setattr(pd.passerelle, "publier_inauguration", publication)

    assert asyncio.run(lo.executer_protocole()) is None
    reset.assert_not_called()
    purge.assert_not_awaited()
    publication.assert_not_awaited()


def test_le_demarrage_ne_reference_plus_le_protocole():
    """Le runtime nominal ne doit plus importer ni appeler ce chemin."""
    import inspect
    import sentinelle.main as main_module

    source = inspect.getsource(main_module.run_scheduler)
    for interdit in (
        "executer_jour_j", "executer_protocole", "_lancer_cycle_initial",
        "purger_salons", "reinitialiser_dedoublonnage",
    ):
        assert interdit not in source, interdit
    assert "NOMINAL" in source
