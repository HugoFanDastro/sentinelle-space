"""Messages Discord et état des sources — base SQLite jetable.

Ancien script manuel exécuté à la collecte : il écrivait dans la base
réelle. Les mêmes contrats sont vérifiés ici : deux messages enregistrés,
lecture par événement et par palier, UPSERT de ``source_state`` et raccourci
``get_dernier_id_traite``.
"""

from __future__ import annotations

from sentinelle.core import database as db


def test_messages_discord_par_evenement_et_par_palier():
    event_id = db.creer_event(
        categorie="lancement",
        titre="Test Discord messages",
    )

    msg_id_1 = db.enregistrer_message_discord(
        event_id=event_id,
        palier="7j",
        message_id_discord="123456789",
        webhook_utilise="lancements",
    )
    msg_id_2 = db.enregistrer_message_discord(
        event_id=event_id,
        palier="1j",
        message_id_discord="987654321",
        webhook_utilise="lancements",
    )
    assert msg_id_1 > 0
    assert msg_id_2 > msg_id_1

    tous = db.get_messages_par_event(event_id)
    assert len(tous) == 2
    assert {m["palier"] for m in tous} == {"7j", "1j"}
    assert {m["message_id_discord"] for m in tous} == {"123456789", "987654321"}

    msg_7j = db.get_message_par_palier(event_id, "7j")
    assert msg_7j is not None
    assert msg_7j["message_id_discord"] == "123456789"
    assert msg_7j["webhook_utilise"] == "lancements"
    assert db.get_message_par_palier(event_id, "absent") is None

    db.supprimer_event(event_id)
    assert db.get_messages_par_event(event_id) == []


def test_source_state_upsert_et_dernier_identifiant():
    db.sauvegarder_state(
        module="apod",
        dernier_id_traite="2026-09-27",
        donnees_etat={"url_precedente": "https://apod.nasa.gov/apod/ap260927.html"},
    )
    state = db.charger_state("apod")
    assert state is not None
    assert state["dernier_id_traite"] == "2026-09-27"
    assert state["donnees_etat"]["url_precedente"].endswith("ap260927.html")
    assert db.get_dernier_id_traite("apod") == "2026-09-27"

    db.sauvegarder_state(
        module="apod",
        dernier_id_traite="2026-09-28",
        donnees_etat={"url_precedente": "https://apod.nasa.gov/apod/ap260928.html"},
    )
    state_maj = db.charger_state("apod")
    assert state_maj is not None
    assert state_maj["dernier_id_traite"] == "2026-09-28"
    assert state_maj["donnees_etat"]["url_precedente"].endswith("ap260928.html")
    assert db.get_dernier_id_traite("apod") == "2026-09-28"

    assert db.charger_state("module-jamais-vu") is None
    assert db.get_dernier_id_traite("module-jamais-vu") is None
