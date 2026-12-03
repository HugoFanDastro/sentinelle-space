"""
Tests du pool d'anecdotes PROPRE au serveur communautaire (05/11/2026).

Décision : les 42 anecdotes existantes sont copiées dans un état séparé, et
le pool public ne touche JAMAIS Gemini ni la mémoire du privé.
"""

import json
from unittest.mock import AsyncMock

import pytest

from sentinelle.core import database as db
from sentinelle.core import public_style
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.modules import anecdotes_public as ap

URL = "https://discord.com/api/webhooks/1/faux"
M90 = "M90 / NGC 4569 / ARP 76 - La galaxie qui saigne"
POOL = [
    {"titre": "A", "texte": "Texte A"},
    {"titre": "B", "texte": "Texte B"},
    {"titre": "C", "texte": "Texte C"},
]


@pytest.fixture
def public_actif(monkeypatch):
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: URL)
    monkeypatch.setattr(ap, "toutes_les_anecdotes", lambda: list(POOL))
    envoi = AsyncMock(return_value="888")
    monkeypatch.setattr(discord_sender, "send_embed", envoi)
    return envoi


def test_premier_passage_copie_le_pool_et_envoie(public_actif):
    assert ap.run_anecdotes_public() == 1

    public_actif.assert_awaited_once()
    assert public_actif.await_args.kwargs["public"] is True
    etat = db.charger_state(ap.ETAT_MODULE)["donnees_etat"]
    assert len(etat["pool"]) == 3
    assert etat["vues"] == [0]
    assert etat["derniere_semaine"] == ap.semaine_cle()


def test_un_seul_envoi_par_semaine(public_actif):
    """Décision 05/11 : UNE anecdote par semaine sur le public (lundi 7h),
    même si le module est relancé plusieurs fois dans la semaine."""
    ap.run_anecdotes_public()
    ap.run_anecdotes_public()

    assert public_actif.await_count == 1


def test_semaine_suivante_envoie_a_nouveau(public_actif, monkeypatch):
    """Le verrou est HEBDOMADAIRE, pas définitif : la semaine d'après,
    une nouvelle transmission part."""
    semaines = iter(["2026-W44", "2026-W45"])
    monkeypatch.setattr(ap, "semaine_cle", lambda: next(semaines))

    assert ap.run_anecdotes_public() == 1
    assert ap.run_anecdotes_public() == 1


def test_pool_epuise_rotation_sans_gemini(public_actif, monkeypatch):
    """Après les 3 anecdotes, on repart de zéro — aucune génération."""
    # Une semaine différente à chaque appel : le verrou hebdomadaire ne
    # doit pas masquer la rotation du pool.
    semaines = iter(["2026-W44", "2026-W45", "2026-W46", "2026-W47"])
    monkeypatch.setattr(ap, "semaine_cle", lambda: next(semaines))
    for _ in range(4):
        ap.run_anecdotes_public()

    etat = db.charger_state(ap.ETAT_MODULE)["donnees_etat"]
    assert etat["vues"] == [0]          # rotation : 4ᵉ envoi = index 0
    assert len(etat["pool"]) == 3       # le pool n'a PAS grandi


def test_sans_webhook_rien_ne_part(monkeypatch):
    monkeypatch.setattr(config, "get_webhook_public", lambda nom: None)
    envoi = AsyncMock()
    monkeypatch.setattr(discord_sender, "send_embed", envoi)

    assert ap.run_anecdotes_public() == 0
    envoi.assert_not_awaited()


def test_dry_run_n_ecrit_rien(public_actif):
    assert ap.run_anecdotes_public(dry_run=True) == 0
    public_actif.assert_not_awaited()
    assert db.charger_state(ap.ETAT_MODULE) is None


