"""
Sentinelle Spatiale · Tests NOTATION des anecdotes (demande 30/09)

Couvre :
  - table anecdote_notes : enregistrement, upsert (1 note/perso, dernière
    gagne), bornes 1-5, moyennes, réinitialisation
  - réinitialisation mémoire : UNE seule fois à l'installation (0/42,
    notes test effacées), JAMAIS ensuite
  - génération hebdo : déclenchée uniquement quand stock neuf ≤ 7,
    lot de 7, prompt contenant anecdotes + notes, succès/échec → #logs
  - cycle intégré : run_anecdotes déclenche réinit + cueillette + hebdo
"""

import asyncio
from unittest.mock import patch

import pytest

from sentinelle.core import database as db
from sentinelle.core import scientific_sources as ss
from sentinelle.modules.anecdotes import anecdotes_notes as nts
from sentinelle.modules.anecdotes import anecdotes_service as ans


def _lot_source(n: int) -> list[dict]:
    """Lot de test conforme au nouveau contrat de provenance."""
    source = ss.SOURCES["nasa_parker"]
    fait = ss.FAITS[0]
    titres = [
        "Parker et le record de vitesse",
        "Le miroir de Webb",
        "La lumière du Soleil",
        "Les huit planètes",
        "Hubble en orbite",
        "Apollo 11 sur la Lune",
        "Bennu et les origines",
    ]
    return [
        {
            "titre": titres[i % len(titres)],
            "texte": "y" * 200,
            "fait_id": fait["fait_id"],
            "source_id": source["source_id"],
            "source": dict(source),
            "domaine": fait["domaine"],
            "difficulte": fait["difficulte"],
        }
        for i in range(n)
    ]


# ── Table anecdote_notes ─────────────────────────────────────────

def test_note_bornes():
    with pytest.raises(ValueError):
        db.enregistrer_note_anecdote(0, 6, "111")
    with pytest.raises(ValueError):
        db.enregistrer_note_anecdote(0, 0, "111")
    db.enregistrer_note_anecdote(0, 1, "111")
    assert db.notes_anecdotes() == {0: [1]}


def test_note_upsert_derniere_gagne():
    db.enregistrer_note_anecdote(3, 2, "alice")
    db.enregistrer_note_anecdote(3, 5, "alice")   # change d'avis
    db.enregistrer_note_anecdote(3, 4, "bob")
    assert db.notes_anecdotes() == {3: [5, 4]}
    assert db.moyenne_note(3) == 4.5


def test_moyenne_sans_note():
    assert db.moyenne_note(99) is None


def test_reinitialisation_notes():
    db.enregistrer_note_anecdote(1, 4, "alice")
    db.enregistrer_note_anecdote(2, 5, "bob")
    nb = db.reinitialiser_notes_anecdotes()
    assert nb == 2
    assert db.notes_anecdotes() == {}


# ── Fenêtre de cueillette ────────────────────────────────────────

def test_fenetre_recolte_depasse_24h():
    """Retour 02/10 : transmission envoyée à 7h00:XX, cueillette à 7h00
    aussi — une fenêtre de 24 h pile ratait la veille si le cycle
    démarrait quelques secondes plus tard (jitter passerelle). 26 h +
    l'upsert (1 note/perso) = cueillette toujours complète et idempotente."""
    assert 25 <= nts.FENETRE_RECOLTE_H <= 48


# ── Récolte : scan #ciel-du-jour ─────────────────────────────────

class _UtilisateurFaux:
    def __init__(self, ident, bot=False):
        self.id = ident
        self.bot = bot


class _ReactionFaux:
    def __init__(self, emoji, utilisateurs):
        self.emoji = emoji
        self._utilisateurs = utilisateurs

    def users(self):
        async def _gen():
            for u in self._utilisateurs:
                yield u
        return _gen()


class _MessageFaux:
    def __init__(self, ident, reactions, embeds=None):
        self.id = ident
        self.reactions = reactions
        self.embeds = embeds or []


class _SalonFaux:
    def __init__(self, messages):
        self._messages = messages

    def history(self, limit=None, after=None):
        async def _gen():
            for m in self._messages:
                yield m
        return _gen()


