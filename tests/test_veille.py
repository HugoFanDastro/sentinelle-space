"""
Sentinelle Spatiale · Tests module VEILLE (battement de cœur, 01/10)

Demande utilisateur : « je veux pouvoir voir tout seul que tout va bien ».
Le battement quotidien dans #logs doit :
  - prouver que le bot tourne (signal POSITIF quotidien) ;
  - passer orange + détailler TOUT dysfonctionnement silencieux
    (module en retard, échecs en cours, alerte « envoyée » sans trace Discord) ;
  - ne JAMAIS partir vers un salon public (webhook « logs » toujours).

+ fix superviseur du 01/10 : un PLANTAGE alerte DÈS LE PREMIER (un crash
n'est pas un réseau capricieux — le KeyError transits du 30/09 15h00 n'a
jamais été visible dans #logs).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from sentinelle.core import database as db
from sentinelle.core import superviseur as sup
from sentinelle.modules.veille import veille_service as vs

NOW = datetime(2026, 10, 1, 18, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _heartbeat_sauvegarde_frais_par_defaut(tmp_path, monkeypatch):
    """Les tests ne dépendent pas du fichier heartbeat réel du poste.

    Sans ce heartbeat, tout battement serait orange (rapatriement absent) :
    les tests historiques du vert/du titre ne doivent pas dépendre de l'état
    du PC qui exécute pytest.
    """
    hb = tmp_path / ".backup_pull_heartbeat"
    hb.write_text((NOW - timedelta(hours=2)).isoformat(), encoding="utf-8")
    monkeypatch.setattr(vs, "CHEMIN_HEARTBEAT_SAUVEGARDE", hb)
    # Le battement doit être testable sans le .env réel du poste.
    monkeypatch.setitem(
        vs.config.WEBHOOKS, "logs",
        "https://discord.com/api/webhooks/000/veille-fictive",
    )


def _etat_supervision(executions: dict, echecs: dict | None = None) -> None:
    """Grave un état « _supervision » artificiel en BDD jetable."""
    db.sauvegarder_state(
        module=sup.ETAT_MODULE,
        dernier_id_traite=NOW.isoformat(),
        donnees_etat={"executions": executions, "echecs_consecutifs": echecs or {}},
    )


# ── collecter_etat_sante ─────────────────────────────────────────

def test_sante_modules_a_l_heure_et_en_retard():
    """Modules dans les temps vs en retard (limite = intervalle cron × 2)."""
    crons = {
        "lancements": {"frequency": "*/10 * * * *", "enabled": True},
        "apod": {"frequency": "0 21 * * *", "enabled": True},
        "fantome": {"frequency": "0 8 * * *", "enabled": False},  # ignoré
    }
    _etat_supervision({
        "lancements": {"ts": (NOW - timedelta(minutes=5)).isoformat(), "issue": "ok"},
        "apod": {"ts": (NOW - timedelta(days=3)).isoformat(), "issue": "ok"},  # 3 j > 48 h
    })
    with patch.object(vs.config, "SCHEDULER_CONFIG", crons):
        sante = vs.collecter_etat_sante(NOW)
    noms = {m[0] for m in sante["modules"]}
    assert noms == {"lancements", "apod"}           # désactivé exclu
    par_nom = {m[0]: m for m in sante["modules"]}
    assert par_nom["lancements"][2] is False        # à l'heure
    assert par_nom["apod"][2] is True               # EN RETARD (3 j)
    assert par_nom["apod"][3] == "ok"


def test_sante_module_jamais_vu_est_en_retard():
    crons = {"apod": {"frequency": "0 21 * * *", "enabled": True}}
    _etat_supervision({})
    with patch.object(vs.config, "SCHEDULER_CONFIG", crons):
        sante = vs.collecter_etat_sante(NOW)
    assert sante["modules"][0][1] is None and sante["modules"][0][2] is True


def test_sante_echeances_et_incoherences():
    """Échéances ≤ 7 j listées ; palier « envoyé » sans trace = incohérence."""
    crons = {"apod": {"frequency": "0 21 * * *", "enabled": True}}
    _etat_supervision({"apod": {"ts": NOW.isoformat(), "issue": "ok"}})
    with patch.object(vs.config, "SCHEDULER_CONFIG", crons):
        ev = db.creer_event(
            categorie="eclipses", titre="ÉCLIPSE TOTALE — test", sous_categorie="soleil",
            description=None, date_evenement=(NOW + timedelta(days=30)).isoformat(),
            statut="a_venir", donnees_brutes={}, source="calcul",
            external_id="calcul-solaire-test-veille",
        )
    db.creer_paliers_multiples(ev, [
        ("7j", (NOW + timedelta(days=2)).isoformat()),        # dans l'horizon
        ("1an", (NOW + timedelta(days=200)).isoformat()),     # hors horizon
    ])
    # palier « envoyé » SANS trace Discord (autre event)
    ev2 = db.creer_event(
        categorie="cometes", titre="Comète X — périhélie", sous_categorie="comete",
        description=None, date_evenement=(NOW + timedelta(days=1)).isoformat(),
        statut="a_venir", donnees_brutes={}, source="calcul",
        external_id="calcul-comete-test-veille",
    )
    db.creer_paliers_multiples(ev2, [("1j", NOW.isoformat())])
    conn = db.get_connection()
    conn.execute(
        "UPDATE alert_schedule SET envoye = 1, date_envoi_reel = ? WHERE event_id = ?",
        (NOW.isoformat(), ev2),
    )
    conn.commit()
    conn.close()

    with patch.object(vs.config, "SCHEDULER_CONFIG", crons):
        sante = vs.collecter_etat_sante(NOW)
    assert len(sante["echeances"]) == 1                       # seul le 7j
    assert sante["echeances"][0][3] == "7j"
    assert sante["incoherences"] == [("cometes", "Comète X — périhélie", "1j")]


# ── construire_embed_battement ───────────────────────────────────

def _sante(modules=None, **kwargs):
    base = {
        "modules": modules or [],
        "echecs": {}, "echeances": [], "incoherences": [], "mode_test": False,
    }
    base.update(kwargs)
    return base


def test_embed_vert_quand_tout_va_bien():
    modules = [("apod", NOW - timedelta(hours=12), False, "ok")]
    embed = vs.construire_embed_battement(_sante(modules), NOW)
    assert embed["color"] == 0x2ECC71                          # vert
    assert embed["title"].startswith("💓")
    assert "MODE TEST" not in [f["name"] for f in embed["fields"]]


def test_embed_orange_avec_details_des_anomalies():
    modules = [
        ("apod", NOW - timedelta(days=3), True, "ok"),
        ("transits", NOW - timedelta(minutes=20), False, "ok"),
    ]
    embed = vs.construire_embed_battement(
        _sante(
            modules,
            echecs={"apod": 2},
            incoherences=[("cometes", "Comète X — périhélie", "1j")],
            mode_test=True,
        ),
        NOW,
    )
    assert embed["color"] == 0xE67E22                          # orange
    assert "anomalies" in embed["title"]
    noms = [f["name"] for f in embed["fields"]]
    assert any("Modules en retard" in n for n in noms)
    assert any("Échecs en cours" in n for n in noms)
    assert any("sans trace Discord" in n for n in noms)
    assert any("Mode" in n for n in noms)   # champ 🧪 Mode (valeur « MODE TEST … »)
    champ_retards = next(f for f in embed["fields"] if "Modules en retard" in f["name"])
    assert "`apod`" in champ_retards["value"]


def test_echeances_avec_date_et_heure_paris():
    """Retour 01/10 : « Prochaines alertes » affichait l'heure UTC SANS la
    date — désormais date complète en heure de Paris, avec auj./dem."""
    echeances = [
        ((NOW + timedelta(minutes=150)).isoformat(), "lancements", "Falcon 9 | Crew-13", "T-15min"),
        ((NOW + timedelta(days=1)).isoformat(), "lancements", "Falcon Heavy | NROL-97", "T-15min"),
        ((NOW + timedelta(days=3, hours=4, minutes=30)).isoformat(), "transits", "Transit ISS", "1j"),
    ]
    embed = vs.construire_embed_battement(
        _sante(modules=[("apod", NOW - timedelta(hours=1), False, "ok")],
               echeances=echeances),
        NOW,
    )
    champ = next(f for f in embed["fields"] if "Prochaines alertes" in f["name"])
    assert "heure de Paris" in champ["name"]
    txt = champ["value"]
    assert "auj. 22h30" in txt            # 20:30 UTC → 22h30 Paris même jour
    assert "dem. 20h00" in txt            # 18:00 UTC → 20h00 Paris lendemain
    assert "lun. 05/10 00h30" in txt      # 22:30 UTC → 00h30 Paris le lendemain
    assert "14:55 UTC" not in txt         # plus d'UTC brute sans date


def test_embed_none_si_aucun_module():
    assert vs.construire_embed_battement(_sante(), NOW) is None


# ── Rapatriement local (heartbeat) ───────────────────────────────

def test_heartbeat_sauvegarde_fraiche(tmp_path, monkeypatch):
    """Le script Windows écrit l'heure APRÈS un scp réussi : 2 h = sain."""
    hb = tmp_path / ".backup_pull_heartbeat"
    hb.write_text((NOW - timedelta(hours=2)).isoformat(), encoding="utf-8")
    monkeypatch.setattr(vs, "CHEMIN_HEARTBEAT_SAUVEGARDE", hb)

    etat = vs.collecter_etat_sauvegardes(NOW)

    assert etat["absent"] is False
    assert etat["en_retard"] is False
    assert etat["age"] == timedelta(hours=2)


