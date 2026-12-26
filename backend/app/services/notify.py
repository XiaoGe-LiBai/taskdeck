"""Transient SSE notification service (non-persistent, non-blocking across STANDBY/DEGRADED)."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Literal

from app.core.db import utc_iso
from app.schemas.sse import SseNotificationEvent
from app.services.events import event_bus

logger = logging.getLogger(__name__)

NotificationLevel = Literal["info", "success", "warning", "error"]


class NotificationChannel(ABC):
    @abstractmethod
    def publish_nowait(self, payload: SseNotificationEvent, *, topic: str) -> None:
        """Deliver a transient notification payload to a target channel."""


class SseNotificationChannel(NotificationChannel):
    def publish_nowait(self, payload: SseNotificationEvent, *, topic: str) -> None:
        event_bus.publish_nowait(topic, "notification", payload.model_dump())


class NotificationService:
    """Dispatches transient notifications via registered channels without blocking callers."""

    def __init__(self, channels: list[NotificationChannel] | None = None) -> None:
        self.channels: list[NotificationChannel] = (
            list(channels) if channels is not None else [SseNotificationChannel()]
        )

    def send_nowait(
        self,
        level: NotificationLevel,
        title: str,
        message: str,
        *,
        topic: str = "runtime",
        user_id: int | None = None,
    ) -> SseNotificationEvent:
        payload = SseNotificationEvent(
            level=level,
            title=title,
            message=message,
            created_at=utc_iso(),
        )
        targets = [topic]
        if user_id is not None:
            user_topic = f"user:{int(user_id)}"
            if user_topic not in targets:
                targets.append(user_topic)

        for channel in self.channels:
            for target_topic in targets:
                try:
                    channel.publish_nowait(payload, topic=target_topic)
                except Exception as exc:
                    logger.debug(
                        "Notification channel %s failed on topic %s: %s",
                        type(channel).__name__,
                        target_topic,
                        exc,
                    )
        return payload

    async def send(
        self,
        level: NotificationLevel,
        title: str,
        message: str,
        *,
        topic: str = "runtime",
        user_id: int | None = None,
    ) -> SseNotificationEvent:
        return self.send_nowait(
            level,
            title,
            message,
            topic=topic,
            user_id=user_id,
        )


notification_service = NotificationService()
