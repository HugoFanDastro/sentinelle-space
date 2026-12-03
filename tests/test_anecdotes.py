"""
Sentinelle Spatiale · Tests module ANECDOTES (Transmission cosmique)

Couvre :
  - pool graines (42 d'origine, embarquées) + générées Gemini
  - rotation sans doublon tant qu'il reste du neuf, puis rotation
  - réapprovisionnement : déclenchement sous le seuil, validation stricte
    du lot (structure, longueurs, anti-doublon de titres), non-bloquant
  - embed : style TRANSMISSION COSMIQUE, barre ▰▱, limites Discord
  - cycle : envoi → event + posted_messages + état, dry-run sans effet,
    échec réseau sans perte, réappro en cours de cycle
"""

from unittest.mock import patch

from sentinelle.core import database as db
from sentinelle.core import gemini_utils
from sentinelle.core import scientific_sources as ss
from sentinelle.modules.anecdotes import anecdotes_service as ans
from sentinelle.modules.anecdotes import anecdotes_notes as nts_mod


# ── Pool & graines ───────────────────────────────────────────────

def test_pool_graines_42():
    graines = ans._graines()
    assert len(graines) == 42
    assert all(
        {"titre", "texte"} <= set(a) and a["titre"] and a["texte"]
        for a in graines
    )
    assert graines[4].get("source_id") == "nasa_parker"


def test_toutes_les_anecdotes_fusionne_generes():
    with patch.object(ans.db, "charger_state", return_value={
        "donnees_etat": {
            "vues": [],
            "generes": [{"titre": "Générée", "texte": "x" * 100}],
        }
    }):
        pool = ans.toutes_les_anecdotes()
    assert len(pool) == 43  # 42 graines + 1 générée


def test_generes_corrompus_ignores():
    with patch.object(ans.db, "charger_state", return_value={"donnees_etat": {
        "generes": [{"titre": ""}, "pas-un-dict", None, {"titre": "ok", "texte": "y" * 50}],
    }}):
        assert len(ans._generes()) == 1


# ── Rotation ─────────────────────────────────────────────────────

def test_premier_cycle_amorce_avec_historique_ancien_bot():
    """État absent → les 6 déjà transmises par le Bot Anecdotes sont
    marquées vues : la rotation continue (36 restantes), pas de rediffusion."""
    with patch.object(ans.db, "charger_state", return_value=None):
        vues = ans.charger_historique()
    assert sorted(vues) == [2, 12, 13, 16, 34, 38]


def test_rotation_neuf_sans_doublon():
    """42 cycles : chaque anecdote passe une fois, jamais deux."""
    pool = ans._graines()
    vues = []
    for _ in range(42):
        i, _a = ans._prochaine_anecdote(pool, vues)
        assert i not in vues          # jamais de doublon tant qu'il reste du neuf
        vues.append(i)
    assert sorted(vues) == list(range(42))


def test_rotation_epuisee_repart():
    pool = ans._graines()
    i, a = ans._prochaine_anecdote(pool, list(range(42)))
    assert 0 <= i < 42 and a is pool[i]   # rotation : les vues redeviennent dispo


def test_rotation_pool_vide():
    assert ans._prochaine_anecdote([], []) is None


# ── Barre de progression ─────────────────────────────────────────

def test_barre_progression():
    assert ans.generer_barre_progression(0, 42) == "▱" * 15
    assert ans.generer_barre_progression(42, 42) == "▰" * 15
    assert ans.generer_barre_progression(21, 42) == "▰" * 7 + "▱" * 8
    assert ans.generer_barre_progression(0, 0) == "▱" * 15


# ── Validation des anecdotes générées ────────────────────────────

def test_validation_anecdote_generee():
    titres = {"sh2-129"}
    source = ss.SOURCES["nasa_parker"]
    fait = ss.FAITS[0]
    assert ans.valider_anecdote_generee(
        {"titre": "Nouvelle", "texte": "x" * 150}, titres,
        source=source, fait=fait,
    )
    assert not ans.valider_anecdote_generee(
        {"titre": "SH2-129", "texte": "x" * 150}, titres,
        source=source, fait=fait,
    )
    assert not ans.valider_anecdote_generee(
        {"titre": "", "texte": "x" * 150}, titres,
        source=source, fait=fait,
    )
    assert not ans.valider_anecdote_generee(
        {"titre": "T", "texte": "court"}, titres,
        source=source, fait=fait,
    )
    assert not ans.valider_anecdote_generee(
        {"titre": "T", "texte": "x" * 901}, titres,
        source=source, fait=fait,
    )
    # Sans source, même une structure parfaite est refusée (fail-closed).
    assert not ans.valider_anecdote_generee(
        {"titre": "Sans source", "texte": "x" * 150}, titres
    )
    assert not ans.valider_anecdote_generee("pas un dict", titres)


