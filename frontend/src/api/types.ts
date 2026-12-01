
export type Status = 'todo' | 'in_progress' | 'pending_confirm' | 'done' | 'ignored' | 'cancelled'
export type Priority = 'urgent' | 'high' | 'medium' | 'low'
export type Precision = 'exact_minute' | 'exact_date' | 'fuzzy' | 'none'
export type Platform = 'wechat_linux' | 'dingtalk' | 'chaoxing'
export type NotifyChannel = 'muse_ilink' | 'smtp' | 'webhook'

export interface Page<T> { items: T[]; total: number; page: number; page_size: number }
export interface User { username: string; timezone: string; onboarding_completed: boolean }
export interface Summary {
  overdue: number; due_today: number; due_7d: number; inbox_pending: number; active_total: number; done_today: number
}
export interface Todo {
  id: string; title: string; description: string; due_at: string | null; due_precision: Precision
  due_raw_text: string | null; status: Status; priority: Priority; category: string; tags: string[]
  updated_at: string; version: number; confidence: number; ai_reasoning: string | null
  requires_manual_check: boolean; manual_check_reason: string | null; action_url: string | null
  primary_channel_name: string; source_count: number; primary_platform: string
  latest_excerpt?: string | null
}
export interface MessageLog {
  id: string; channel_id: string; received_at: string; sender_name: string; msg_type: string
  process_status: 'received' | 'filtered_out' | 'queued_batch' | 'processed' | 'failed'
  filter_reason: string | null; excerpt: string
}
export interface Source {
  id: string; channel_name: string; sender_name: string; sent_at: string; excerpt_snapshot: string
  expired: boolean; recalled: boolean; quote_excerpt?: string; content_text?: string
  vision_text?: string; card_title?: string; card_url?: string; media_url?: string
}
export interface Revision {
  id: string; actor: string; summary: string; created_at: string
  diff_json: Record<string, { old: unknown; new: unknown }>
}
export interface TodoDetail extends Todo { sources: Source[]; revisions: Revision[] }

export interface FilterRules {
  allow_senders: string[]; block_senders: string[]; always_pass_announcement: boolean
  always_pass_at_all: boolean; always_pass_at_me: boolean; include_keywords: string[]
  include_regexes: string[]; exclude_keywords: string[]; enable_image_vision: boolean
  min_text_length: number; group_by_sender: boolean
}
export interface Channel {
  id: string; platform: Platform; external_channel_id: string; display_name: string; alias_name: string | null
  is_enabled: boolean; channel_type: string; window_seconds: number; default_category: string | null
  filter_mode: 'all' | 'rule_match'; filter_rules: FilterRules; member_count: number | null
}
export interface Adapter {
  platform: Platform; is_enabled: boolean; display_name: string
  health_status: 'online' | 'offline' | 'waiting_qr_login' | 'key_extracting' | 'degraded'
  last_heartbeat_at: string | null; last_message_at: string | null; status_detail: string | null
  health_events: { id: string; new_status: string; reason: string | null; created_at: string }[]
}

export interface ModelProfile {
  provider_name: string; base_url: string | null; api_key: string; model: string
  supports_json_object: boolean; timeout_seconds: number; max_tokens: number; temperature: number
}
export interface Settings {
  text_profile: ModelProfile; vision_profile: ModelProfile; auto_accept_threshold: number; inbox_threshold: number
  enable_pii_redaction: boolean; pii_custom_regexes: string[]; retention_days: number; muse_webhook_url: string | null
  muse_push_mode: 'webhook' | 'outbox_file' | 'both'; muse_webhook_secret: string; fallback_webhook_url: string | null
  smtp: { host: string; port: number; username: string; password: string; sender: string; recipient: string;
    security: 'starttls' | 'tls' | 'plain' }
  latest_backup?: string | null
}
export interface NotificationRules {
  morning_digest_cron: string; evening_digest_cron: string; urgent_ddl_hours: number
  countdown_hours: number[]; quiet_hours_start: string | null; quiet_hours_end: string | null
  digest_include_inbox: boolean; primary_channel: NotifyChannel; fallback_channel: NotifyChannel | null
}
export interface Log { id: string; status: string; created_at: string }
export interface NotifyLog extends Log { title: string; channel: string; attempt_count: number; last_error: string | null }
export interface LlmLog extends Log { model_name: string; latency_ms: number; error_message: string | null }
