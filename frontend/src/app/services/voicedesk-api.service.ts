import { HttpClient } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { RuntimeSettings, TaskState } from '../models';

@Injectable({ providedIn: 'root' })
export class VoiceDeskApiService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = '/api';

  getHealth(): Promise<{ status: string; executor: string; provider: string; model_configured: boolean }> {
    return firstValueFrom(this.http.get<any>(`${this.baseUrl}/health`));
  }

  getSettings(): Promise<RuntimeSettings> {
    return firstValueFrom(this.http.get<RuntimeSettings>(`${this.baseUrl}/settings`));
  }

  updateSettings(patch: Partial<Pick<RuntimeSettings, 'executor' | 'llm_provider' | 'llm_model' | 'openrouter_model' | 'local_model_id' | 'max_steps' | 'max_duration_seconds' | 'screenshot_max_width'>>): Promise<RuntimeSettings> {
    return firstValueFrom(this.http.patch<RuntimeSettings>(`${this.baseUrl}/settings`, patch));
  }

  startTask(task: string): Promise<TaskState> {
    return firstValueFrom(this.http.post<TaskState>(`${this.baseUrl}/tasks`, { task }));
  }

  getTask(taskId: string): Promise<TaskState> {
    return firstValueFrom(this.http.get<TaskState>(`${this.baseUrl}/tasks/${taskId}`));
  }

  stopTask(taskId: string): Promise<{ task_id: string; stopping: boolean; status: string }> {
    return firstValueFrom(this.http.post<any>(`${this.baseUrl}/tasks/${taskId}/stop`, {}));
  }

  confirmAction(taskId: string, confirmationId: string, approved: boolean): Promise<any> {
    return firstValueFrom(
      this.http.post(`${this.baseUrl}/tasks/${taskId}/confirm`, {
        confirmation_id: confirmationId,
        approved,
      })
    );
  }

  transcribeAudio(audioBlob: Blob): Promise<{ text: string }> {
    const formData = new FormData();
    formData.append('file', audioBlob, 'recording.webm');
    return firstValueFrom(this.http.post<{ text: string }>(`${this.baseUrl}/transcribe`, formData));
  }
}
