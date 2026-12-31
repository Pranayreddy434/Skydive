import { CommonModule } from '@angular/common';
import { Component, HostListener, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterOutlet } from '@angular/router';
import { VoiceDeskStore } from './services/voicedesk-store.service';

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterOutlet],
  templateUrl: './app.html',
  styleUrl: './app.css',
})
export class App {
  readonly store = inject(VoiceDeskStore);
  private lastEscapeAt = 0;

  setupApiKey = '';
  setupModel = '';
  readonly setupError = signal('');
  readonly setupSaving = signal(false);

  constructor() {
    this.store.init();
  }

  needsApiKeySetup(): boolean {
    const s = this.store.settings();
    if (!s) {
      return false;
    }
    return s.llm_provider === 'openrouter' && !s.has_openrouter_key;
  }

  async onAcceptPrivacy(): Promise<void> {
    if (this.needsApiKeySetup() && this.setupApiKey.trim()) {
      await this.saveSetupAndStart();
      return;
    }
    this.store.acceptPrivacy();
  }

  async saveSetupAndStart(): Promise<void> {
    this.setupError.set('');
    this.setupSaving.set(true);
    try {
      await this.store.saveFirstRunSetup(this.setupApiKey, this.setupModel);
      // Clear key from browser memory immediately after saving to backend DPAPI storage
      this.setupApiKey = '';
      this.store.acceptPrivacy();
    } catch (err: any) {
      this.setupError.set(err?.error?.detail ?? String(err));
    } finally {
      this.setupSaving.set(false);
    }
  }

  // Skydive-style instant takeover: double-tap Escape to abort immediately
  @HostListener('window:keydown.escape')
  onEscape(): void {
    const now = Date.now();
    if (now - this.lastEscapeAt < 650 && this.store.isRunning()) {
      void this.store.stopActiveTask();
      this.lastEscapeAt = 0;
      return;
    }
    this.lastEscapeAt = now;
  }

  formatConfirmArgs(args: Record<string, unknown>): string {
    return JSON.stringify(args ?? {}, null, 2);
  }
}
