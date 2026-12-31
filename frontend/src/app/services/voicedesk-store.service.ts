import { computed, inject, Injectable, signal } from '@angular/core';
import { PendingConfirmation, RuntimeSettings, StepRecord, TaskState, TokenUsage, WsEvent } from '../models';
import { VoiceDeskApiService } from './voicedesk-api.service';
import { VoiceDeskWsService } from './voicedesk-ws.service';

const PRIVACY_KEY = 'voicedesk_privacy_accepted_v1';

@Injectable({ providedIn: 'root' })
export class VoiceDeskStore {
  private readonly api = inject(VoiceDeskApiService);
  private readonly ws = inject(VoiceDeskWsService);

  readonly wsState = this.ws.connectionState;
  readonly settings = signal<RuntimeSettings | null>(null);
  readonly privacyAccepted = signal<boolean>(this.readPrivacyAccepted());

  readonly currentTaskId = signal<string>('');
  readonly transcript = signal<string>('');
  readonly taskStatus = signal<string>('idle');
  readonly taskSummary = signal<string>('');
  readonly taskError = signal<string>('');
  readonly steps = signal<StepRecord[]>([]);
  readonly tokenUsage = signal<TokenUsage>({ input_tokens: 0, output_tokens: 0, total_tokens: 0 });
  readonly pendingConfirmation = signal<PendingConfirmation | null>(null);
  readonly latestThumbnail = signal<string>('');
  readonly uiMessage = signal<string>('');

  readonly isRunning = computed(() => {
    const s = this.taskStatus();
    return s === 'queued' || s === 'running' || s === 'waiting_confirmation';
  });

  private initialized = false;
  private settingsInFlight: Promise<void> | null = null;
  private stepThumbnails = new Map<number, string>();

  init(): void {
    if (this.initialized) {
      return;
    }
    this.initialized = true;
    this.ws.subscribe((event) => this.handleWsEvent(event));
    this.ws.connect();
    void this.loadSettings();
  }

  acceptPrivacy(): void {
    this.privacyAccepted.set(true);
    try {
      localStorage.setItem(PRIVACY_KEY, '1');
    } catch {
      // Ignore storage errors
    }
    this.onPrivacyAccepted?.();
  }

  private onPrivacyAccepted: (() => void) | null = null;

  registerPrivacyAcceptedHook(cb: () => void): void {
    this.onPrivacyAccepted = cb;
  }

  async loadSettings(force = false): Promise<void> {
    if (!force && this.settings()) {
      return;
    }
    if (this.settingsInFlight) {
      return this.settingsInFlight;
    }
    this.settingsInFlight = (async () => {
      try {
        const s = await this.api.getSettings();
        this.settings.set(s);
      } catch {
        // Backend might still be starting up; WS reconnect handles status
      } finally {
        this.settingsInFlight = null;
      }
    })();
    return this.settingsInFlight;
  }

  async saveSettings(
    patch: Partial<Pick<RuntimeSettings, 'executor' | 'llm_provider' | 'llm_model' | 'openrouter_model' | 'local_model_id' | 'max_steps' | 'max_duration_seconds' | 'screenshot_max_width'>>
  ): Promise<RuntimeSettings> {
    const updated = await this.api.updateSettings(patch);
    this.settings.set(updated);
    return updated;
  }

  async startTask(text: string): Promise<void> {
    const cleaned = text.trim();
    if (!cleaned) {
      return;
    }
    this.uiMessage.set('');
    this.taskError.set('');
    this.taskSummary.set('');
    this.pendingConfirmation.set(null);
    this.stepThumbnails.clear();
    this.steps.set([]);
    this.latestThumbnail.set('');
    this.transcript.set(cleaned);
    this.taskStatus.set('queued');
    this.tokenUsage.set({ input_tokens: 0, output_tokens: 0, total_tokens: 0 });

    try {
      const state = await this.api.startTask(cleaned);
      this.applyTaskSnapshot(state);
    } catch (err: any) {
      const detail = err?.error?.detail ?? String(err);
      this.taskStatus.set('failed');
      this.taskError.set(detail);
    }
  }