class _WebhookFaux:
    channel_id = 42


class _ClientFaux:
    def __init__(self, messages):
        self._salon = _SalonFaux(messages)

    def get_channel(self, cid):
        return self._salon

    async def fetch_webhook(self, wid):
        return _WebhookFaux()


def test_recolte_message_sans_embeds_mais_trace(monkeypatch):
    """Retour 02/10 (bug réel) : les transmissions partent par WEBHOOK et
    discord.py renvoie `embeds` VIDE en history — l'ancien filtre
    `if not message.embeds: continue` écartait TOUTES les transmissions
    et la récolte tombait à 0 malgré les réactions 4️⃣/3️⃣ posées sous
    « Rosetta et 67P » et 5️⃣/4️⃣ sous « La Lune ». La trace BDD
    (posted_messages) doit suffire à identifier les transmissions."""
    event_id = db.creer_event(
        categorie="ciel_du_jour", titre="Rosetta et 67P", statut="termine",
        source="anecdotes", external_id="anecdote-2-20261001",
    )
    db.enregistrer_message_discord(event_id, "anecdote", "111", "ciel_du_jour")
    messages = [
        # transmission tracée, embeds[] (ce que renvoie discord.py en history
        # pour un message webhook) : les réactions DOIVENT être récoltées
        _MessageFaux("111", [_ReactionFaux("4️⃣", [_UtilisateurFaux("u1")])], embeds=[]),
        # message NON tracé (récap, APOD…) : jamais compté, embeds ou pas
        _MessageFaux("999", [_ReactionFaux("5️⃣", [_UtilisateurFaux("u2")])], embeds=[]),
    ]
    monkeypatch.setattr(
        nts.config, "get_webhook",
        lambda cat: "https://discord.com/api/webhooks/1234567890/jeton",
    )
    resultats = asyncio.run(nts._recuperer_reactions_hier(_ClientFaux(messages)))
    assert resultats == [("111", 2, 4, "u1")]


# ── Réinitialisation mémoire (UNE fois) ─────────────────────────

def test_reinit_premier_lancement():
    """Installation : vues vidées (0/42) ET notes de la phase test effacées,
    flag memoire_init gravé."""
    db.enregistrer_note_anecdote(7, 2, "hugo")   # note laissée en phase test
    db.sauvegarder_state(module=nts.ETAT_MODULE,
                         donnees_etat={"vues": [7, 12], "generes": []})
    assert nts.reinitialiser_memoire_si_premier_lancement() is True
    etat = db.charger_state(nts.ETAT_MODULE)["donnees_etat"]
    assert etat["vues"] == [] and etat["memoire_init"] is True
    assert db.notes_anecdotes() == {}            # notes test effacées


def test_reinit_jamais_deux_fois():
    """Après l'installation : les notes et l'historique sont conservés
    POUR TOUJOURS (demande explicite 30/09)."""
    db.sauvegarder_state(module=nts.ETAT_MODULE,
                         donnees_etat={"vues": [5], "generes": [], "memoire_init": True})
    db.enregistrer_note_anecdote(5, 5, "hugo")
    assert nts.reinitialiser_memoire_si_premier_lancement() is False
    etat = db.charger_state(nts.ETAT_MODULE)["donnees_etat"]
    assert etat["vues"] == [5]                   # historique intact
    assert db.notes_anecdotes() == {5: [5]}      # note conservée


# ── Bilan des notes pour Gemini ──────────────────────────────────

def test_bilan_notes_seulement_parues_avec_moyennes():
    pool = ans._graines()
    db.enregistrer_note_anecdote(0, 5, "alice")
    db.enregistrer_note_anecdote(0, 3, "bob")
    bilan = nts.bilan_notes(pool, vues=[0, 1])   # 0 = notée, 1 = parue non notée
    assert len(bilan) == 2
    assert bilan[0]["titre"] == pool[0]["titre"]
    assert bilan[0]["moyenne"] == 4.0 and bilan[0]["nb_notes"] == 2
    assert bilan[1]["moyenne"] is None           # l'index 1 n'est pas dans bilan_notes
    bilan_non_parue = nts.bilan_notes(pool, vues=[0])
    assert len(bilan_non_parue) == 1             # l'index 1 (non paru) exclu quand non listé