# ── Réapprovisionnement ──────────────────────────────────────────

def test_reappro_pas_besoin_stock_suffisant():
    pool = ans._graines()
    p2, nouvelles = ans.reapprovisionner_si_besoin(pool, [])
    assert p2 is pool and nouvelles == []


def test_reappro_declenche_sous_le_seuil_et_fusionne():
    pool = ans._graines()
    vues = list(range(38))  # 4 restantes < seuil 5
    lot = [{"titre": f"Nouvelle {i}", "texte": "x" * 150} for i in range(10)]
    with patch.object(ans, "generer_lot_gemini", return_value=lot):
        p2, nouvelles = ans.reapprovisionner_si_besoin(pool, vues)
    assert len(nouvelles) == 10
    assert len(p2) == 52   # 42 graines + 10 générées


def test_reappro_gemini_ko_non_bloquant():
    pool = ans._graines()
    vues = list(range(38))
    with patch.object(ans, "generer_lot_gemini", return_value=[]):
        p2, nouvelles = ans.reapprovisionner_si_besoin(pool, vues)
    assert nouvelles == [] and p2 is pool   # la rotation prendra le relais


def test_lot_gemini_valide_et_filtra():
    class FakeService:
        pass

    reponse = [
        {"fait_id": "webb_miroir_2021", "titre": "Bonne", "texte": "x" * 150},
        {"fait_id": "webb_miroir_2021", "titre": "  bonne  ", "texte": "x" * 150},
        {"fait_id": "webb_miroir_2021", "titre": "Trop courte", "texte": "court"},
        {"titre": "Sans fait", "texte": "x" * 150},
        "pas un dict",
    ]
    with (
        patch.object(gemini_utils, "_gemini_service", return_value=FakeService()),
        patch.object(gemini_utils, "demander_json", return_value=reponse),
        patch.object(ans, "toutes_les_anecdotes", return_value=ans._graines()),
    ):
        lot = ans.generer_lot_gemini()
    assert len(lot) == 1 and lot[0]["titre"] == "Bonne"
    assert lot[0]["source_id"] == "nasa_webb"


def test_lot_gemini_sans_cle_vide():
    with patch.object(gemini_utils, "_gemini_service", return_value=None):
        assert ans.generer_lot_gemini() == []


# ── Embed ────────────────────────────────────────────────────────

def test_payload_style_transmission_cosmique():
    pool = ans._graines()
    payload = ans.construire_payload(pool[0], 6, 42, entete="📡 Test...")
    assert payload["title"] == "✦ ⋆ TRANSMISSION COSMIQUE ⋆ ✦"
    # L'entête aléatoire vit dans la description, dans le cadre Sentinelle
    assert "📡 Test..." in payload["description"]
    assert "TRANSMISSION COSMIQUE" in payload["description"]
    f_titre, f_barre = payload["fields"][:2]   # + Horodatage/Réf. ajoutés par le builder
    assert pool[0]["titre"] in f_titre["name"]
    assert f_titre["value"] == f"```{pool[0]['texte']}```"
    assert "6/42" in f_barre["value"]
    assert "▰" in f_barre["value"] or "▱" in f_barre["value"]


def test_nouvelle_identite_premiere_classe():
    """09/10 : les transmissions ont leur propre salon → leur propre
    identité partout : author 🌌 (pas 👁️ Résumé), couleur violette, réf
    ANE-… (pas CDJ-…), et un footer qui identifie la TRANSMISSION."""
    from sentinelle.core.identity import IdentityManager
    from sentinelle.design.color_manager import ColorManager

    pool = ans._graines()
    payload = ans.construire_payload(pool[0], 6, 42, entete="📡 Test...")
    assert payload["footer"]["text"].startswith("SENTINELLE SPATIALE · Réf. ANE-"), (
        f"réf attendue ANE-…, obtenue : {payload['footer']['text']}"
    )
    # Couleur violette de la catégorie (config.yaml categories.anecdotes)
    def hexa(p):
        c = p.get("color")
        return c if isinstance(c, int) else int(c)
    assert hexa(payload) == ColorManager().get_color("anecdotes"), (
        f"couleur anecdotes attendue, obtenue #{hexa(payload):06X}"
    )
    # L'identité résolue par le sender : la catégorie, pas "Résumé"
    identite = IdentityManager().get_category("anecdotes")
    assert identite.name == "🌌 TRANSMISSION COSMIQUE"


