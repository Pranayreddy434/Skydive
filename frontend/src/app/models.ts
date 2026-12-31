export type ExecutorType = 'windows' | 'android';
export type ProviderType = 'openrouter' | 'local_hf';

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
    | 'done'
    | 'error';
  task_id?: string;
  timestamp?: string;
  active_task?: TaskState | null;
  text?: string;
  step?: number;
  width?: number;
  height?: number;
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
  confirmation_id?: string;
  category?: string;
}