def test_bilan_note_absente_menagee():
    pool = ans._graines()
    bilan = nts.bilan_notes(pool, vues=[2])
    assert bilan[0]["moyenne"] is None and bilan[0]["nb_notes"] == 0


def test_prompt_reappro_contient_notes():
    pool = ans._graines()
    db.enregistrer_note_anecdote(0, 5, "alice")
    db.enregistrer_note_anecdote(1, 1, "alice")
    prompt = nts._prompt_reappro(nts.bilan_notes(pool, [0, 1]), nb=7)
    assert "note moyenne 5/5" in prompt
    assert "note moyenne 1/5" in prompt
    assert "7 NOUVELLES anecdotes" in prompt
    assert pool[0]["titre"] in prompt


# ── Génération hebdo (seuil 7, lot 7, logs) ──────────────────────

def _etat_stock(stock_neuf: int):
    """State : 42 graines dont (42 - stock_neuf) déjà vues → stock_neuf neuves."""
    vues = list(range(42 - stock_neuf))
    return {"donnees_etat": {"vues": vues, "generes": [], "memoire_init": True}}


def test_hebdo_pas_declenche_avec_stock():
    """Stock neuf > 7 → AUCUNE requête Gemini (1/semaine max)."""
    with (
        patch.object(ans.db, "charger_state", return_value=_etat_stock(12)),
        patch("sentinelle.core.gemini_utils._gemini_service") as mock_gem,
    ):
        assert nts.reappro_hebdo_si_besoin() == 0
        mock_gem.assert_not_called()


def test_hebdo_declenche_seuil_et_lot_de_7():
    """Stock neuf = 7 → requête, lot de 7 validé, ajouté au pool, #logs."""
    lot = _lot_source(7)
    with (
        patch.object(ans.db, "charger_state", return_value=_etat_stock(7)),
        patch.object(ans.db, "sauvegarder_state") as mock_save,
        patch.object(ans, "generer_lot_gemini", return_value=lot),
        patch("sentinelle.core.embed_templates.log_embed") as mock_log,
        patch("sentinelle.modules.anecdotes.anecdotes_notes.asyncio") as mock_aio,
    ):
        mock_aio.run.return_value = "666"
        ajoutees = nts.reappro_hebdo_si_besoin()
    assert ajoutees == 7
    mock_save.assert_called_once()
    # Le message de succès part dans #logs (sans contenu)
    mock_log.assert_called_once()
    assert "7" in mock_log.call_args.args[2]


def test_hebdo_echec_gemini_sans_perte():
    """Gemini KO → 0 ajout, message d'échec #logs, rotation continue."""
    with (
        patch.object(ans.db, "charger_state", return_value=_etat_stock(5)),
        patch.object(ans.db, "sauvegarder_state") as mock_save,
        patch("sentinelle.core.gemini_utils._gemini_service", return_value=object()),
        patch("sentinelle.core.gemini_utils.demander_json", return_value=None),
        patch("sentinelle.modules.anecdotes.anecdotes_notes.send_error_to_discord") as mock_err,
    ):
        assert nts.reappro_hebdo_si_besoin() == 0
        mock_save.assert_not_called()
        mock_err.assert_called_once()
        assert "ÉCHOUÉE" in mock_err.call_args.args[1]


def test_hebdo_lot_partiellement_valide():
    """2 anecdotes refusées (doublon + trop courte) → seules les bonnes
    entrent : le lot final peut être < 7, jamais corrompu."""
    lot = _lot_source(5) + [
        {**_lot_source(1)[0], "titre": ans._graines()[0]["titre"]},  # doublon
        {"titre": "Trop courte", "texte": "court"},                  # sans source
    ]
    with (
        patch.object(ans.db, "charger_state", return_value=_etat_stock(7)),
        patch.object(ans.db, "sauvegarder_state") as mock_save,
        patch.object(ans, "generer_lot_gemini", return_value=lot),
        patch("sentinelle.core.embed_templates.log_embed") as mock_log,
        patch("sentinelle.modules.anecdotes.anecdotes_notes.asyncio") as mock_aio,
    ):
        mock_aio.run.return_value = "666"
        assert nts.reappro_hebdo_si_besoin() == 5
        mock_save.assert_called_once()
        assert "5" in mock_log.call_args.args[2]