def test_ref_stable_et_distincte_par_transmission():
    """Règle réfs = clés primaires : deux transmissions du même jour ont
    des réfs ANE différentes (slug du titre), et la réf d'une même
    anecdote est stable d'un appel à l'autre."""
    from sentinelle.core.ref_generator import ref_evenement, slug_discriminant
    import datetime as dt

    ancre = dt.datetime(2026, 10, 9, 5, 0, tzinfo=dt.timezone.utc)
    r1 = ref_evenement("anecdotes", ancre, slug_discriminant("Andromède"))
    r2 = ref_evenement("anecdotes", ancre, slug_discriminant("Voyager 1"))
    assert r1.startswith("ANE-") and r2.startswith("ANE-")
    assert r1 != r2
    assert r1 == ref_evenement("anecdotes", ancre, slug_discriminant("Andromède"))


def test_payload_toutes_les_graines_dans_les_limites_discord():
    """Aucune graine ne doit dépasser 1024 car. par champ (rejet Discord)."""
    for a in ans._graines():
        payload = ans.construire_payload(a, 6, 42)
        for f in payload["fields"]:
            assert len(f["value"]) <= 1024, f"champ trop long : {a['titre']}"
        assert len(payload["description"]) <= 4096


# ── Cycle ────────────────────────────────────────────────────────

def _etat(vues, generes=None):
    return {"donnees_etat": {"vues": vues, "generes": generes or [], "memoire_init": True}}


VUES_INITIALES = [38, 34, 2, 16, 12, 13]   # l'historique réel du bot d'origine

# Les briques notation (réinit/cueillette/hebdo) sont testées dans
# test_anecdotes_notes.py — neutralisées ici pour les cycles classiques.
PATCHES_NOTATION = (
    "sentinelle.modules.anecdotes.anecdotes_notes.reinitialiser_memoire_si_premier_lancement",
    "sentinelle.modules.anecdotes.anecdotes_notes.cueillir_reactions",
    "sentinelle.modules.anecdotes.anecdotes_notes.reappro_hebdo_si_besoin",
)


def test_cycle_envoi_complet():
    with (
        patch(PATCHES_NOTATION[0]), patch(PATCHES_NOTATION[1]), patch(PATCHES_NOTATION[2]),
        patch.object(ans.db, "charger_state", return_value=_etat(VUES_INITIALES)),
        patch.object(ans.db, "sauvegarder_state") as mock_save,
        patch.object(ans.db, "creer_event", return_value=77) as mock_event,
        patch.object(ans.db, "enregistrer_message_discord") as mock_msg,
        patch.object(ans.discord_sender, "send_embed", return_value="999") as mock_send,
    ):
        assert ans.run_anecdotes(dry_run=False) == 1

    assert mock_send.call_args.args[0] == "anecdotes"             # le bon salon
    payload = mock_send.call_args.args[1]
    assert payload["title"] == "✦ ⋆ TRANSMISSION COSMIQUE ⋆ ✦"

    donnees = mock_save.call_args.kwargs["donnees_etat"]
    assert len(donnees["vues"]) == 7                              # 6 vues + 1 nouvelle
    assert donnees["vues"][-1] not in VUES_INITIALES              # une NOUVELLE anecdote
    assert mock_event.call_args.kwargs["categorie"] == "anecdotes"
    assert mock_msg.call_args.args == (77, "anecdote", "999", "anecdotes")


def test_cycle_dry_run_aucun_effet():
    with (
        patch.object(ans.db, "charger_state", return_value=_etat([])),
        patch.object(ans.db, "sauvegarder_state") as mock_save,
        patch.object(ans, "reapprovisionner_si_besoin") as mock_reappro,
        patch.object(ans.discord_sender, "send_embed") as mock_send,
    ):
        assert ans.run_anecdotes(dry_run=True) == 1
    mock_send.assert_not_called()
    mock_save.assert_not_called()
    mock_reappro.assert_not_called()   # ni appel Gemini, ni gravure d'état