  async stopActiveTask(): Promise<void> {
    const id = this.currentTaskId();
    if (!id) {
      return;
    }
    try {
      await this.api.stopTask(id);
      this.uiMessage.set('Stop signal sent...');
      this.pendingConfirmation.set(null);
    } catch (err: any) {
      this.taskError.set(err?.error?.detail ?? String(err));
    }
  }

  async resolveConfirmation(approved: boolean): Promise<void> {
    const pending = this.pendingConfirmation();
    const id = this.currentTaskId();
    if (!pending || !id) {
      return;
    }
    this.pendingConfirmation.set(null);
    try {
      await this.api.confirmAction(id, pending.confirmation_id, approved);
    } catch (err: any) {
      this.taskError.set(err?.error?.detail ?? String(err));
    }
  }

  private handleWsEvent(event: WsEvent): void {
    switch (event.type) {
      case 'connected':
        if (event.active_task) {
          this.applyTaskSnapshot(event.active_task);
        }
        if (!this.settings()) {
          void this.loadSettings();
        }
        break;
      case 'transcript':
        if (event.task_id) {
          this.currentTaskId.set(event.task_id);
        }
        this.transcript.set(event.text ?? '');
        this.taskStatus.set('running');
        break;
      case 'step_started':
        if (event.task_id && !this.currentTaskId()) {
          this.currentTaskId.set(event.task_id);
        }
        this.taskStatus.set('running');
        break;
      case 'screenshot':
        if (event.step !== undefined && event.thumbnail) {
          this.stepThumbnails.set(event.step, event.thumbnail);
          this.latestThumbnail.set(event.thumbnail);
        }
        break;
      case 'action': {
        const stepNum = event.step ?? this.steps().length + 1;
        const thumb = this.stepThumbnails.get(stepNum) ?? this.latestThumbnail();
        const item: StepRecord = {
          step: stepNum,
          timestamp: event.timestamp ?? new Date().toISOString(),
          action: event.action ?? 'action',
          args: event.args ?? {},
          reason: event.reason ?? '',
          assistant_text: event.assistant_text ?? '',
          result: event.result ?? '',
          status: event.status ?? 'ok',
          thumbnail: thumb,
          input_tokens: 0,
          output_tokens: 0,
        };
        this.steps.update((prev) => {
          const filtered = prev.filter((s) => s.step !== stepNum);
          return [...filtered, item].sort((a, b) => a.step - b.step);
        });
        if (event.token_usage) {
          this.tokenUsage.set(event.token_usage);
        }
        break;
      }
      case 'confirmation_request':
        this.taskStatus.set('waiting_confirmation');
        this.pendingConfirmation.set({
          confirmation_id: event.confirmation_id ?? '',
          step: event.step ?? 0,
          action: event.action ?? '',
          args: event.args ?? {},
          category: event.category ?? 'sensitive',
          reason: event.reason ?? 'Approval required before executing this action.',
        });
        break;
      case 'error':
        this.taskError.set(event.message ?? 'An error occurred.');
        break;
      case 'done':
        this.pendingConfirmation.set(null);
        this.taskStatus.set(event.status ?? 'completed');
        this.taskSummary.set(event.summary ?? '');
        if (event.error) {
          this.taskError.set(event.error);
        }
        if (event.token_usage) {
          this.tokenUsage.set(event.token_usage);
        }
        this.uiMessage.set('');
        break;
      default:
        break;
    }
  }

  private applyTaskSnapshot(state: TaskState): void {
    this.currentTaskId.set(state.task_id);
    this.transcript.set(state.task_text);
    this.taskStatus.set(state.status);
    this.taskSummary.set(state.summary);
    this.taskError.set(state.error);
    this.steps.set(state.steps ?? []);
    this.tokenUsage.set(state.token_usage);
    this.pendingConfirmation.set(state.pending_confirmation);
    const lastWithThumb = [...(state.steps ?? [])].reverse().find((s) => s.thumbnail);
    if (lastWithThumb) {
      this.latestThumbnail.set(lastWithThumb.thumbnail);
    }
  }

  private readPrivacyAccepted(): boolean {
    try {
      return localStorage.getItem(PRIVACY_KEY) === '1';
    } catch {
      return false;
    }
  }
}