# ── Cycle intégré ────────────────────────────────────────────────

def test_cycle_declenche_reinit_et_cueillette():
    """run_anecdotes appelle réinit + cueillette (et le réappro hebdo)."""
    with (
        patch.object(nts, "reinitialiser_memoire_si_premier_lancement",
                     return_value=False) as mock_reinit,
        patch.object(nts, "cueillir_reactions", return_value=0) as mock_cueille,
        patch.object(nts, "reappro_hebdo_si_besoin", return_value=0) as mock_hebdo,
        patch.object(ans, "toutes_les_anecdotes", return_value=ans._graines()),
        patch.object(ans.db, "charger_state", return_value=_etat_stock(30)),
        patch.object(ans, "_prochaine_anecdote", return_value=(0, ans._graines()[0])),
        patch.object(ans.discord_sender, "send_embed", return_value="777"),
        patch.object(ans.db, "creer_event", return_value=9),
        patch.object(ans.db, "enregistrer_message_discord"),
    ):
        assert ans.run_anecdotes(dry_run=False) == 1
    mock_reinit.assert_called_once()
    mock_cueille.assert_called_once()
    mock_hebdo.assert_called_once()


def test_cycle_apres_generation_conserve_le_lot_genere():
    """Retour 13/11 : les logs disaient « pool 42 → 49 » chaque matin,
    puis le state retombait à `generes=[]`. Le cycle lisait `generes`
    AVANT le réappro et réécrivait cette valeur périmée après l'envoi.
    Le lot Gemini doit survivre au passage de `run_anecdotes`."""
    graines = ans._graines()
    lot = [
        {"titre": f"Générée {i}", "texte": "x" * 150}
        for i in range(7)
    ]
    db.sauvegarder_state(
        module=ans.ETAT_MODULE,
        donnees_etat={
            "vues": list(range(36)),
            "generes": [],
            "memoire_init": True,
        },
    )

    def _reappro(dry_run=False):
        etat = db.charger_state(ans.ETAT_MODULE) or {}
        donnees = dict(etat.get("donnees_etat") or {})
        donnees["generes"] = lot
        db.sauvegarder_state(module=ans.ETAT_MODULE, donnees_etat=donnees)
        return len(lot)

    pools = iter([graines, graines + lot])
    with (
        patch.object(nts, "reinitialiser_memoire_si_premier_lancement",
                     return_value=False),
        patch.object(nts, "cueillette_deja_faite_aujourdhui", return_value=True),
        patch.object(nts, "reappro_hebdo_si_besoin", side_effect=_reappro),
        patch.object(ans, "toutes_les_anecdotes", side_effect=lambda: next(pools)),
        patch.object(ans, "_prochaine_anecdote", return_value=(36, graines[0])),
        patch.object(ans.discord_sender, "send_embed", return_value="777"),
        patch.object(ans.db, "creer_event", return_value=9),
        patch.object(ans.db, "enregistrer_message_discord"),
    ):
        assert ans.run_anecdotes(dry_run=False) == 1

    etat = db.charger_state(ans.ETAT_MODULE)["donnees_etat"]
    assert len(etat["generes"]) == 7
    assert etat["generes"] == lot
    assert etat["vues"][-1] == 36
    assert etat["memoire_init"] is True


def test_cycle_dry_run_ne_cueille_rien():
    """Dry-run : ni réinit, ni cueillette, ni appel Gemini."""
    with (
        patch.object(nts, "reinitialiser_memoire_si_premier_lancement") as mock_reinit,
        patch.object(nts, "cueillir_reactions") as mock_cueille,
        patch.object(nts, "reappro_hebdo_si_besoin") as mock_hebdo,
        patch.object(ans, "toutes_les_anecdotes", return_value=ans._graines()),
        patch.object(ans.db, "charger_state", return_value=_etat_stock(30)),
        patch.object(ans, "_prochaine_anecdote", return_value=(0, ans._graines()[0])),
    ):
        assert ans.run_anecdotes(dry_run=True) == 1
    mock_reinit.assert_not_called()
    mock_cueille.assert_not_called()
    mock_hebdo.assert_not_called()


