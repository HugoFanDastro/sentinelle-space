from apscheduler.schedulers.background import BackgroundScheduler
from datetime import datetime, timedelta, timezone
from typing import Dict, Callable, Optional
import logging
import json
import time

logger = logging.getLogger(__name__)

# Phase 5.3 : les crons du config.yaml sont pensés en HEURE DE PARIS
# (commentaires : "21h (heure de Paris)"…). Sur la VM Oracle (UTC), un
# trigger sans timezone suivrait l'horloge serveur → tous les envois
# décalés de 1-2 h. Timezone explicite = comportement identique partout.
TIMEZONE_SCHEDULER = "Europe/Paris"

# Référence vers le scheduler ACTIF du service (fix 01/10).
# Pourquoi ICI et pas sur sentinelle.main ? Le service tourne via
# `python -m sentinelle.main` : le module s'exécute alors sous le nom
# __main__, et tout `import sentinelle.main` (superviseur, retry_manager)
# en crée une SECONDE copie où SCHEDULER_ACTIF reste None → les retries
# auto ne se planifiaient JAMAIS en mode service (« scheduler inactif »
# vu dans les logs VM du 01/10 à 07h20 alors que le scheduler tournait).
# Ce module, importé normalement partout, n'a qu'une seule instance par
# process : la référence y est fiable.
SCHEDULER_ACTIF = None


def jour_cron_vers_aps(valeur: str) -> str:
    """Convertit le jour de semaine d'un cron STANDARD vers APScheduler.

    Bug réel du 05/11 : le digest public `0 20 * * 0` (dimanche) et
    l'anecdote `0 7 * * 1` (lundi) étaient planifiés un jour PLUS TARD.
    Un cron standard numérote 0/7 = dimanche, 1 = lundi… ; APScheduler
    numérote 0 = lundi, 1 = mardi… Le code construisait le trigger à la
    main, donc la conversion de `CronTrigger.from_crontab` n'avait pas
    lieu. Formule : `(n - 1) % 7` (0→6 dimanche, 1→0 lundi).

    Gère `*`, un nombre, une liste et une plage ; les noms (`mon`…) sont
    déjà au format APScheduler et passent tels quels.
    """

    def _un(token: str) -> str:
        t = token.strip()
        if not t or t == "*" or "/" in t:
            return t
        if "-" in t:
            debut, fin = t.split("-", 1)
            return f"{_un(debut)}-{_un(fin)}"
        if t.isdigit():
            return str((int(t) - 1) % 7)
        return t

    return ",".join(_un(token) for token in valeur.split(","))


