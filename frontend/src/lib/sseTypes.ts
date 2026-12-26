import type {
  SseLogEvent,
  SseNotificationEvent,
  SseQrStatusEvent,
  SseTaskRunEvent,
} from '@/lib/api/types.gen'

export type { SseLogEvent, SseNotificationEvent, SseQrStatusEvent, SseTaskRunEvent }

export type SseEventMap = {
  log: SseLogEvent
  task_run: SseTaskRunEvent
  qr_status: SseQrStatusEvent
  notification: SseNotificationEvent
}

export type SseEventName = keyof SseEventMap
export type RuntimeSseEventName = 'log' | 'task_run' | 'notification'
export type QrSseEventName = 'qr_status'
export type SseEventPayload = SseEventMap[SseEventName]
