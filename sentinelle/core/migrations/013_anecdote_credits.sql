-- ============================================
-- Sentinelle Spatiale — Migration 013
-- Crédits visibles des images d'anecdotes (16/11/2026)
--
-- Demande : « ajoute un crédit visible et discret pour les images
-- Commons (au minimum M90 : Judy Schmidt / PHANGS-HST, CC BY 2.0) ».
-- Le crédit est affiché en petite ligne dans la carte, uniquement quand
-- une image est associée. La source complète reste dans `source_url`.
-- ============================================

ALTER TABLE anecdote_images ADD COLUMN credit TEXT;

UPDATE anecdote_images SET credit = 'NOIRLab/NSF/AURA' WHERE id = 0;
UPDATE anecdote_images SET credit = 'Judy Schmidt / PHANGS-HST · CC BY 2.0' WHERE id = 1;
UPDATE anecdote_images SET credit = 'ESA/Rosetta/MPS for OSIRIS Team · CC BY-SA 4.0' WHERE id = 2;
UPDATE anecdote_images SET credit = 'Don F. Figer (UCLA) / NASA · domaine public' WHERE id = 3;
UPDATE anecdote_images SET credit = 'NASA · domaine public' WHERE id = 4;
UPDATE anecdote_images SET credit = 'NASA / ESA / J. Hester & A. Loll · domaine public' WHERE id = 5;
UPDATE anecdote_images SET credit = 'Lviatour · CC BY-SA 2.5' WHERE id = 6;
UPDATE anecdote_images SET credit = 'ESA/Hubble & NASA · domaine public' WHERE id = 7;
UPDATE anecdote_images SET credit = 'ESA/NASA · domaine public' WHERE id = 8;
UPDATE anecdote_images SET credit = 'NASA/STScI · domaine public' WHERE id = 9;
UPDATE anecdote_images SET credit = 'NASA · domaine public' WHERE id = 11;
UPDATE anecdote_images SET credit = 'NASA · domaine public' WHERE id = 12;
UPDATE anecdote_images SET credit = 'ESA/DLR/FUBerlin/Andrea Luck · CC BY 2.0' WHERE id = 13;
UPDATE anecdote_images SET credit = 'NASA/JPL-Caltech · domaine public' WHERE id = 14;
UPDATE anecdote_images SET credit = 'ESA/Webb · CC BY-SA 4.0' WHERE id = 15;
UPDATE anecdote_images SET credit = 'NASA · domaine public' WHERE id = 16;
UPDATE anecdote_images SET credit = 'NASA/CXC/Southampton/W. Ho et al. / NASA/CXC/M. Weiss · domaine public' WHERE id = 17;
UPDATE anecdote_images SET credit = 'NASA/JPL-Caltech/SSI / G. Ugarkovic · domaine public' WHERE id = 18;
UPDATE anecdote_images SET credit = 'Lsmpascal, Tdadamemd · CC BY-SA 3.0' WHERE id = 19;
UPDATE anecdote_images SET credit = 'Matúš Motlo · CC BY-SA 4.0' WHERE id = 20;
UPDATE anecdote_images SET credit = 'Ada Cukminski · CC BY-SA 4.0' WHERE id = 21;
UPDATE anecdote_images SET credit = 'NASA/STScI/G. Bacon · domaine public' WHERE id = 22;
UPDATE anecdote_images SET credit = 'Arne Nordmann (norro) · CC BY-SA 3.0' WHERE id = 23;
UPDATE anecdote_images SET credit = 'Gregory H. Revera · CC BY-SA 3.0' WHERE id = 24;
UPDATE anecdote_images SET credit = 'Efbrazil · CC BY-SA 3.0' WHERE id = 25;
UPDATE anecdote_images SET credit = 'EHT Collaboration · CC BY 4.0' WHERE id = 26;
UPDATE anecdote_images SET credit = 'Luc Viatour · CC BY-SA 3.0' WHERE id = 28;
UPDATE anecdote_images SET credit = 'Robert Jay GaBany · CC BY-SA 3.0' WHERE id = 29;
UPDATE anecdote_images SET credit = 'E. Kolmhofer, H. Raab / Johannes-Kepler-Observatory · CC BY-SA 3.0' WHERE id = 30;
UPDATE anecdote_images SET credit = 'ESO / P. Horálek · CC BY 4.0' WHERE id = 31;
UPDATE anecdote_images SET credit = 'NASA · domaine public' WHERE id = 32;
UPDATE anecdote_images SET credit = 'NASA · domaine public' WHERE id = 33;
UPDATE anecdote_images SET credit = 'Torsten Bronger / Kxx · CC BY-SA 3.0' WHERE id = 34;
UPDATE anecdote_images SET credit = 'NASA/HST · domaine public' WHERE id = 35;
UPDATE anecdote_images SET credit = 'Andrey Butko · CC BY-SA 3.0' WHERE id = 36;
UPDATE anecdote_images SET credit = 'SDSS / Apache Point Observatory / ARC · CC BY 4.0' WHERE id = 38;
UPDATE anecdote_images SET credit = '2MASS · domaine public' WHERE id = 39;
UPDATE anecdote_images SET credit = 'Oberorka · CC0' WHERE id = 40;
UPDATE anecdote_images SET credit = 'Aflafla1 / Manlleus / WikiHelper1982 · CC0' WHERE id = 41;
