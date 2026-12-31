import { CommonModule } from '@angular/common';
import { Component, HostListener, inject } from '@angular/core';
import { RouterOutlet } from '@angular/router';
import { VoiceDeskStore } from './services/voicedesk-store.service';

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [CommonModule, RouterOutlet],
  templateUrl: './app.html',
  styleUrl: './app.css',
})
export class App {
  readonly store = inject(VoiceDeskStore);
  private lastEscapeAt = 0;

  constructor() {
    this.store.init();
  }

  onAcceptPrivacy(): void {
    this.store.acceptPrivacy();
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
