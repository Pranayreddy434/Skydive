import { CommonModule } from '@angular/common';
import { Component, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { ExecutorType, ProviderType, VoiceLanguage } from '../models';
import { VoiceDeskApiService } from '../services/voicedesk-api.service';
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

        <label class="field">
          <span>Voice Language</span>
          <select name="voiceLanguage" [(ngModel)]="voiceLanguage">
            <option value="en-US">English (US)</option>
            <option value="en-IN">English (India)</option>
            <option value="te-IN">Telugu (తెలుగు)</option>
            <option value="hi-IN">Hindi (हिन्दी)</option>
          </select>
          <span class="hint">Spoken "stop" / "ఆపు" / "रुको" always works.</span>
        </label>

        <label class="field">
          <span>Wake Word Phrase</span>
          <input
            type="text"
            name="wakeWord"
            [(ngModel)]="wakeWord"
            placeholder="hey desk"
          />
          <label class="check-row">
            <input type="checkbox" name="wakeWordEnabled" [(ngModel)]="wakeWordEnabled" />
            <span>Require wake word before commands</span>
          </label>
        </label>

        <label class="field">
          <span>Input Mode</span>
          <label class="check-row">
            <input type="checkbox" name="pushToTalk" [(ngModel)]="pushToTalk" />
            <span>Enable Push-to-Talk (hold Space or PTT button)</span>
          </label>
        </label>

        <label class="field">
          <span>Privacy Mode</span>
          <label class="check-row">
            <input type="checkbox" name="privacyMaskPasswords" [(ngModel)]="privacyMaskPasswords" />
            <span>Mask password fields before screenshots leave PC</span>
          </label>
          <label class="check-row">
            <input type="checkbox" name="offlineOnly" [(ngModel)]="offlineOnly" />
            <span>Offline-only mode (never call cloud models)</span>
          </label>
        </label>

        <label class="field">
          <span>Assistant Modes</span>
          <label class="check-row">
            <input type="checkbox" name="speakReplies" [(ngModel)]="speakReplies" />
            <span>Speak replies &amp; confirmation questions aloud (TTS)</span>
          </label>
          <label class="check-row">
            <input type="checkbox" name="showMeHow" [(ngModel)]="showMeHow" />
            <span>Show me how mode (point at target without clicking)</span>
          </label>
        </label>

        <label class="field">
          <span>Speed Options</span>
          <label class="check-row">
            <input type="checkbox" name="screenshotOnDemand" [(ngModel)]="screenshotOnDemand" />
            <span>Send screenshot only when control list is not enough</span>
          </label>
          <label class="check-row">
            <input type="checkbox" name="streamActions" [(ngModel)]="streamActions" />
            <span>Stream model actions (act on first complete action)</span>
          </label>
        </label>

        <label class="field">
          <span>Strong Fallback Model ID (optional)</span>
          <input
            type="text"
            name="strongOpenrouterModel"
            [(ngModel)]="strongOpenrouterModel"
            placeholder="Used only after a failure on the primary model"
          />
        </label>

        <label class="field">
          <span>Daily Spending Limit (USD, 0 = off)</span>
          <input type="number" name="dailySpendLimitUsd" [(ngModel)]="dailySpendLimitUsd" min="0" step="0.05" />
          <span class="hint">Spent today: \${{ store.spentTodayUsd() | number:'1.4-4' }}</span>
        </label>

        <label class="field">
          <span>Input / Output Price per 1M Tokens ($)</span>
          <div class="wireless-row">
            <input type="number" name="inputCostPerM" [(ngModel)]="inputCostPerM" min="0" step="0.01" placeholder="Input $" />
            <input type="number" name="outputCostPerM" [(ngModel)]="outputCostPerM" min="0" step="0.01" placeholder="Output $" />
          </div>
        </label>

        <label class="field full">
          <span>Local-Only Apps (never sent to cloud models)</span>
          <input
            type="text"
            name="localOnlyApps"
            [(ngModel)]="localOnlyApps"
            placeholder="e.g. notepad,keepass,outlook"
          />
          <span class="hint">Comma-separated window title substrings routed exclusively to <code>local_hf</code>.</span>
        </label>

        <div class="field full wireless-box">
          <span>Android Wireless Debugging (ADB Pair &amp; Connect)</span>
          <div class="wireless-row">
            <input
              type="text"
              name="adbPairHost"
              [(ngModel)]="adbPairHost"
              placeholder="Pairing host:port (e.g. 192.168.1.42:37123)"
            />
            <input
              type="text"
              name="adbPairCode"
              [(ngModel)]="adbPairCode"
              placeholder="6-digit code"
            />
            <button type="button" class="btn" (click)="pairAndroid()" [disabled]="pairing()">Pair</button>
          </div>
          <div class="wireless-row">
            <input
              type="text"
              name="adbConnectHost"
              [(ngModel)]="adbConnectHost"
              placeholder="Connect host:port (e.g. 192.168.1.42:5555)"
            />
            <button type="button" class="btn" (click)="connectAndroid()" [disabled]="pairing()">Connect</button>
          </div>
          @if (adbMessage()) {
            <span class="hint">{{ adbMessage() }}</span>
          }
        </div>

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

    .check-row {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      font-weight: 400;
      font-size: 0.86rem;
      cursor: pointer;
    }

    .wireless-box {
      padding: 0.85rem;
      border: 1px solid var(--border);
      border-radius: 12px;
      background: rgba(255, 255, 255, 0.02);
    }

    .wireless-row {
      display: flex;
      gap: 0.5rem;
      flex-wrap: wrap;
      margin-top: 0.4rem;
    }

    .wireless-row input {
      flex: 1;
      min-width: 170px;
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
  private readonly api = inject(VoiceDeskApiService);

  executor: ExecutorType = 'windows';
  llmProvider: ProviderType = 'openrouter';
  openrouterModel = '';
  localModelId = '';
  maxSteps = 25;
  maxDurationSeconds = 300;
  screenshotMaxWidth = 1280;
  voiceLanguage: VoiceLanguage = 'en-US';
  wakeWordEnabled = false;
  wakeWord = 'hey desk';
  pushToTalk = false;
  privacyMaskPasswords = true;
  localOnlyApps = '';
  speakReplies = false;
  showMeHow = false;
  strongOpenrouterModel = '';
  inputCostPerM = 0;
  outputCostPerM = 0;
  dailySpendLimitUsd = 0;
  offlineOnly = false;
  screenshotOnDemand = true;
  streamActions = false;

  adbPairHost = '';
  adbPairCode = '';
  adbConnectHost = '';

  readonly saving = signal(false);
  readonly pairing = signal(false);
  readonly adbMessage = signal('');
  readonly savedMessage = signal('');
  readonly errorMessage = signal('');

  constructor() {
    void this.store.loadSettings();
    void this.store.loadSpend();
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
      this.voiceLanguage = s.voice_language ?? 'en-US';
      this.wakeWordEnabled = Boolean(s.wake_word_enabled);
      this.wakeWord = s.wake_word ?? 'hey desk';
      this.pushToTalk = Boolean(s.push_to_talk);
      this.privacyMaskPasswords = s.privacy_mask_passwords !== false;
      this.localOnlyApps = s.local_only_apps ?? '';
      this.speakReplies = Boolean(s.speak_replies);
      this.showMeHow = Boolean(s.show_me_how);
      this.strongOpenrouterModel = s.strong_openrouter_model ?? '';
      this.inputCostPerM = Number(s.input_cost_per_m ?? 0);
      this.outputCostPerM = Number(s.output_cost_per_m ?? 0);
      this.dailySpendLimitUsd = Number(s.daily_spend_limit_usd ?? 0);
      this.offlineOnly = Boolean(s.offline_only);
      this.screenshotOnDemand = s.screenshot_on_demand !== false;
      this.streamActions = Boolean(s.stream_actions);
    });
  }

  async pairAndroid(): Promise<void> {
    if (!this.adbPairHost.trim() || !this.adbPairCode.trim()) {
      this.adbMessage.set('Enter both host:port and the 6-digit pairing code.');
      return;
    }
    this.pairing.set(true);
    this.adbMessage.set('');
    try {
      const res = await this.api.pairAndroid(this.adbPairHost.trim(), this.adbPairCode.trim());
      this.adbMessage.set(res.message);
    } catch (err: any) {
      this.adbMessage.set(err?.error?.detail ?? String(err));
    } finally {
      this.pairing.set(false);
    }
  }

  async connectAndroid(): Promise<void> {
    if (!this.adbConnectHost.trim()) {
      this.adbMessage.set('Enter the device connect host:port (e.g. 192.168.1.42:5555).');
      return;
    }
    this.pairing.set(true);
    this.adbMessage.set('');
    try {
      const res = await this.api.connectAndroid(this.adbConnectHost.trim());
      this.adbMessage.set(res.message);
    } catch (err: any) {
      this.adbMessage.set(err?.error?.detail ?? String(err));
    } finally {
      this.pairing.set(false);
    }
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
        voice_language: this.voiceLanguage,
        wake_word_enabled: this.wakeWordEnabled,
        wake_word: this.wakeWord.trim() || 'hey desk',
        push_to_talk: this.pushToTalk,
        privacy_mask_passwords: this.privacyMaskPasswords,
        local_only_apps: this.localOnlyApps.trim(),
        speak_replies: this.speakReplies,
        show_me_how: this.showMeHow,
        strong_openrouter_model: this.strongOpenrouterModel.trim(),
        input_cost_per_m: Number(this.inputCostPerM),
        output_cost_per_m: Number(this.outputCostPerM),
        daily_spend_limit_usd: Number(this.dailySpendLimitUsd),
        offline_only: this.offlineOnly,
        screenshot_on_demand: this.screenshotOnDemand,
        stream_actions: this.streamActions,
      });
      this.savedMessage.set('Settings saved.');
    } catch (err: any) {
      this.errorMessage.set(err?.error?.detail ?? String(err));
    } finally {
      this.saving.set(false);
    }
  }
}