def test_anecdote_publique_a_la_signature_radar(public_actif):
    """La transmission hebdomadaire quitte le gabarit privé : carte
    « Histoire du ciel », pied Radar Celeste et même pseudo de webhook."""
    assert ap.run_anecdotes_public() == 1

    payload = public_actif.await_args.args[1]
    anecdote = config.EMOJIS_PUBLICS["anecdotes"]
    assert payload["author"]["name"] == "📖 HISTOIRE DU CIEL"
    assert payload["title"].startswith("🌠 A")
    assert payload["description"].startswith(anecdote)
    assert "**UNE HISTOIRE VRAIE, QUELQUE PART DANS L'UNIVERS.**" in payload[
        "description"
    ]
    assert payload["footer"]["text"].startswith("RADAR CELESTE")
    assert "SENTINELLE" not in json.dumps(payload, ensure_ascii=False).upper()
    assert public_actif.await_args.kwargs["username"] == "RADAR CELESTE"
    # A n'a aucune association : aucune image de catégorie ne doit venir
    # combler le vide (demande 16/11).
    assert "image" not in payload


def test_anecdote_sans_image_associee_n_a_pas_d_image():
    """Le repli `photo_categorie("anecdotes")` est interdit : sans image
    dédiée, la carte ne porte aucun visuel (demande 16/11)."""
    payload = public_style.anecdote_embed("Inconnue", "Un texte.", 1, 42, "ANE-X")

    assert "image" not in payload
    assert "thumbnail" not in payload


def test_anecdote_avec_image_associee_garde_son_illustration():
    url = "https://exemple.test/m90.jpg"
    payload = public_style.anecdote_embed(
        M90, "Un texte.", 1, 42, "ANE-X", image_url=url
    )

    assert payload["image"] == {"url": url}


def test_anecdote_avec_image_affiche_un_credit_discret():
    payload = public_style.anecdote_embed(
        M90,
        "Un texte.",
        1,
        42,
        "ANE-X",
        image_url="https://exemple.test/m90.jpg",
        image_credit="Judy Schmidt / PHANGS-HST · CC BY 2.0",
    )

    assert payload["description"].endswith(
        "\n-# Image : Judy Schmidt / PHANGS-HST · CC BY 2.0"
    )


def test_anecdote_sourcee_affiche_sa_source():
    source = {
        "source_id": "nasa_parker",
        "titre": "Parker Solar Probe Primed for Next Close Solar Approach",
        "organisme": "NASA",
        "url": "https://science.nasa.gov/blogs/parker-solar-probe/",
        "consulte_le": "2026-11-30",
        "extrait": "Parker Solar Probe reached 430,000 miles per hour.",
        "localisateur": "blog NASA",
        "qualification": "record instrumental",
    }
    payload = public_style.anecdote_embed(
        "Parker", "Un texte.", 1, 42, "ANE-X", source=source
    )
    assert "Source :" in payload["description"]
    assert "NASA" in payload["description"]
    assert source["url"] in payload["description"]


def test_m90_utilise_l_image_de_la_bdd_pas_une_photo_generique(public_actif, monkeypatch):
    """La capture du 16/11 montrait un amas stellaire sans rapport avec
    M90 : l'image doit désormais venir de l'association M90 elle-même."""
    monkeypatch.setattr(
        ap, "toutes_les_anecdotes", lambda: [{"titre": M90, "texte": "La galaxie..."}]
    )

    assert ap.run_anecdotes_public() == 1

    image = db.get_anecdote_image(M90)
    payload = public_actif.await_args.args[1]
    assert image is not None
    assert payload["image"]["url"] == image["image_url"]
    assert "Messier_90" in payload["image"]["url"]
    assert payload["image"]["url"] not in public_style.PHOTOS_CATEGORIES["anecdotes"]
    assert image["credit"] == "Judy Schmidt / PHANGS-HST · CC BY 2.0"
    assert payload["description"].endswith(
        "\n-# Image : Judy Schmidt / PHANGS-HST · CC BY 2.0"
    )


def test_les_trois_sujets_sans_visuel_fiable_restent_sans_image():
    """S5-HVS1, le scintillement et le couvercle de puits n'ont pas
    d'image réellement associée : la table doit les laisser vides plutôt
    que de forcer un visuel approximatif."""
    for titre in (
        "L'étoile la plus rapide",
        "Scintillement",
        "Le couvercle de plaque d'égout",
    ):
        assert db.get_anecdote_image(titre) is None