def test_cycle_echec_reseau_pas_de_perte():
    with (
        patch(PATCHES_NOTATION[0]), patch(PATCHES_NOTATION[1]), patch(PATCHES_NOTATION[2]),
        patch.object(ans.db, "charger_state", return_value=_etat(VUES_INITIALES)),
        patch.object(ans.db, "sauvegarder_state") as mock_save,
        patch.object(ans.discord_sender, "send_embed", return_value=None),
    ):
        assert ans.run_anecdotes(dry_run=False) == 0
    mock_save.assert_not_called()      # l'anecdote n'est pas marquée vue → retry


def test_cycle_pool_vide_silence():
    with (
        patch(PATCHES_NOTATION[0]), patch(PATCHES_NOTATION[1]), patch(PATCHES_NOTATION[2]),
        patch.object(ans, "toutes_les_anecdotes", return_value=[]),
        patch.object(ans.db, "charger_state", return_value=_etat([])),
        patch.object(ans.discord_sender, "send_embed") as mock_send,
    ):
        assert ans.run_anecdotes(dry_run=False) == 0
    # Aucune TRANSMISSION envoyée (le rapport #logs de cueillette de
    # secours, lui, peut partir — il ne touche jamais #ciel-du-jour).
    assert all(
        c.args[0] != "anecdotes" for c in mock_send.call_args_list
    )


def test_cycle_reappro_en_cours_de_cycle():
    """Le réappro de l'ancien seuil (5/lot 10) est remplacé par l'hebdo
    (7/lot 7, guidé par les notes) — testé dans test_anecdotes_notes.py.
    Ici : la fonction historique reste callable mais n'est plus appelée
    par le cycle (le module notes gère désormais le réappro).
    """
    vues = list(range(38))             # 4 restantes
    with (
        patch(PATCHES_NOTATION[0]), patch(PATCHES_NOTATION[1]), patch(PATCHES_NOTATION[2]),
        patch.object(ans.db, "charger_state", return_value=_etat(vues)),
        patch.object(ans, "generer_lot_gemini") as mock_lot,
        patch.object(ans.db, "sauvegarder_state") as mock_save,
        patch.object(ans.db, "creer_event", return_value=1),
        patch.object(ans.db, "enregistrer_message_discord"),
        patch.object(ans.discord_sender, "send_embed", return_value="1000"),
    ):
        assert ans.run_anecdotes(dry_run=False) == 1

    mock_lot.assert_not_called()       # l'ancien réappro n'est plus déclenché
    donnees = mock_save.call_args.kwargs["donnees_etat"]
    assert donnees["vues"][-1] not in vues      # la nouveauté est partie
    assert donnees["generes"] == []            # pas de réappro ancien style


# ── Mémoire : _sauver_etat doit FUSIONNER (retour 02/10) ────────

def test_sauver_etat_preserve_memoire_init():
    """Retour 02/10 (bug « compteur bloqué à 1/42 » au 2ᵉ jour) :
    _sauver_etat écrasait tout l'état avec {vues, generes} et EFFAÇAIT le
    flag `memoire_init` → chaque cycle 7h reprenait l'état pour un
    PREMIER lancement : RESET TOTAL (vues à 0 + NOTES effacées), compteur
    bloqué à « 1/42 » (La Lune envoyée avec vues=[] ce matin) et risque
    de rediffuser une anecdote déjà vue. La fusion préserve les clés
    inconnues : le flag survit et la mémoire n'est plus réinitialisée."""
    db.sauvegarder_state(
        module=ans.ETAT_MODULE,
        donnees_etat={"vues": [2], "generes": [], "memoire_init": True},
    )
    ans._sauver_etat([2, 24], generes=[])
    etat = db.charger_state(ans.ETAT_MODULE)["donnees_etat"]
    assert etat["vues"] == [2, 24]
    assert etat["memoire_init"] is True          # ← le flag SURVIT
    # La mémoire n'est plus réinitialisée au cycle suivant
    assert nts_mod.reinitialiser_memoire_si_premier_lancement() is False
