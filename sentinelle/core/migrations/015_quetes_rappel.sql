-- ============================================
-- Sentinelle Spatiale — Migration 015
-- Rappel du dernier jour de sélection des quêtes (22/11/2026)
--
-- La sélection de la période suivante reste ouverte pendant les 24 h qui
-- précèdent le basculement. `date_rappel` mémorise l'annonce de ce dernier
-- jour pour ne pas la répéter à chaque redémarrage ; `date_annonce` reste
-- réservée à l'annonce finale, après le verrouillage au basculement.
-- ============================================

ALTER TABLE quetes_selections ADD COLUMN date_rappel TEXT;
