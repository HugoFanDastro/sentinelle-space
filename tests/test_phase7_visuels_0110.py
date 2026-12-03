"""
Sentinelle Spatiale · Phase 7 — visuels et crescendo (retours du jour J)

7.1  champ ♻️ Réutilisation « B1067 · vol 15 » (booster LL2 + n° de vol)
7.2  images : photo LL2 en GRANDE image, écusson patch en vignette,
     infographic en grand au T-15min ; actus : image NASA du 1ᵉʳ article
7.3  crescendo de couleur : 7j couleur catégorie → 1j ORANGE → T-15 ROUGE
"""

from sentinelle.core.embed_builder import COULEUR_1J, COULEUR_IMMINENTE


# ── 7.1 + 7.2 : données LL2 detailed ─────────────────────────────

def _launch_detailed() -> dict:
    """Entrée LL2 2.2.0 mode=detailed (structure réelle sondée sur l'API)."""
    return {
        "id": "ll2-phase7-test",
        "name": "Falcon 9 Block 5 | TEST PHASE 7",
        "net": "2026-10-05T14:32:00Z",
        "net_precision": {"abbrev": "MIN", "name": "Minute"},
        "window_start": "2026-10-05T14:15:00Z",
        "window_end": "2026-10-05T15:30:00Z",
        "status": {"abbrev": "Go", "name": "Go for Launch"},
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {
            "configuration": {"full_name": "Falcon 9 Block 5"},
            "launcher_stage": [
                {
                    "type": "Core",
                    "launcher": {
                        "serial_number": "B1067",
                        "flights": 15,
                        "flight_proven": True,
                    },
                }
            ],
        },
        "mission": {"name": "TEST PHASE 7", "type": "Planetary Science"},
        "pad": {"name": "LC-39A", "location": {"name": "Cape Canaveral, FL, USA"}},
        "image": {"image_url": "https://img.example/photo.jpg"},
        "infographic": {"image_url": "https://img.example/infographic.png"},
        "patch": [{"image_url": "https://img.example/patch.png"}],
    }


def test_booster_reuse_serial_et_numero_de_vol():
    """♻️ « B1067 · vol 15 » — le champ existe dans launch_embed depuis
    longtemps mais n'était JAMAIS alimenté (ROADMAP 7.1)."""
    from sentinelle.modules.lancements.launch_service import normaliser

    l = normaliser(_launch_detailed())
    assert l["booster_reuse"] == "B1067 · vol 15"


def test_booster_absent_si_serial_inconnu():
    """LL2 ne connaît pas le serial → champ absent (pas de « vol None »)."""
    from sentinelle.modules.lancements.launch_service import normaliser

    brut = _launch_detailed()
    brut["rocket"]["launcher_stage"][0]["launcher"]["serial_number"] = None
    l = normaliser(brut)
    assert l["booster_reuse"] is None


def test_booster_core_uniquement_pas_les_strap_on():
    """Falcon Heavy : 3 stages dont 2 « Strap-On Booster » — seul le Core
    porte le champ ♻️ (sinon le premier Strap-On gagnerait la boucle)."""
    from sentinelle.modules.lancements.launch_service import normaliser

    brut = _launch_detailed()
    brut["rocket"]["launcher_stage"] = [
        {"type": "Strap-On Booster", "launcher": {"serial_number": "BXXXX", "flights": 2}},
        {"type": "Core", "launcher": {"serial_number": "B1053", "flights": 4}},
    ]
    l = normaliser(brut)
    assert l["booster_reuse"] == "B1053 · vol 4"


def test_images_objet_ll2_deviennent_des_urls():
    """LL2 2.2.0 detailed renvoie image/infographic en objets et patch en
    liste — normaliser les aplatit en URLs (mode list : strings, ça marche
    aussi)."""
    from sentinelle.modules.lancements.launch_service import normaliser

    l = normaliser(_launch_detailed())
    assert l["image"] == "https://img.example/photo.jpg"
    assert l["infographic"] == "https://img.example/infographic.png"
    assert l["patch"] == "https://img.example/patch.png"


def test_image_grande_et_ecusson_vignette():
    """La photo passe en GRANDE image (elle n'était qu'une vignette de
    80 px) et l'écusson prend la vignette."""
    from sentinelle.modules.lancements.launch_service import (
        construire_embed,
        normaliser,
    )

    d = construire_embed(normaliser(_launch_detailed()))
    assert d["image"]["url"] == "https://img.example/photo.jpg"
    assert d["thumbnail"]["url"] == "https://img.example/patch.png"


def test_t15_infographic_en_grande_image():
    """Au T-15min, l'infographic (schéma de mission) remplace la photo :
    le meilleur visuel « c'est maintenant »."""
    from sentinelle.modules.lancements.launch_service import (
        construire_embed,
        normaliser,
    )

    d = construire_embed(normaliser(_launch_detailed()), palier="T-15min")
    assert d["image"]["url"] == "https://img.example/infographic.png"


def test_sans_patch_grande_image_seule_sans_vignette():
    """Pas d'écusson → pas de vignette (la photo reste en grand)."""
    from sentinelle.modules.lancements.launch_service import (
        construire_embed,
        normaliser,
    )

    brut = _launch_detailed()
    brut["patch"] = None
    d = construire_embed(normaliser(brut))
    assert "thumbnail" not in d
    assert d["image"]["url"] == "https://img.example/photo.jpg"


