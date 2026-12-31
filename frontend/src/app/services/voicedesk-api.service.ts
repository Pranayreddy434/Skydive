import { HttpClient, HttpHeaders } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { Routine, RuntimeSettings, TaskState } from '../models';

const TOKEN_STORAGE_KEY = 'voicedesk_auth_token';

@Injectable({ providedIn: 'root' })
export class VoiceDeskApiService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = '/api';

  private requestOptions(): { withCredentials: boolean; headers?: HttpHeaders } {
    const token = this.readSessionToken();
    if (token) {
      return {
        withCredentials: true,
        headers: new HttpHeaders({ 'X-VoiceDesk-Token': token }),
      };
    }
    return { withCredentials: true };
  }

  private readSessionToken(): string {
    try {
      return sessionStorage.getItem(TOKEN_STORAGE_KEY) || '';
    } catch {
      return '';
    }
  }

  getHealth(): Promise<{ status: string; executor: string; provider: string; model_configured: boolean }> {
    return firstValueFrom(this.http.get<any>(`${this.baseUrl}/health`, this.requestOptions()));
  }

  getSettings(): Promise<RuntimeSettings> {
    return firstValueFrom(this.http.get<RuntimeSettings>(`${this.baseUrl}/settings`, this.requestOptions()));
  }

  updateSettings(
    patch: Partial<
      Pick<
        RuntimeSettings,
        | 'executor'
        | 'llm_provider'
        | 'llm_model'
        | 'openrouter_model'
        | 'local_model_id'
        | 'max_steps'
        | 'max_duration_seconds'
        | 'screenshot_max_width'
        | 'voice_language'
        | 'wake_word_enabled'
        | 'wake_word'
        | 'push_to_talk'
        | 'privacy_mask_passwords'
        | 'local_only_apps'
        | 'speak_replies'
        | 'show_me_how'
        | 'strong_openrouter_model'
        | 'input_cost_per_m'
        | 'output_cost_per_m'
        | 'daily_spend_limit_usd'
        | 'offline_only'
        | 'screenshot_on_demand'
        | 'stream_actions'
      >
    >
  ): Promise<RuntimeSettings> {
    return firstValueFrom(this.http.patch<RuntimeSettings>(`${this.baseUrl}/settings`, patch, this.requestOptions()));
  }

  getSpend(): Promise<{ spent_today_usd: number; daily_limit_usd: number; limit_reached: boolean }> {
    return firstValueFrom(this.http.get<any>(`${this.baseUrl}/spend`, this.requestOptions()));
  }

  saveFirstRunSetup(payload: {
    openrouter_api_key: string;
    openrouter_model: string;
    llm_provider?: 'openrouter' | 'local_hf';
  }): Promise<RuntimeSettings> {
    return firstValueFrom(this.http.post<RuntimeSettings>(`${this.baseUrl}/setup`, payload, this.requestOptions()));
  }

  exchangeLaunchCode(code: string): Promise<{ authenticated: boolean }> {
    return firstValueFrom(
      this.http.post<{ authenticated: boolean }>(`${this.baseUrl}/auth/exchange`, { code }, this.requestOptions())
    );
  }

  sendCorrection(taskId: string, text: string): Promise<{ task_id: string; accepted: boolean; text: string }> {
    return firstValueFrom(
      this.http.post<any>(`${this.baseUrl}/tasks/${taskId}/correct`, { text }, this.requestOptions())
    );
  }

  listTasks(): Promise<TaskState[]> {
    return firstValueFrom(this.http.get<TaskState[]>(`${this.baseUrl}/tasks`, this.requestOptions()));
  }

  replayTask(taskId: string): Promise<TaskState> {
    return firstValueFrom(this.http.post<TaskState>(`${this.baseUrl}/tasks/${taskId}/replay`, {}, this.requestOptions()));
  }

  undoStep(taskId: string, step: number): Promise<{ undone: boolean; label: string }> {
    return firstValueFrom(
      this.http.post<{ undone: boolean; label: string }>(
        `${this.baseUrl}/tasks/${taskId}/steps/${step}/undo`,
        {},
        this.requestOptions()
      )
    );
  }

  listRoutines(): Promise<Routine[]> {
    return firstValueFrom(this.http.get<Routine[]>(`${this.baseUrl}/routines`, this.requestOptions()));
  }

  saveRoutine(name: string, taskId: string): Promise<Routine> {
    return firstValueFrom(
      this.http.post<Routine>(`${this.baseUrl}/routines`, { name, task_id: taskId }, this.requestOptions())
    );
  }

  deleteRoutine(name: string): Promise<{ deleted: boolean }> {
    return firstValueFrom(
      this.http.delete<{ deleted: boolean }>(`${this.baseUrl}/routines/${encodeURIComponent(name)}`, this.requestOptions())
    );
  }

  runRoutine(name: string): Promise<TaskState> {
    return firstValueFrom(
      this.http.post<TaskState>(`${this.baseUrl}/routines/${encodeURIComponent(name)}/run`, {}, this.requestOptions())
    );
  }

  pairAndroid(hostPort: string, pairingCode: string): Promise<{ ok: boolean; message: string }> {
    return firstValueFrom(
      this.http.post<{ ok: boolean; message: string }>(
        `${this.baseUrl}/android/pair`,
        { host_port: hostPort, pairing_code: pairingCode },
        this.requestOptions()
      )
    );
  }

  connectAndroid(hostPort: string): Promise<{ ok: boolean; message: string }> {
    return firstValueFrom(
      this.http.post<{ ok: boolean; message: string }>(
        `${this.baseUrl}/android/connect`,
        { host_port: hostPort },
        this.requestOptions()
      )
    );
  }

  startTask(task: string): Promise<TaskState> {
    return firstValueFrom(this.http.post<TaskState>(`${this.baseUrl}/tasks`, { task }, this.requestOptions()));
  }

  getTask(taskId: string): Promise<TaskState> {
    return firstValueFrom(this.http.get<TaskState>(`${this.baseUrl}/tasks/${taskId}`, this.requestOptions()));
  }

  stopTask(taskId: string): Promise<{ task_id: string; stopping: boolean; status: string }> {
    return firstValueFrom(this.http.post<any>(`${this.baseUrl}/tasks/${taskId}/stop`, {}, this.requestOptions()));
  }

  confirmAction(taskId: string, confirmationId: string, approved: boolean): Promise<any> {
    return firstValueFrom(
      this.http.post(
        `${this.baseUrl}/tasks/${taskId}/confirm`,
        {
          confirmation_id: confirmationId,
          approved,
        },
        this.requestOptions()
      )
    );
  }

  transcribeAudio(audioBlob: Blob): Promise<{ text: string }> {
    const formData = new FormData();
    formData.append('file', audioBlob, 'recording.webm');
    return firstValueFrom(this.http.post<{ text: string }>(`${this.baseUrl}/transcribe`, formData, this.requestOptions()));
  }
}