def test_heartbeat_sauvegarde_perimee(tmp_path, monkeypatch):
    """Retour 16/11 : le rapatriement PC était arrêté depuis 10 jours."""
    hb = tmp_path / ".backup_pull_heartbeat"
    hb.write_text((NOW - timedelta(days=10)).isoformat(), encoding="utf-8")
    monkeypatch.setattr(vs, "CHEMIN_HEARTBEAT_SAUVEGARDE", hb)

    etat = vs.collecter_etat_sauvegardes(NOW)

    assert etat["absent"] is False
    assert etat["en_retard"] is True
    assert etat["age"] == timedelta(days=10)


def test_heartbeat_sauvegarde_absente(tmp_path, monkeypatch):
    monkeypatch.setattr(vs, "CHEMIN_HEARTBEAT_SAUVEGARDE", tmp_path / "absent")

    etat = vs.collecter_etat_sauvegardes(NOW)

    assert etat["absent"] is True
    assert etat["en_retard"] is True
    assert etat["dernier"] is None


def test_embed_orange_si_rapatriement_pc_perime():
    modules = [("apod", NOW - timedelta(hours=12), False, "ok")]
    sante = _sante(
        modules,
        sauvegardes={
            "absent": False,
            "en_retard": True,
            "age": timedelta(days=10),
            "dernier": NOW - timedelta(days=10),
        },
    )

    embed = vs.construire_embed_battement(sante, NOW)

    assert embed["color"] == 0xE67E22
    champ = next(f for f in embed["fields"] if "Sauvegarde locale" in f["name"])
    assert "10 j" in champ["value"]
    assert "30 h" in champ["value"]
    assert "Sentinelle - rapatriement BDD" in champ["value"]