# ── Job 6h45 + rapport quotidien #logs (demande 02/10) ──────────

def test_run_anecdotes_notes_recolte_grave_et_rapporte():
    """Le job 6h45 récolte, grave le marker du jour et poste la preuve
    quotidienne dans #logs (comptes uniquement, bon salon)."""
    db.sauvegarder_state(
        module=nts.ETAT_CUEILLETTE,
        donnees_etat={"derniere_cueillette": "2000-01-01"},   # pas aujourd'hui
    )
    db.enregistrer_note_anecdote(5, 4, "alice")               # déjà notée hier
    with (
        patch.object(nts, "cueillir_reactions", return_value=2) as mock_cueille,
        patch("sentinelle.core.discord_sender.discord_sender.send_embed",
              return_value="1") as mock_send,
    ):
        assert nts.run_anecdotes_notes(dry_run=False) == 1
    mock_cueille.assert_called_once()
    mock_send.assert_called_once()
    assert mock_send.call_args.args[0] == "logs"
    payload = mock_send.call_args.args[1]
    message = next(
        f["value"] for f in payload["fields"] if "Message" in f["name"]
    )
    assert "2" in message                                     # 2 réactions cueillies
    etat = db.charger_state(nts.ETAT_CUEILLETTE)
    assert (etat.get("donnees_etat") or {}).get("nb_notes") == 2


def test_run_anecdotes_notes_skip_si_deja_fait_ce_matin():
    """Déjà cueilli ce matin → rien à refaire, aucun second rapport."""
    db.sauvegarder_state(
        module=nts.ETAT_CUEILLETTE,
        donnees_etat={"derniere_cueillette": nts._date_du_jour()},
    )
    with (
        patch.object(nts, "cueillir_reactions") as mock_cueille,
        patch("sentinelle.core.discord_sender.discord_sender.send_embed") as mock_send,
    ):
        assert nts.run_anecdotes_notes(dry_run=False) == 0
    mock_cueille.assert_not_called()
    mock_send.assert_not_called()


def test_cycle_7h_saute_cueillette_si_deja_faite():
    """Le cycle 7h ne refait PAS la cueillette si le créneau 6h45 a déjà
    tourné (demande 02/10 : ni double récolte, ni double rapport)."""
    with (
        patch.object(nts, "cueillette_deja_faite_aujourdhui", return_value=True),
        patch.object(nts, "reinitialiser_memoire_si_premier_lancement"),
        patch.object(nts, "cueillir_reactions") as mock_cueille,
        patch.object(nts, "rapport_logs") as mock_rapport,
        patch.object(nts, "reappro_hebdo_si_besoin"),
        patch.object(ans, "toutes_les_anecdotes", return_value=ans._graines()),
        patch.object(ans.db, "charger_state", return_value=_etat_stock(30)),
        patch.object(ans, "_prochaine_anecdote", return_value=(0, ans._graines()[0])),
        patch.object(ans.discord_sender, "send_embed", return_value="777"),
        patch.object(ans.db, "creer_event", return_value=9),
        patch.object(ans.db, "enregistrer_message_discord"),
    ):
        assert ans.run_anecdotes(dry_run=False) == 1
    mock_cueille.assert_not_called()
    mock_rapport.assert_not_called()


# ── Index ← external_id ─────────────────────────────────────────

def test_index_depuis_external_id():
    db.sauvegarder_state(module="x", donnees_etat={})
    event_id = db.creer_event(
        categorie="ciel_du_jour", titre="t", statut="termine",
        source="anecdotes", external_id="anecdote-17-20261004",
    )
    assert nts._index_depuis_external_id(event_id) == 17


def test_index_external_id_etranger():
    event_id = db.creer_event(
        categorie="ciel_du_jour", titre="t", statut="termine",
        source="autre", external_id="recap-20261004",
    )
    assert nts._index_depuis_external_id(event_id) is None
