export type ExecutorType = 'windows' | 'android';
export type ProviderType = 'openrouter' | 'local_hf';
export type VoiceLanguage = 'en-US' | 'en-IN' | 'te-IN' | 'hi-IN';

export interface UndoInfo {
  undoable: boolean;
  undo_action?: string;
  undo_args?: Record<string, unknown>;
  label: string;
}

export interface RoutineStep {
  action: string;
  args: Record<string, unknown>;
  reason: string;
  target_control_name: string;
  target_control_type: string;
}

export interface Routine {
  name: string;
  task_text: string;
  executor: ExecutorType;
  created_at: string;
  steps: RoutineStep[];
}

export interface TokenUsage {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
}

export interface StepRecord {
  step: number;
  timestamp: string;
  action: string;
  args: Record<string, unknown>;
  reason: string;
  assistant_text?: string;
  result: string;
  status: string;
  thumbnail: string;
  input_tokens: number;
  output_tokens: number;
  duration_ms?: number;
  stage_timings_ms?: Record<string, number>;
  target_control_name?: string;
  target_control_type?: string;
  undo?: UndoInfo;
}

export interface HighlightInfo {
  x: number;
  y: number;
  width: number;
  height: number;
  label: string;
  show_only?: boolean;
}

export interface CloudPayloadInfo {
  step: number;
  provider: string;
  model: string;
  sending_screenshot: boolean;
  controls_count: number;
  active_window: string;
  passwords_masked: number;
}

export interface PendingConfirmation {
  confirmation_id: string;
  step: number;
  action: string;
  args: Record<string, unknown>;
  category: string;
  reason: string;
}

export interface TaskState {
  task_id: string;
  task_text: string;
  executor: ExecutorType;
  provider: ProviderType;
  model: string;
  max_steps: number;
  max_duration_seconds: number;
  status: string;
  summary: string;
  error: string;
  created_at: string;
  finished_at: string;
  token_usage: TokenUsage;
  est_cost_usd?: number;
  pending_confirmation: PendingConfirmation | null;
  steps: StepRecord[];
}

export interface RuntimeSettings {
  executor: ExecutorType;
  llm_provider: ProviderType;
  available_providers?: ProviderType[];
  llm_model: string;
  openrouter_model: string;
  openrouter_base_url?: string;
  local_model_id?: string;
  max_steps: number;
  max_duration_seconds: number;
  screenshot_max_width: number;
  history_screenshots: number;
  has_openrouter_key: boolean;
  transcribe_available: boolean;
  blocked_apps: string[];
  voice_language?: VoiceLanguage;
  wake_word_enabled?: boolean;
  wake_word?: string;
  push_to_talk?: boolean;
  privacy_mask_passwords?: boolean;
  local_only_apps?: string;
  local_only_app_list?: string[];
  speak_replies?: boolean;
  show_me_how?: boolean;
  strong_openrouter_model?: string;
  input_cost_per_m?: number;
  output_cost_per_m?: number;
  daily_spend_limit_usd?: number;
  offline_only?: boolean;
  screenshot_on_demand?: boolean;
  stream_actions?: boolean;
}

export interface WsEvent {
  type:
    | 'connected'
    | 'pong'
    | 'transcript'
    | 'step_started'
    | 'screenshot'
    | 'action'
    | 'confirmation_request'
    | 'highlight'
    | 'cloud_payload'
    | 'done'
    | 'error';
  task_id?: string;
  timestamp?: string;
  active_task?: TaskState | null;
  text?: string;
  step?: number;
  width?: number;
  height?: number;
  x?: number;
  y?: number;
  label?: string;
  show_only?: boolean;
  provider?: string;
  model?: string;
  sending_screenshot?: boolean;
  controls_count?: number;
  active_window?: string;
  passwords_masked?: number;
  thumbnail?: string;
  action?: string;
  args?: Record<string, unknown>;
  reason?: string;
  assistant_text?: string;
  result?: string;
  status?: string;
  summary?: string;
  error?: string;
  message?: string;
  token_usage?: TokenUsage;
  duration_ms?: number;
  undo?: UndoInfo;
  confirmation_id?: string;
  category?: string;
}