def test_embed_orange_si_heartbeat_absent():
    modules = [("apod", NOW - timedelta(hours=12), False, "ok")]
    sante = _sante(
        modules,
        sauvegardes={
            "absent": True,
            "en_retard": True,
            "age": None,
            "dernier": None,
        },
    )

    embed = vs.construire_embed_battement(sante, NOW)

    assert embed["color"] == 0xE67E22
    champ = next(f for f in embed["fields"] if "Sauvegarde locale" in f["name"])
    assert "Aucun heartbeat" in champ["value"]
    assert "rapatrier_sauvegardes.sh" in champ["value"]


def test_embed_vert_avec_rapatriement_pc_frais():
    modules = [("apod", NOW - timedelta(hours=12), False, "ok")]
    sante = _sante(
        modules,
        sauvegardes={
            "absent": False,
            "en_retard": False,
            "age": timedelta(hours=2),
            "dernier": NOW - timedelta(hours=2),
        },
    )

    embed = vs.construire_embed_battement(sante, NOW)

    assert embed["color"] == 0x2ECC71
    champ = next(f for f in embed["fields"] if "Sauvegarde locale" in f["name"])
    assert "✅" in champ["value"]
    assert "2 h" in champ["value"]


def test_veille_ne_se_signale_jamais_lui_meme_en_retard():
    """Artéfact du 1ᵉʳ battement (01/10 16h17) : « veille — jamais vu »
    + « Modules en retard : veille ». La note « ok » du cycle n'est gravée
    qu'APRÈS la collecte : le battement doit s'auto-exclure du retard.
    """
    crons = {
        "apod": {"frequency": "0 21 * * *", "enabled": True},
        "veille": {"frequency": "0 20 * * *", "enabled": True},
    }
    _etat_supervision({"apod": {"ts": NOW.isoformat(), "issue": "ok"}})
    with patch.object(vs.config, "SCHEDULER_CONFIG", crons):
        sante = vs.collecter_etat_sante(NOW)
    par_nom = {m[0]: m for m in sante["modules"]}
    assert par_nom["veille"][2] is False               # JAMAIS en retard
    assert par_nom["veille"][3] == "ce battement"
    embed = vs.construire_embed_battement(sante, NOW)
    assert embed["color"] == 0x2ECC71                  # vert, pas orange
    assert not any("Modules en retard" in f["name"] for f in embed["fields"])
    champ = next(f for f in embed["fields"] if f["name"].startswith("🛰️"))
    assert "(ce battement)" in champ["value"]


