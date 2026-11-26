"""Gerenciador de agendamentos com APScheduler e MongoDB.

As agendas ficam na coleção `schedules` do MongoDB e são carregadas em
memória (MemoryJobStore) ao iniciar — reiniciar o container não duplica
jobs. Como o mesmo MongoDB pode ser usado por mais de uma instância ao
mesmo tempo, cada ocorrência (agenda + horário agendado) é reivindicada em
`schedule_fires` antes de disparar: só uma instância executa."""

import logging
from datetime import datetime, timedelta
from typing import Callable, Optional

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

import modules.history as history
from modules.config import APP_TZ, INSTANCIA

# Atraso máximo aceito para um disparo (ex.: processo ocupado no horário).
MISFIRE_GRACE_S = 300
# Janela usada para recalcular o horário agendado de um disparo.
JANELA_HORARIO = timedelta(minutes=15)

logger = logging.getLogger(__name__)


class Scheduler:
    """Gerencia agendamentos de execução de relatórios usando APScheduler."""

    def __init__(self) -> None:
        self.scheduler: Optional[BackgroundScheduler] = None

    def start(
        self,
        on_job_executed: Optional[Callable[[int, str], None]] = None,
        on_job_error: Optional[Callable[[str, Exception], None]] = None,
    ) -> None:
        """Inicia o scheduler e carrega agendas do MongoDB.

        Args:
            on_job_executed: Callback chamado quando job termina (schedule_id, run_id)
            on_job_error: Callback chamado quando job falha (schedule_id, exception)
        """
        if self.scheduler is not None:
            logger.warning("Scheduler já está em execução")
            return

        from apscheduler.jobstores.memory import MemoryJobStore

        jobstores = {
            "default": MemoryJobStore(),
        }
        executors = {"default": ThreadPoolExecutor(max_workers=2)}
        job_defaults = {"coalesce": True, "max_instances": 1, "misfire_grace_time": MISFIRE_GRACE_S}

        self.scheduler = BackgroundScheduler(
            jobstores=jobstores,
            executors=executors,
            job_defaults=job_defaults,
            timezone=APP_TZ,
        )

        self.on_job_executed = on_job_executed
        self.on_job_error = on_job_error

        self.scheduler.start()
        logger.info("Scheduler iniciado")

        self._load_schedules()

    @property
    def ativo(self) -> bool:
        return self.scheduler is not None and self.scheduler.running

    def stop(self) -> None:
        """Para o scheduler."""
        if self.scheduler is not None:
            self.scheduler.shutdown()
            self.scheduler = None
            logger.info("Scheduler parado")

    def _load_schedules(self) -> None:
        """Carrega agendas do MongoDB e as registra no APScheduler."""
        if self.scheduler is None:
            return

        logger.info("Carregando agendas do MongoDB...")
        schedules = history.list_schedules()

        for schedule in schedules:
            if not schedule.get("enabled", False):
                continue

            schedule_id = str(schedule.get("_id", ""))
            cron_expr = schedule.get("cron_expression", "0 8 * * *")
            if schedule.get("days") is not None and schedule.get("hour") is not None:
                correto = history.cron_expression(
                    schedule["hour"], schedule.get("minute", 0), schedule["days"])
                if correto != cron_expr:
                    # Agendas gravadas com a conversão numérica antiga
                    # (deslocada um dia): corrige na carga.
                    logger.warning(
                        f"Agenda '{schedule_id}': expressão cron corrigida de '{cron_expr}' para '{correto}'.")
                    try:
                        history.corrigir_cron(schedule_id, correto)
                    except Exception as exc:
                        logger.error(f"Não foi possível gravar a correção da agenda '{schedule_id}': {exc}")
                    cron_expr = correto

            try:
                self.scheduler.add_job(
                    self._execute_schedule,
                    trigger=self.trigger(cron_expr),
                    args=[schedule_id],
                    id=schedule_id,
                    name=schedule.get("name", "Sem nome"),
                    replace_existing=True,
                )
                logger.info(f"Agenda '{schedule_id}' carregada: {cron_expr}")
            except Exception as exc:
                logger.error(f"Erro ao carregar agenda '{schedule_id}': {exc}")

    def add_schedule(
        self,
        schedule_id: str,
        name: str,
        cron_expression: str,
        enabled: bool = True,
    ) -> None:
        """Adiciona nova agenda ao scheduler.

        Args:
            schedule_id: ID único da agenda (ObjectId como string)
            name: Nome da agenda
            cron_expression: Expressão cron (ex: "0 8 * * *")
            enabled: Se agenda está ativa
        """
        if self.scheduler is None:
            logger.warning("Scheduler não iniciado")
            return

        if not enabled:
            self.remove_schedule(schedule_id)
            return

        try:
            self.scheduler.add_job(
                self._execute_schedule,
                trigger=self.trigger(cron_expression),
                args=[schedule_id],
                id=schedule_id,
                name=name,
                replace_existing=True,
            )
            logger.info(f"Agenda '{schedule_id}' adicionada ao scheduler")
        except Exception as exc:
            logger.error(f"Erro ao adicionar agenda '{schedule_id}': {exc}")

    def remove_schedule(self, schedule_id: str) -> None:
        """Remove agenda do scheduler.

        Args:
            schedule_id: ID da agenda a remover
        """
        if self.scheduler is None:
            return

        try:
            self.scheduler.remove_job(schedule_id)
            logger.info(f"Agenda '{schedule_id}' removida do scheduler")
        except Exception as exc:
            logger.error(f"Erro ao remover agenda '{schedule_id}': {exc}")

    def update_schedule(
        self,
        schedule_id: str,
        cron_expression: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> None:
        """Atualiza agenda existente.

        Args:
            schedule_id: ID da agenda
            cron_expression: Nova expressão cron (None = manter atual)
            enabled: Nova status de ativação (None = manter atual)
        """
        schedule = history.get_schedule(schedule_id)
        if not schedule:
            logger.warning(f"Agenda '{schedule_id}' não encontrada")
            return

        if cron_expression is None:
            cron_expression = schedule.get("cron_expression", "0 8 * * *")
        if enabled is None:
            enabled = schedule.get("enabled", False)

        self.remove_schedule(schedule_id)

        if enabled:
            self.add_schedule(
                schedule_id,
                schedule.get("name", "Sem nome"),
                cron_expression,
                enabled,
            )

    def _horario_agendado(self, schedule_id: str) -> datetime:
        """Horário agendado da ocorrência que está disparando agora (igual em
        todas as instâncias, mesmo que cada uma rode alguns segundos depois)."""
        agora_tz = datetime.now(APP_TZ)
        job = self.scheduler.get_job(schedule_id) if self.scheduler else None
        horario = job.trigger.get_next_fire_time(None, agora_tz - JANELA_HORARIO) if job else None
        if horario is None or horario > agora_tz:
            horario = agora_tz.replace(second=0, microsecond=0)
        return horario

    def _execute_schedule(self, schedule_id: str) -> None:
        """Executa uma agenda (callback do APScheduler)."""
        from fastapi import HTTPException

        # Importação local para evitar referência circular com web.py
        from web import iniciar_execucao

        horario = self._horario_agendado(schedule_id)
        try:
            if not history.reivindicar_disparo(schedule_id, horario, INSTANCIA):
                logger.info(f"Agenda '{schedule_id}' ({horario.isoformat()}) já disparada por outra instância.")
                return
        except Exception:
            logger.exception(f"Agenda '{schedule_id}': falha ao reivindicar o disparo; não executada.")
            return

        logger.info(f"Executando agenda '{schedule_id}' ({horario.isoformat()})...")
        status, run_id = "iniciada", None
        try:
            result = iniciar_execucao(usuario="AGENDADO", modo="tudo")
            run_id = result.get("execucao_id")
            logger.info(f"Agenda '{schedule_id}' iniciada (Execução #{run_id})")
        except HTTPException as exc:
            status = "ignorada"
            logger.warning(f"Agenda '{schedule_id}' não iniciada: {exc.detail}")
        except Exception:
            status = "erro"
            logger.exception(f"Erro ao iniciar agenda '{schedule_id}'")
        try:
            history.update_schedule_after_run(
                schedule_id, horario.isoformat(timespec="seconds"), status, run_id)
        except Exception as exc:
            logger.warning(f"Não foi possível registrar o disparo da agenda '{schedule_id}': {exc}")

    def trigger(self, cron_expression: str) -> CronTrigger:
        return CronTrigger(timezone=APP_TZ, **self._parse_cron(cron_expression))

    @staticmethod
    def _parse_cron(cron_expression: str) -> dict:
        """Converte expressão cron para parâmetros APScheduler.

        Args:
            cron_expression: Ex: "0 8 * * *"

        Returns:
            Dict com parâmetros para APScheduler (hour, minute, etc)
        """
        parts = cron_expression.split()
        if len(parts) != 5:
            raise ValueError(f"Expressão cron inválida: {cron_expression}")

        minute, hour, day, month, day_of_week = parts

        return {
            "minute": minute,
            "hour": hour,
            "day": day,
            "month": month,
            "day_of_week": day_of_week,
        }