class AlertScheduler:
    """Gestionnaire de planification pour les modules"""

    def __init__(self):
        self.scheduler = BackgroundScheduler()
        self.jobs: Dict[str, dict] = {}
        self._job_counter = 0

    def start(self):
        """Démarre le planificateur"""
        if not self.scheduler.running:
            self.scheduler.start()
            logger.info("✅ Scheduler démarré")

    def stop(self):
        """Arrête le planificateur"""
        if self.scheduler.running:
            self.scheduler.shutdown()
            logger.info("🛑 Scheduler arrêté")

    def schedule_recurring_task(
            self,
            module_name: str,
            task_func,
            frequency_minutes: int = None,
            cron_expression: str = None,
            task_id: Optional[str] = None
    ) -> str:
        """
        Planifie une tâche récurrente.
        - Si frequency_minutes: intervalle en minutes
        - Si cron_expression: expression cron (ex: "0 9 * * *")
        """
        # ID unique (compteur anti-collision) ; pour la restauration depuis
        # la BDD (1.6.4), l'ID d'origine est repassé via task_id
        if task_id:
            job_id = task_id
        else:
            self._job_counter += 1
            job_id = f"recurring_{module_name}_{int(time.time())}_{self._job_counter}"

        try:
            if cron_expression:
                # Parse l'expression CRON: "0 9 * * *" → minute, hour, day, month, day_of_week
                parts = cron_expression.split()
                if len(parts) != 5:
                    raise ValueError(f"Format CRON invalide: {cron_expression}")

                minute, hour, day, month, day_of_week = parts
                # Conversion STANDARD → APScheduler (0=lundi, pas dimanche) :
                # sans elle, `* * * * 1` tombait le mardi (bug 05/11).
                day_of_week = jour_cron_vers_aps(day_of_week)

                # Utilise trigger CRON avec les bons paramètres
                job = self.scheduler.add_job(
                    task_func,
                    trigger="cron",
                    minute=minute,
                    hour=hour,
                    day=day,
                    month=month,
                    day_of_week=day_of_week,
                    id=job_id,
                    replace_existing=True,
                    misfire_grace_time=60,
                    timezone=TIMEZONE_SCHEDULER,
                )
            elif frequency_minutes:
                # Utilise trigger INTERVAL (minutes)
                job = self.scheduler.add_job(
                    task_func,
                    trigger="interval",
                    minutes=frequency_minutes,
                    id=job_id,
                    replace_existing=True,
                    misfire_grace_time=60
                )
            else:
                raise ValueError("frequency_minutes ou cron_expression requis")

            # Enregistre le job dans le registre local (nécessaire pour la
            # sauvegarde en BDD et la reprise au redémarrage — 1.6.4)
            self.jobs[job_id] = {
                'module': module_name,
                'type': 'recurring',
                'frequency_minutes': frequency_minutes,
                'cron_expression': cron_expression,
                'next_run': getattr(job, 'next_run_time', None),
            }

            logger.info(f"✅ Job schedulé: {job_id}")
            return job_id

        except Exception as e:
            logger.error(f"❌ Erreur scheduling {module_name}: {e}")
            raise

    def schedule_one_time_task(
            self,
            module_name: str,
            task_func: Callable,
            run_at: datetime,
            task_id: Optional[str] = None,
            misfire_grace_time: int = 300,
    ) -> str:
        """
        Schedule une tâche ponctuelle

        Args:
            module_name: Nom du module
            task_func: Fonction à exécuter
            run_at: Quand exécuter
            task_id: ID unique
            misfire_grace_time: tolérance de retard en secondes (défaut
                APScheduler = 1 s : un one-shot démarré > 1 s après l'heure
                prévue — pool de threads occupé — était SILENCIEUSEMENT
                sauté ; 300 s = un retry/échéance jamais perdu pour ça).

        Returns:
            job_id
        """
        """
        Schedule une tâche ponctuelle

        Args:
            module_name: Nom du module
            task_func: Fonction à exécuter
            run_at: Quand exécuter
            task_id: ID unique

        Returns:
            job_id
        """
        if task_id is None:
            self._job_counter += 1
            job_id = f"{module_name}_oneshot_{int(time.time())}_{self._job_counter}"
        else:
            job_id = task_id

        job = self.scheduler.add_job(
            task_func,
            'date',
            run_date=run_at,
            id=job_id,
            name=f"One-time task for {module_name}",
            replace_existing=True,
            misfire_grace_time=misfire_grace_time,
        )

        self.jobs[job_id] = {
            'module': module_name,
            'type': 'one_time',
            'scheduled_for': run_at,
            'next_run': getattr(job, 'next_run_time', None)
        }

        logger.info(f"⏰ Tâche ponctuelle ajoutée: {job_id} (à {run_at})")
        return job_id

    def get_job(self, job_id: str) -> Optional[dict]:
        """Récupère info d'une tâche EN ATTENTE (jobstore réel d'abord).

        Fix 01/10 : un one-shot exécuté disparaît du jobstore APScheduler
        mais RESTAIT dans le registre maison `self.jobs` — les chaînes de
        retry (superviseur 1/2 → 2/2, retry_manager) se croyaient alors
        déjà planifiées et s'arrêtaient à la 1ʳᵉ tentative.
        """
        if self.scheduler.get_job(job_id) is None:
            return None
        return self.jobs.get(job_id)

    def list_jobs(self, module_name: Optional[str] = None) -> Dict[str, dict]:
        """Liste les tâches (optionnellement filtrées par module)"""
        if module_name:
            return {k: v for k, v in self.jobs.items() if v['module'] == module_name}
        return self.jobs

    def remove_job(self, job_id: str) -> bool:
        """Supprime une tâche"""
        try:
            self.scheduler.remove_job(job_id)
            self.jobs.pop(job_id, None)
            logger.info(f"🗑️  Tâche supprimée: {job_id}")
            return True
        except Exception as e:
            logger.error(f"❌ Erreur suppression {job_id}: {e}")
            return False

    def get_next_run_times(self, limit: int = 5) -> list:
        """Récupère les prochaines exécutions"""
        # Fix 01/10 : fallback datetime.max TIMEZONE-AWARE — un job sans
        # next_run_time (ex : job en pause) face à un job aware levait
        # « can't compare offset-naive and offset-aware datetimes ».
        tres_loin = datetime.max.replace(tzinfo=timezone.utc)
        return [
            {
                'job_id': job.id,
                'next_run': getattr(job, 'next_run_time', None),
                'module': self.jobs.get(job.id, {}).get('module')
            }
            for job in sorted(
                self.scheduler.get_jobs(),
                key=lambda x: x.next_run_time or tres_loin
            )[:limit]
        ]

    def schedule_alert_task(
            self,
            event_id: str,
            alert_level_name: str,
            trigger_time: datetime,
            send_func: Callable
    ) -> str:
        """
        Schedule une alerte ponctuelle (ex: T-15min)

        Args:
            event_id: ID de l'événement
            alert_level_name: Nom du palier (ex: "T-15min")
            trigger_time: Quand déclencher
            send_func: Fonction d'envoi

        Returns:
            job_id
        """
        job_id = f"alert_{event_id}_{alert_level_name}_{int(trigger_time.timestamp())}"

        # Ajouter un délai de sécurité (1 sec avant)
        safe_time = trigger_time - timedelta(seconds=1)

        job = self.scheduler.add_job(
            send_func,
            'date',
            run_date=safe_time,
            id=job_id,
            name=f"Alert: {event_id} - {alert_level_name}",
            replace_existing=False,
            misfire_grace_time=10
        )

        self.jobs[job_id] = {
            'module': 'alert_engine',
            'type': 'alert',
            'event_id': event_id,
            'alert_level': alert_level_name,
            'scheduled_for': trigger_time,
            'next_run': getattr(job, 'next_run_time', None)
        }

        logger.info(f"🚨 Alerte planifiée: {alert_level_name} pour {event_id} à {trigger_time}")
        return job_id

    def save_jobs_state(self, db_session):
        """Sauvegarde l'état des jobs en BDD (1.6.4)"""
        from sentinelle.models.scheduler_state import SchedulerState

        # Vider les anciens états
        db_session.query(SchedulerState).delete()

        for job_id, job_info in self.jobs.items():
            state = SchedulerState(
                job_id=job_id,
                module_name=job_info['module'],
                job_type=job_info['type'],
                config=json.dumps({
                    'frequency_minutes': job_info.get('frequency_minutes'),
                    'cron_expression': job_info.get('cron_expression'),
                    'scheduled_for': str(job_info.get('scheduled_for')),
                }),
                is_active=True
            )
            db_session.add(state)

        db_session.commit()
        logger.info(f"💾 {len(self.jobs)} jobs sauvegardés en BDD")

    def restore_jobs_state(self, db_session):
        """Restaure les jobs depuis la BDD au redémarrage (1.6.4)"""
        from sentinelle.models.scheduler_state import SchedulerState

        states = db_session.query(SchedulerState).filter_by(is_active=True).all()

        for state in states:
            config = json.loads(state.config)

            if state.job_type == 'recurring':
                # Re-créer la tâche récurrente avec le même ID (task_id),
                # sinon la restauration créerait des doublons à chaque
                # redémarrage (1.6.4)
                task_func = lambda mn=state.module_name: logger.info(f"Running {mn}")
                self.schedule_recurring_task(
                    module_name=state.module_name,
                    task_func=task_func,
                    frequency_minutes=config.get('frequency_minutes', 60),
                    cron_expression=config.get('cron_expression'),
                    task_id=state.job_id
                )
            elif state.job_type == 'one_time':
                # Re-créer la tâche ponctuelle si elle n'est pas passée
                scheduled_str = config.get('scheduled_for')
                if not scheduled_str:
                    continue
                scheduled = datetime.fromisoformat(scheduled_str)
                if scheduled > datetime.now():
                    self.schedule_one_time_task(
                        module_name=state.module_name,
                        task_func=lambda mn=state.module_name: logger.info(f"Running {mn}"),
                        run_at=scheduled,
                        task_id=state.job_id
                    )

        logger.info(f"📂 {len(states)} jobs restaurés depuis BDD")