# ── run_veille ───────────────────────────────────────────────────

def _configure_une_sante_saine():
    crons = {"apod": {"frequency": "0 21 * * *", "enabled": True}}
    _etat_supervision({"apod": {"ts": NOW.isoformat(), "issue": "ok"}})
    return patch.object(vs.config, "SCHEDULER_CONFIG", crons)


def _horloge_figee(quand: datetime = NOW):
    """Fige l'heure LUE par run_veille() — elle appelle datetime.now() réel.

    Les deux tests de cycle ci-dessous lisaient l'heure VRAIE alors que la
    note de supervision est datée du 01/10 18h00 (NOW) : le module passait
    pour « en retard » dès que le décalage dépassait 2 × le cron, et le
    titre virait à l'orange. Le test devenait VERT puis ROUGE tout seul au
    fil des jours (bombe à retardement) : on fige l'horloge du module.
    """
    class _DatetimeFige(datetime):
        @classmethod
        def now(cls, tz=None):
            return quand.astimezone(tz) if tz is not None else quand.replace(tzinfo=None)

    return patch.object(vs, "datetime", _DatetimeFige)


def test_etiquettes_lisibles_jamais_vu_et_dry_run():
    """[jamais_vu] faisait penser à une panne : l'embed doit dire
    « 1ᵉʳ cycle attendu » (cron quotidien pas encore repassé = normal)."""
    modules = [
        ("actus", NOW - timedelta(hours=14), False, "jamais_vu"),
        ("apod", NOW - timedelta(hours=13), False, "dry_run"),
    ]
    embed = vs.construire_embed_battement(_sante(modules), NOW)
    champ = next(f for f in embed["fields"] if f["name"].startswith("🛰️"))
    assert "(1ᵉʳ cycle attendu)" in champ["value"]
    assert "(dry-run)" in champ["value"]
    assert "jamais_vu" not in champ["value"]           # plus de tag brut


def test_sante_note_absente_devient_jamais_vu():
    """Le badge « 1ᵉʳ cycle attendu » était inatteignable : un module sans
    AUCUNE note de supervision tombait sur issue « ? » → « jamais vu [?] »
    (battement 21h28 du jour J : 14 modules en [?]). Désormais l'absence
    de note EST « jamais_vu » — « 1ᵉʳ cycle attendu », pas une panne."""
    crons = {"apod": {"frequency": "0 21 * * *", "enabled": True}}
    _etat_supervision({})
    with patch.object(vs.config, "SCHEDULER_CONFIG", crons):
        sante = vs.collecter_etat_sante(NOW)
    assert sante["modules"][0][3] == "jamais_vu"


