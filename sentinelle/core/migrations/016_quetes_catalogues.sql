-- ============================================
-- Sentinelle Spatiale — Migration 016
-- Catalogues de quêtes diversifiés (22/11/2026)
--
-- Chaque portée (hebdo/mensuel) reçoit un catalogue de TROIS quêtes
-- (facile, moyen, difficile) pour une période donnée. Le catalogue est
-- généré par Gemini à l'approche de la fenêtre de sélection, puis FIGÉ
-- pour la période : un redémarrage ou un second cycle ne change ni les
-- quêtes affichées ni un choix déjà fait par le staff.
--
-- `quetes` est un tableau JSON de trois objets. Les identifiants internes
-- restent les slots historiques (`hebdo_xp_120`, ...) : les boutons
-- persistants Discord et les lignes `quetes_selections` déjà écrites ne
-- dépendent donc pas du contenu généré.
-- ============================================

CREATE TABLE IF NOT EXISTS quetes_catalogues (
    portee TEXT NOT NULL,
    periode TEXT NOT NULL,
    environnement TEXT NOT NULL DEFAULT 'prod',
    quetes TEXT NOT NULL,
    source TEXT NOT NULL,
    genere_le TEXT NOT NULL,
    PRIMARY KEY (portee, periode, environnement)
);