# ════════════════════════════════════════════════════════════════
# Révélails à l'échéance exacte des paliers (fix 01/10)
# ════════════════════════════════════════════════════════════════
# Les paliers (T-15min, 1j…) sont historiquement POLLUÉS par les crons :
# l'alerte part au premier tick cron APRÈS l'échéance → jusqu'à 10 min de
# retard pour lancements (*/10), et jusqu'à 3 h pour les éclipses (*/3) —
# un « T-15min » d'éclipse partait donc APRÈS le maximum ! Un one-shot
# à l'échéance exacte (+ tolérance de 8 s) rend l'alerte pile.

REVEIL_FENETRE_JOURS = 14.0     # au-delà : le poll cron suffit (et un
                                # one-shot traînerait des semaines en mémoire)
REVEIL_MARGE_SEC = 8            # l'échéance BDD est atteinte au réveil


def programmer_reveil(module: str, cle: str, quand: datetime) -> bool:
    """Planifie un one-shot qui relance `module` à l'échéance `quand`.

    Le job exécute executer_module(module) : le cycle du module trouve
    alors son palier dû en BDD et l'envoie PILE à l'heure (le poll cron
    reste en filet de sécurité). Idempotent : job_id dérivé de (module,
    cle), jamais deux fois le même réveil.
    """
    sched = SCHEDULER_ACTIF
    if sched is None or not getattr(sched.scheduler, "running", False):
        return False
    if quand.tzinfo is None:
        quand = quand.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if quand <= now or quand > now + timedelta(days=REVEIL_FENETRE_JOURS):
        return False
    job_id = f"reveil_{module}_{cle}"
    if sched.get_job(job_id):
        return False

    from sentinelle import main as main_mod

    def _job():
        main_mod.executer_module(module, dry_run=False)

    sched.schedule_one_time_task(
        module_name=module,
        task_func=_job,
        run_at=quand + timedelta(seconds=REVEIL_MARGE_SEC),
        task_id=job_id,
    )
    logger.info("⏰ Réveil %s planifié à %s (%s)", job_id, quand.isoformat(), module)
    return True