def test_collecter_etat_ponts_swpc_et_public():
    """Le diagnostic /sante doit lire le pont SWPC et les deux curseurs
    publics sans aucun appel réseau."""
    from sentinelle.modules.diffusion_publique import semaine_cle

    db.sauvegarder_state(
        module=vs.ETAT_SWPC_ALERTES,
        dernier_id_traite=NOW.isoformat(),
        donnees_etat={
            "amorce": True,
            "vus": ["swpc-TIIA-42", "swpc-K05W-43"],
            "dernier_fetch": (NOW - timedelta(minutes=2)).isoformat(),
            "alertes_dernier_fetch": 2,
        },
    )
    event_swpc = db.creer_event(
        categorie="aurores", titre="TYPE II — test", description=None,
        date_evenement=NOW.isoformat(), statut="termine",
        donnees_brutes={}, source="swpc", external_id="swpc-TIIA-42",
    )
    db.enregistrer_message_discord(event_swpc, "alerte", "m-swpc", "aurores")

    db.sauvegarder_state(
        module=vs.ETAT_DIFFUSION_TEMP_REEL,
        dernier_id_traite="1",
        donnees_etat={"dernier_id": 1},
    )
    event_public = db.creer_event(
        categorie="eclipses", titre="Éclipse publique — test", description=None,
        date_evenement=NOW.isoformat(), statut="prevu",
        donnees_brutes={}, source="test", external_id="public-test",
    )
    db.enregistrer_message_discord(
        event_public, "1j", "m-public", "public:alertes"
    )
    db.sauvegarder_state(
        module=vs.ETAT_DIFFUSION_PUBLIQUE,
        dernier_id_traite=semaine_cle(NOW),
        donnees_etat={"semaine": semaine_cle(NOW)},
    )

    with patch.object(
        vs.config, "WEBHOOKS_PUBLIC",
        {"recap": "https://example.test/recap",
         "alertes": "https://example.test/alertes"},
    ):
        ponts = vs.collecter_etat_ponts(NOW)

    assert ponts["swpc"]["dernier_fetch"] == NOW - timedelta(minutes=2)
    assert ponts["swpc"]["en_retard"] is False
    assert ponts["swpc"]["alertes_vues"] == 2
    assert ponts["swpc"]["dernier_message"]["titre"] == "TYPE II — test"
    assert ponts["public"]["dernier_id"] == db.dernier_message_id()
    assert ponts["public"]["dernier_message"]["salon"] == "alertes"
    assert ponts["public"]["digest_traite"] is True
    assert ponts["public"]["digest_semaine"] == semaine_cle(NOW)


def test_footer_battement_lisible_sans_cron_brut():
    """Depuis le 19/11, le footer ne doit plus afficher 20h : la veille
    tourne à 10h et 22h Paris. Il est dérivé de la fréquence réelle."""
    modules = [("apod", NOW, False, "ok")]
    embed = vs.construire_embed_battement(_sante(modules), NOW)
    footer = embed["footer"]["text"]
    assert "10h00" in footer
    assert "22h00" in footer
    assert "20h00" not in footer
    assert "*" not in footer


def test_run_veille_dry_run_nenvoie_rien():
    with _configure_une_sante_saine(), _horloge_figee():
        assert vs.run_veille(dry_run=True) == 1                # payload construit


def test_run_veille_poste_dans_logs():
    appels = []

    class _Resp:
        status_code = 200

    def _post(url, json=None, timeout=None):
        appels.append((url, json))
        return _Resp()

    with _configure_une_sante_saine(), _horloge_figee(), \
         patch("requests.post", side_effect=_post):
        assert vs.run_veille(dry_run=False) == 1
    assert len(appels) == 1
    url, payload = appels[0]
    # Le battement reste dans le #logs privé ; le journal public est un
    # contenu distinct, construit par `logs_publics`, pas une copie.
    assert url == vs.config.get_webhook("logs")
    assert payload["embeds"][0]["title"].startswith("💓")


# ── fix superviseur : plantage = alerte immédiate ────────────────

def test_plantage_alerte_des_le_premier():
    """Un crash (exception) n'est pas un réseau capricieux : #logs doit être
    alerté DÈS LE PREMIER plantage (demande 01/10 : plus rien de silencieux)."""
    with patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("transits", "plantage")
    assert mock_log.call_count == 1
    assert "PLANTAGE" in mock_log.call_args.args[1]
    # le second plantage du même incident ne re-spamme pas (réarmé par « ok »)
    mock_log.reset_mock()
    with patch.object(sup, "_envoyer_log") as mock_log2:
        sup.noter_execution("transits", "plantage")
    assert mock_log2.call_count == 0


def test_echec_api_garde_son_seuil_de_2():
    """Un échec API isolé reste silencieux (le retry auto prend le relais) —
    le comportement anti-spam d'origine est préservé."""
    with patch.object(sup, "_envoyer_log") as mock_log:
        sup.noter_execution("apod", "echec")
    assert mock_log.call_count == 0
