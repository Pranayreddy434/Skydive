import { CommonModule } from '@angular/common';
import { Component, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { ExecutorType, ProviderType } from '../models';
import { VoiceDeskStore } from '../services/voicedesk-store.service';

@Component({
  selector: 'app-settings-page',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink],
  template: `
    <section class="card settings-card">
      <div class="settings-top">
        <a routerLink="/" class="btn">← Back to Voice Bar</a>
      </div>
      <h1>Settings</h1>
      <p class="muted">
        Configure which device VoiceDesk controls, your OpenRouter or local Hugging Face model, and safety limits.
        API keys stay in <code>.env</code> on the backend and are never exposed to the browser.
      </p>

      <form class="form-grid" (ngSubmit)="save()">
        <label class="field">
          <span>Executor (Target Device)</span>
          <select name="executor" [(ngModel)]="executor">
            <option value="windows">Windows Desktop (local)</option>
            <option value="android">Android Device (via ADB)</option>
          </select>
        </label>

        <label class="field">
          <span>Active LLM Provider</span>
          <select name="provider" [(ngModel)]="llmProvider">
            <option value="openrouter">OpenRouter (Any Vision Model)</option>
            <option value="local_hf">Local Hugging Face (Offline)</option>
          </select>
          <span class="hint">
            Switching here uses the matching model ID below automatically.
          </span>
        </label>

        <label class="field">
          <span>OpenRouter Model ID</span>
          <input
            type="text"
            name="openrouterModel"
            [(ngModel)]="openrouterModel"
            placeholder="e.g. openai/gpt-4o-mini or google/gemini-2.5-flash"
          />
          <span class="hint">
            OPENROUTER_API_KEY:
            @if (store.settings()?.has_openrouter_key) {
              <strong class="ok-text">Configured</strong>
            } @else {
              <strong class="warn-text">Missing in .env</strong>
            }
          </span>
        </label>

        <label class="field">
          <span>Local Hugging Face Model ID</span>
          <input
            type="text"
            name="localModelId"
            [(ngModel)]="localModelId"
            placeholder="e.g. showlab/ShowUI-2B"
          />
          <span class="hint">Runs locally with zero external API calls once cached.</span>
        </label>

        <label class="field">
          <span>Max Steps per Task</span>
          <input type="number" name="maxSteps" [(ngModel)]="maxSteps" min="1" max="200" />
        </label>

        <label class="field">
          <span>Screenshot Max Width (px)</span>
          <input
            type="number"
            name="maxWidth"
            [(ngModel)]="screenshotMaxWidth"
            min="320"
            max="3840"
            step="64"
          />
          <span class="hint">Default 1280px balances text clarity and API cost.</span>
        </label>

        <label class="field">
          <span>Max Duration (seconds)</span>
          <input
            type="number"
            name="maxDuration"
            [(ngModel)]="maxDurationSeconds"
            min="10"
            max="3600"
          />
        </label>

        <div class="field full">
          <span>Blocked Apps / Window Titles (from .env)</span>
          <div class="blocked-list">
            @for (item of store.settings()?.blocked_apps ?? []; track item) {
              <span class="badge blocked">{{ item }}</span>
            }
          </div>
        </div>

        <div class="actions full">
          <button type="submit" class="btn btn-primary" [disabled]="saving()">
            {{ saving() ? 'Saving...' : 'Save Settings' }}
          </button>
          @if (savedMessage()) {
            <span class="ok-text">{{ savedMessage() }}</span>
          }
          @if (errorMessage()) {
            <span class="err-text">{{ errorMessage() }}</span>
          }
        </div>
      </form>
    </section>
  `,
  styles: `
    .settings-card {
      max-width: 720px;
      margin: 1.5rem auto;
    }

    .settings-top {
      margin-bottom: 1rem;
    }

    h1 {
      margin: 0 0 0.35rem;
    }

    .form-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 1rem 1.25rem;
      margin-top: 1.25rem;
    }

    .field {
      display: flex;
      flex-direction: column;
      gap: 0.4rem;
      font-weight: 600;
      font-size: 0.9rem;
    }

    .field.full {
      grid-column: 1 / -1;
    }

    .field input,
    .field select {
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--bg-elevated);
      color: var(--text);
      padding: 0.65rem 0.8rem;
      font-weight: 400;
      outline: none;
    }

    .field input:focus,
    .field select:focus {
      border-color: var(--accent);
    }

    .hint {
      font-size: 0.78rem;
      font-weight: 400;
      color: var(--text-muted);
    }

    .blocked-list {
      display: flex;
      flex-wrap: wrap;
      gap: 0.4rem;
      padding: 0.65rem;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--bg-elevated);
    }

    .actions {
      display: flex;
      align-items: center;
      gap: 1rem;
      margin-top: 0.5rem;
    }

    .ok-text {
      color: #86efac;
      font-size: 0.88rem;
    }

    .warn-text {
      color: #fcd34d;
    }

    .err-text {
      color: #fca5a5;
      font-size: 0.88rem;
    }

    @media (max-width: 680px) {
      .form-grid {
        grid-template-columns: 1fr;
      }
    }
  `,
})
export class SettingsPageComponent {
  readonly store = inject(VoiceDeskStore);

  executor: ExecutorType = 'windows';
  llmProvider: ProviderType = 'openrouter';
  openrouterModel = '';
  localModelId = '';
  maxSteps = 25;
  maxDurationSeconds = 300;
  screenshotMaxWidth = 1280;

  readonly saving = signal(false);
  readonly savedMessage = signal('');
  readonly errorMessage = signal('');

  constructor() {
    void this.store.loadSettings();
    effect(() => {
      const s = this.store.settings();
      if (!s) {
        return;
      }
      this.executor = s.executor;
      this.llmProvider = s.llm_provider;
      this.openrouterModel = s.openrouter_model;
      this.localModelId = s.local_model_id ?? '';
      this.maxSteps = s.max_steps;
      this.maxDurationSeconds = s.max_duration_seconds;
      this.screenshotMaxWidth = s.screenshot_max_width;
    });
  }

  async save(): Promise<void> {
    this.saving.set(true);
    this.savedMessage.set('');
    this.errorMessage.set('');
    try {
      await this.store.saveSettings({
        executor: this.executor,
        llm_provider: this.llmProvider,
        openrouter_model: this.openrouterModel.trim(),
        local_model_id: this.localModelId.trim(),
        max_steps: Number(this.maxSteps),
        max_duration_seconds: Number(this.maxDurationSeconds),
        screenshot_max_width: Number(this.screenshotMaxWidth),
      });
      this.savedMessage.set('Settings saved.');
    } catch (err: any) {
      this.errorMessage.set(err?.error?.detail ?? String(err));
    } finally {
      this.saving.set(false);
    }
  }
}