def programmer_reveils_categorie(module: str, categorie: str) -> int:
    """Scanne les paliers à venir (≤ 14 j) des events de la catégorie et
    planifie un one-shot à chaque échéance. Auto-réparant : un palier créé
    avant un redémarrage est re-programmé au boot (`restaurer_reveils_boot`)
    ou au premier cycle suivant.
    Retourne le nombre de réveils nouvellement planifiés.
    """
    from sentinelle.core import database as db

    nb = 0
    try:
        for event in db.get_events_par_categorie(categorie, statut="a_venir"):
            for palier in db.get_paliers_par_event(event["id"]):
                if palier.get("envoye"):
                    continue
                try:
                    quand = datetime.fromisoformat(palier["date_prevue_envoi"])
                except (ValueError, TypeError):
                    continue
                if programmer_reveil(
                    module,
                    f"{categorie}{event['id']}_{palier['palier']}",
                    quand,
                ):
                    nb += 1
    except Exception as exc:  # les réveils ne doivent jamais casser un cycle
        logger.warning("Réveils %s/%s impossibles : %s", module, categorie, exc)
    return nb


#: Couples (module, catégorie) dont les paliers ont un réveil one-shot.
#: Les jobs APScheduler vivent en mémoire : sans ce scan au boot, un
#: redémarrage entre le dernier cycle et l'échéance perd le réveil et le
#: cron de secours envoie le palier en retard (retour 12/11 : J-1 du
#: transit ISS 745 dû à 18h32, redémarrage à 18h25, parti à 20h).
REVEILS_A_RESTAURER = (
    ("lancements", "lancements"),
    ("transits", "transits"),
    ("meteores", "meteores"),
    ("eclipses", "eclipses"),
    ("cometes", "cometes"),
    ("geocroisseurs", "geocroisseurs"),
)


def restaurer_reveils_boot() -> int:
    """Restaure les réveils one-shot après un redémarrage.

    À appeler APRÈS `scheduler.start()` : les jobs vivent en mémoire et un
    redémarrage les efface. On rescanne les paliers à venir (≤
    REVEIL_FENETRE_JOURS) ; les paliers déjà passés restent au cron de
    secours (impossible de les envoyer à l'heure). Retourne le nombre de
    réveils replanifiés.
    """
    nb = 0
    for module, categorie in REVEILS_A_RESTAURER:
        nb += programmer_reveils_categorie(module, categorie)
    return nb