def test_fallback_mode_list_images_strings():
    """Mode list (sans mode=detailed) : les images restent des strings →
    normaliser les accepte telles quelles (robustesse)."""
    from sentinelle.modules.lancements.launch_service import normaliser

    brut = _launch_detailed()
    brut["image"] = "https://img.example/photo.jpg"
    brut["infographic"] = None
    brut["patch"] = None
    l = normaliser(brut)
    assert l["image"] == "https://img.example/photo.jpg"
    assert l["infographic"] is None and l["patch"] is None


# ── 7.3 : crescendo de couleur ───────────────────────────────────

def test_crescendo_lancements_7j_categorie_1j_orange_t15_rouge():
    """Aligné sur la décision du 09/10 (commit 27c6dd5, retours 08/10
    « SDA Tranche 1 en orange au lieu du noir SpaceX ») : le palier 1j
    des lancements NE passe PLUS orange — il garde la couleur opérateur
    (spacex → noir 0x000000). Seul le T-15min reste rouge (imminent).
    (Ce test a incidemment révélé le bug de sérialisation Colour(0)
    du 13/10 : avant fix, `d1['color']` partait absent du payload.)

    historique : ce test attendait COULEUR_1J pour le 1j (l'état de la
    phase 7.3 du 01/10). La décision du 09/10 a supprimé le crescendo
    orange POUR LES LANCEMENTS uniquement — éclipses/transits/météores
    le gardent (non régressé plus bas)."""
    from sentinelle.modules.lancements.launch_service import (
        construire_embed,
        normaliser,
    )

    l = normaliser(_launch_detailed())
    d7 = construire_embed(l, palier="7j")
    assert d7["color"] not in (COULEUR_1J, COULEUR_IMMINENTE)   # catégorie
    d1 = construire_embed(l, palier="1j")
    assert d1["color"] == 0x000000                              # noir SpaceX (fix 09/10)
    assert "🚨 SIGNAL IMMINENT" not in d1["description"]         # pas urgence
    d15 = construire_embed(l, palier="T-15min")
    assert d15["color"] == COULEUR_IMMINENTE                    # rouge urgence


def test_crescendo_eclipses_et_transits_1j_orange():
    """Éclipses et transits stations : le 1j passe orange (leur dernier
    palier reste rouge via imminent)."""
    from sentinelle.modules.eclipses import eclipse_service as es
    from sentinelle.modules.transits import transits_service as ts

    fiche_e = {
        "type_eclipse": "totale", "pic_utc": "2027-08-02T18:46:00+00:00",
        "couvertures": [("Saint-Jean-de-Braye", 0)], "horaires_par_lieu": {},
        "zones": ["Arctique"], "sous_categorie": "soleil",
    }
    d = es.construire_embed(fiche_e, palier="1j", ref_id="TST-ECL")
    assert d["color"] == COULEUR_1J

    fiche_t = {
        "station": "ISS", "code": "ISS", "sub": "iss", "cible": "soleil",
        "lieu": "site_alpha", "pic_utc": "2026-10-15T12:30:00+00:00",
        "duree_s": 0.8, "sep_deg": 0.05, "altitude_deg": 34.0,
        "distance_km": 510.0, "bande_km": 3.6,
        "spot": {"lat": 43.4867, "lon": 4.0204},
        "distances_bande": {}, "ref_id": "TST-TRA",
    }
    d2 = ts.construire_embed(fiche_t, palier="1j")
    assert d2["color"] == COULEUR_1J


def test_annonce_matin_meteores_garde_la_couleur_categorie():
    """Demande 16/11 : l'unique annonce des météores part le matin et
    n'est pas une urgence — plus d'orange J-7 ni de rouge J-1."""
    from datetime import datetime, timezone

    from sentinelle.modules.meteores import meteores_service as ms

    fiche = ms.construire_fiche(
        ms.ESSAIMS[7], datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    )
    d = ms.construire_embed(fiche, palier="matin")
    assert d["color"] not in (COULEUR_1J, COULEUR_IMMINENTE)
    assert "SIGNAL IMMINENT" not in d["description"]


def test_annonces_initiales_restant_couleur_categorie():
    """Les messages hors chaîne (annonce initiale, résultat) ne changent
    pas de couleur — le crescendo ne s'applique qu'aux paliers."""
    from sentinelle.modules.lancements.launch_service import (
        construire_embed,
        normaliser,
    )

    d = construire_embed(normaliser(_launch_detailed()))   # palier None
    assert d["color"] not in (COULEUR_1J, COULEUR_IMMINENTE)


# ── 7.2 : image dans le journal spatial (actus) ──────────────────

def test_rss_extraction_image_enclosure():
    """L'extracteur RSS capte media:content / enclosure (NASA fournit
    une photo par news) — phase 7.2 « rendre les messages moins tristes »."""
    from sentinelle.modules.actus.actus_service import _extraire_titres

    rss = """<rss><channel>
    <item><title>Artemis avance</title><guid>g1</guid>
      <link>https://www.nasa.gov/a</link>
      <enclosure url="https://img.nasa.gov/photo.jpg" type="image/jpeg"/>
    </item>
    <item><title>BepiColombo freine</title><guid>g2</guid>
      <link>https://www.esa.int/b</link>
      <media:content url="https://img.esa.int/b.jpg" medium="image"/>
    </item>
    <item><title>Sans image</title><guid>g3</guid></item>
    </channel></rss>"""
    items = _extraire_titres(rss)
    assert items[0]["image"] == "https://img.nasa.gov/photo.jpg"
    assert items[1]["image"] == "https://img.esa.int/b.jpg"
    assert items[2]["image"] == ""
