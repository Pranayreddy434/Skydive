import { CommonModule } from '@angular/common';
import { Component, OnDestroy, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { VoiceInputService } from '../services/voice-input.service';
import { VoiceDeskStore } from '../services/voicedesk-store.service';

@Component({
  selector: 'app-control-page',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink],
  template: `
    <!-- Draggable Top-Center Floating Skydive Bar -->
    <div
      class="skydive-anchor"
      [style.transform]="'translate(' + offsetX() + 'px, ' + offsetY() + 'px)'"
    >
      <div
        class="skydive-bar"
        [class.listening]="voice.listening() && !store.isRunning()"
        [class.working]="store.isRunning()"
        [class.muted-state]="voice.muted()"
      >
        <!-- Drag handle (6-dot grip) -->
        <button
          type="button"
          class="icon-btn grip"
          (pointerdown)="startDrag($event)"
          title="Drag to move"
          aria-label="Drag floating bar"
        >
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <circle cx="5.5" cy="4" r="1.2" /><circle cx="10.5" cy="4" r="1.2" />
            <circle cx="5.5" cy="8" r="1.2" /><circle cx="10.5" cy="8" r="1.2" />
            <circle cx="5.5" cy="12" r="1.2" /><circle cx="10.5" cy="12" r="1.2" />
          </svg>
        </button>

        <!-- Live Waveform Pulse (mute/unmute, grant mic, or hold for push-to-talk) -->
        <button
          type="button"
          class="wave-btn"
          [class.listening]="voice.listening() && !store.isRunning()"
          [class.working]="store.isRunning()"
          [class.paused]="(voice.muted() || voice.needsUserGesture()) && !voice.pttActive()"
          (click)="handleMicToggle()"
          (pointerdown)="onMicPointerDown()"
          (pointerup)="onMicPointerUp()"
          (pointerleave)="onMicPointerUp()"
          [title]="voice.pushToTalk() ? 'Hold to speak (Push-to-Talk)' : (voice.needsUserGesture() ? 'Click once to allow microphone' : (voice.muted() ? 'Unmute' : 'Pause listening'))"
          aria-label="Toggle voice listening"
        >
          <span class="bar b1"></span>
          <span class="bar b2"></span>
          <span class="bar b3"></span>
          <span class="bar b4"></span>
        </button>

        <!-- Unified Voice Transcript / Seamless Text Input (no Run button!) -->
        <form class="bar-input-wrap" (ngSubmit)="submitText()">
          <input
            type="text"
            name="commandText"
            [(ngModel)]="commandText"
            [placeholder]="placeholderText()"
            autocomplete="off"
          />
        </form>

        <!-- Live WS status dot -->
        <span
          class="conn-dot"
          [ngClass]="store.wsState()"
          [title]="'Backend: ' + store.wsState()"
        ></span>

        <!-- Red Stop square (instant abort) -->
        <button
          type="button"
          class="stop-btn"
          [class.active]="store.isRunning()"
          [disabled]="!store.isRunning()"
          (click)="store.stopActiveTask()"
          title="Stop task (or double-tap Esc)"
          aria-label="Stop task"
        >
          <span class="stop-square"></span>
        </button>

        <!-- Toggle activity feed drawer -->
        <button
          type="button"
          class="icon-btn"
          [class.active]="drawerOpen()"
          (click)="drawerOpen.set(!drawerOpen())"
          title="Toggle live activity"
          aria-label="Toggle live activity"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M6 9l6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>

        <!-- History & Routines link -->
        <a routerLink="/history" class="icon-btn" title="History & Routines" aria-label="History and Routines">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path
              fill="none"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
              stroke-linejoin="round"
              d="M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5m4-1v5l3 2"
            />
          </svg>
        </a>

        <!-- Settings link -->
        <a routerLink="/settings" class="icon-btn" title="Settings" aria-label="Settings">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path
              fill="none"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
              stroke-linejoin="round"
              d="M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Zm7.4-2.5a7.7 7.7 0 0 0 .06-1 7.7 7.7 0 0 0-.06-1l2.06-1.6a.5.5 0 0 0 .12-.64l-1.95-3.38a.5.5 0 0 0-.61-.22l-2.43.98a7.4 7.4 0 0 0-1.73-1l-.37-2.58A.5.5 0 0 0 14 2h-3.9a.5.5 0 0 0-.5.42l-.37 2.58a7.4 7.4 0 0 0-1.73 1l-2.43-.98a.5.5 0 0 0-.61.22L2.51 8.62a.5.5 0 0 0 .12.64L4.69 10.86a7.7 7.7 0 0 0-.06 1c0 .34.02.67.06 1l-2.06 1.6a.5.5 0 0 0-.12.64l1.95 3.38a.5.5 0 0 0 .61.22l2.43-.98c.53.4 1.11.74 1.73 1l.37 2.58a.5.5 0 0 0 .5.42H14a.5.5 0 0 0 .5-.42l.37-2.58a7.4 7.4 0 0 0 1.73-1l2.43.98a.5.5 0 0 0 .61-.22l1.95-3.38a.5.5 0 0 0-.12-.64L19.4 13Z"
            />
          </svg>
        </a>
      </div>

      <!-- Thin live caption & cloud-payload disclosure ticker directly under the floating bar -->
      @if (voice.interimTranscript() || store.taskSummary() || store.taskError() || voice.voiceError() || (store.isRunning() && store.lastCloudPayload())) {
        <div class="sub-pill">
          @if (voice.interimTranscript()) {
            <span class="caption-live">“{{ voice.interimTranscript() }}”</span>
          } @else if (store.taskError()) {
            <span class="caption-err">{{ store.taskError() }}</span>
          } @else if (voice.voiceError()) {
            <span class="caption-warn">{{ voice.voiceError() }}</span>
          } @else if (store.isRunning() && store.lastCloudPayload(); as cp) {
            <span class="caption-live">
              Sending to {{ cp.model }}: {{ cp.sending_screenshot ? 'masked screenshot' : 'controls only' }} · {{ cp.controls_count }} controls
              @if (cp.passwords_masked > 0) { · {{ cp.passwords_masked }} pw masked }
            </span>
          } @else if (store.taskSummary()) {
            <span class="caption-ok">{{ store.taskSummary() }}</span>
          }
        </div>
      }

      <!-- Collapsible Live Step Drawer (Skydive-style compact overlay) -->
      @if (drawerOpen()) {
        <div class="drawer">
          <div class="drawer-head">
            <span class="drawer-title">
              <span class="badge" [ngClass]="store.taskStatus()">{{ store.taskStatus() }}</span>
              @if (store.transcript()) {
                <span class="drawer-task">“{{ store.transcript() }}”</span>
              }
            </span>
            <span class="muted drawer-meta">
              {{ store.steps().length }} steps · {{ store.tokenUsage().total_tokens }} tok
              @if (store.taskStatus() === 'completed' && store.currentTaskId()) {
                <button type="button" class="mini-save-btn" (click)="saveCurrentAsRoutine()">Save Routine</button>
              }
            </span>
          </div>

          @if (store.steps().length === 0) {
            <div class="drawer-empty muted">
              Just speak — e.g. “open Notepad and type hello” or “open Chrome”.
            </div>
          } @else {
            <ol class="step-list">
              @for (step of store.steps(); track step.step) {
                <li class="step-row">
                  <div class="step-info">
                    <div class="step-line">
                      <span class="step-num">{{ step.step }}</span>
                      <code>{{ step.action }}</code>
                      <span class="badge" [ngClass]="step.status">{{ step.status }}</span>
                    </div>
                    @if (step.reason) {
                      <div class="step-reason">{{ step.reason }}</div>
                    }
                    @if (step.result) {
                      <div class="step-result muted">{{ step.result }}</div>
                    }
                  </div>
                  @if (step.thumbnail) {
                    <button
                      type="button"
                      class="thumb"
                      (click)="previewImage.set(step.thumbnail)"
                      aria-label="Preview screenshot"
                    >
                      <img [src]="step.thumbnail" [alt]="'Step ' + step.step" />
                    </button>
                  }
                </li>
              }
            </ol>
          }
        </div>
      }
    </div>

    <!-- Ambient watermark on the empty desktop canvas -->
    @if (!drawerOpen()) {
      <div class="ambient-center">
        <div class="ambient-ring" [class.active]="voice.listening() || store.isRunning()"></div>
        <div class="ambient-label muted">
          @if (store.isRunning()) {
            Controlling screen…
          } @else if (voice.needsUserGesture()) {
            Click the waveform above once to enable mic
          } @else if (voice.muted()) {
            Paused — click waveform or type above
          } @else {
            Always listening — speak anywhere
          }
        </div>
      </div>
    }

    <!-- Screenshot Lightbox -->
    @if (previewImage()) {
      <div class="modal-backdrop" (click)="previewImage.set('')">
        <div class="lightbox-panel" (click)="$event.stopPropagation()">
          <div class="lightbox-head">
            <span>Screenshot</span>
            <button type="button" class="btn" (click)="previewImage.set('')">Close</button>
          </div>
          <div class="lightbox-img-wrap">
            <img [src]="previewImage()" alt="Screenshot preview" class="lightbox-img" />
            @if (store.lastHighlight(); as hl) {
              <div
                class="target-ring"
                [style.left.%]="(hl.x / (hl.width || 1)) * 100"
                [style.top.%]="(hl.y / (hl.height || 1)) * 100"
                [title]="hl.label"
              ></div>
            }
          </div>
        </div>
      </div>
    }
  `,
  styles: `
    .skydive-anchor {
      position: fixed;
      top: 1.15rem;
      left: 50%;
      margin-left: -320px;
      width: min(640px, calc(100vw - 1.5rem));
      z-index: 500;
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 0.55rem;
    }

    .skydive-bar {
      width: 100%;
      display: flex;
      align-items: center;
      gap: 0.45rem;
      padding: 0.42rem 0.55rem;
      border-radius: 999px;
      background: var(--glass);
      backdrop-filter: blur(26px) saturate(160%);
      -webkit-backdrop-filter: blur(26px) saturate(160%);
      border: 1px solid var(--glass-border);
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55), 0 0 0 1px rgba(255, 255, 255, 0.05) inset;
      transition: border-color 0.2s ease, box-shadow 0.2s ease;
    }

    .skydive-bar.listening {
      border-color: rgba(56, 189, 248, 0.48);
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55), 0 0 28px rgba(56, 189, 248, 0.22);
    }

    .skydive-bar.working {
      border-color: rgba(129, 140, 248, 0.55);
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.55), 0 0 32px rgba(99, 102, 241, 0.28);
    }

    .skydive-bar.muted-state {
      opacity: 0.82;
    }

    .icon-btn {
      width: 32px;
      height: 32px;
      border-radius: 50%;
      border: none;
      background: transparent;
      color: var(--text-muted);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      padding: 0;
      flex-shrink: 0;
      text-decoration: none;
      transition: background 0.14s ease, color 0.14s ease;
    }

    .icon-btn svg {
      width: 17px;
      height: 17px;
      fill: currentColor;
    }

    .icon-btn:hover,
    .icon-btn.active {
      background: rgba(255, 255, 255, 0.12);
      color: var(--text);
    }

    .grip {
      cursor: grab;
      width: 24px;
    }

    .grip:active {
      cursor: grabbing;
    }

    .wave-btn {
      width: 36px;
      height: 36px;
      border-radius: 50%;
      border: none;
      background: rgba(56, 189, 248, 0.16);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 2.5px;
      cursor: pointer;
      flex-shrink: 0;
      padding: 0;
      transition: background 0.2s ease, opacity 0.2s ease;
    }

    .wave-btn.working {
      background: rgba(129, 140, 248, 0.24);
    }

    .wave-btn.paused {
      background: rgba(255, 255, 255, 0.08);
      opacity: 0.55;
    }

    .wave-btn .bar {
      width: 3px;
      height: 8px;
      border-radius: 999px;
      background: var(--accent);
      transition: height 0.15s ease;
    }

    .wave-btn.working .bar {
      background: #a5b4fc;
      animation: eq 0.85s ease-in-out infinite;
    }

    .wave-btn.listening .bar {
      animation: eq 1.25s ease-in-out infinite;
    }

    .wave-btn .b2 { animation-delay: 0.15s; height: 14px; }
    .wave-btn .b3 { animation-delay: 0.3s; height: 11px; }
    .wave-btn .b4 { animation-delay: 0.45s; height: 7px; }

    @keyframes eq {
      0%, 100% { height: 6px; }
      50% { height: 17px; }
    }

    .bar-input-wrap {
      flex: 1;
      min-width: 0;
    }

    .bar-input-wrap input {
      width: 100%;
      border: none;
      background: transparent;
      color: var(--text);
      font-size: 0.94rem;
      padding: 0.38rem 0.25rem;
      outline: none;
    }

    .bar-input-wrap input::placeholder {
      color: var(--text-muted);
    }

    .conn-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: #64748b;
      flex-shrink: 0;
      margin-right: 0.15rem;
    }

    .conn-dot.connected { background: var(--success); box-shadow: 0 0 8px rgba(34, 197, 94, 0.7); }
    .conn-dot.connecting, .conn-dot.reconnecting { background: var(--warning); }
    .conn-dot.disconnected { background: var(--danger); }

    .stop-btn {
      width: 30px;
      height: 30px;
      border-radius: 50%;
      border: none;
      background: rgba(255, 255, 255, 0.08);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      flex-shrink: 0;
      padding: 0;
      transition: background 0.15s ease, transform 0.12s ease;
    }

    .stop-btn.active {
      background: var(--danger);
      box-shadow: 0 0 14px rgba(239, 68, 68, 0.55);
    }

    .stop-btn.active:hover {
      background: var(--danger-dark);
      transform: scale(1.06);
    }

    .stop-btn:disabled {
      opacity: 0.38;
      cursor: default;
    }

    .stop-square {
      width: 9px;
      height: 9px;
      border-radius: 2px;
      background: #fff;
    }

    .sub-pill {
      max-width: 100%;
      padding: 0.32rem 0.85rem;
      border-radius: 999px;
      background: var(--glass);
      backdrop-filter: blur(18px);
      border: 1px solid var(--glass-border);
      font-size: 0.82rem;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .caption-live { color: #e0f2fe; }
    .caption-ok { color: #86efac; }
    .caption-warn { color: #fcd34d; }
    .caption-err { color: #fca5a5; }

    .drawer {
      width: 100%;
      max-height: 62vh;
      overflow-y: auto;
      background: var(--glass-strong);
      backdrop-filter: blur(26px);
      border: 1px solid var(--glass-border);
      border-radius: 18px;
      box-shadow: var(--shadow);
      padding: 0.85rem;
    }

    .drawer-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.75rem;
      margin-bottom: 0.65rem;
      flex-wrap: wrap;
    }

    .drawer-title {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      min-width: 0;
    }

    .drawer-task {
      font-size: 0.85rem;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      max-width: 340px;
    }

    .drawer-meta {
      font-size: 0.75rem;
    }

    .drawer-empty {
      text-align: center;
      padding: 1rem 0.5rem;
      font-size: 0.86rem;
    }

    .step-list {
      list-style: none;
      margin: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      gap: 0.5rem;
    }

    .step-row {
      display: grid;
      grid-template-columns: 1fr 112px;
      gap: 0.75rem;
      align-items: center;
      padding: 0.6rem 0.75rem;
      border-radius: 12px;
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid rgba(255, 255, 255, 0.07);
    }

    .step-line {
      display: flex;
      align-items: center;
      gap: 0.4rem;
      font-size: 0.8rem;
    }

    .step-num {
      color: var(--accent);
      font-weight: 700;
    }

    .step-reason {
      font-size: 0.84rem;
      margin-top: 0.15rem;
    }

    .step-result {
      font-size: 0.76rem;
      margin-top: 0.1rem;
    }

    .thumb {
      border: 1px solid var(--glass-border);
      border-radius: 8px;
      overflow: hidden;
      padding: 0;
      background: #000;
      line-height: 0;
      cursor: zoom-in;
    }

    .thumb img {
      width: 100%;
      height: 62px;
      object-fit: cover;
      display: block;
    }

    .ambient-center {
      position: fixed;
      inset: 0;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 1.25rem;
      pointer-events: none;
      z-index: 1;
    }

    .ambient-ring {
      width: 120px;
      height: 120px;
      border-radius: 50%;
      border: 1px solid rgba(255, 255, 255, 0.08);
      background: radial-gradient(circle, rgba(56, 189, 248, 0.08) 0%, transparent 70%);
    }

    .ambient-ring.active {
      border-color: rgba(56, 189, 248, 0.25);
      animation: ambientPulse 3.2s ease-in-out infinite;
    }

    @keyframes ambientPulse {
      0%, 100% { transform: scale(1); opacity: 0.55; }
      50% { transform: scale(1.18); opacity: 0.95; }
    }

    .ambient-label {
      font-size: 0.9rem;
    }

    .mini-save-btn {
      margin-left: 0.45rem;
      padding: 0.16rem 0.45rem;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: rgba(56, 189, 248, 0.16);
      color: var(--text);
      font-size: 0.72rem;
      cursor: pointer;
    }

    .mini-save-btn:hover {
      background: rgba(56, 189, 248, 0.28);
    }

    .lightbox-panel {
      width: min(960px, 95vw);
      background: var(--glass-strong);
      border: 1px solid var(--glass-border-strong);
      border-radius: 16px;
      padding: 1rem;
    }

    .lightbox-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 0.7rem;
      font-weight: 600;
    }

    .lightbox-img-wrap {
      position: relative;
      display: inline-block;
      width: 100%;
    }

    .target-ring {
      position: absolute;
      width: 28px;
      height: 28px;
      margin-left: -14px;
      margin-top: -14px;
      border-radius: 50%;
      border: 3px solid #f43f5e;
      box-shadow: 0 0 12px rgba(244, 63, 94, 0.85);
      pointer-events: none;
    }

    .lightbox-img {
      width: 100%;
      max-height: 75vh;
      object-fit: contain;
      border-radius: 10px;
      background: #000;
    }

    @media (max-width: 680px) {
      .skydive-anchor {
        margin-left: calc(-50vw + 0.75rem);
      }

      .step-row {
        grid-template-columns: 1fr;
      }
    }
  `,
})
export class ControlPageComponent implements OnDestroy {
  readonly store = inject(VoiceDeskStore);
  readonly voice = inject(VoiceInputService);

  commandText = '';
  readonly drawerOpen = signal(false);
  readonly previewImage = signal('');
  readonly offsetX = signal(0);
  readonly offsetY = signal(0);

  private startedAlwaysListen = false;
  private dragging = false;
  private dragStartX = 0;
  private dragStartY = 0;
  private originX = 0;
  private originY = 0;

  private readonly onPointerMove = (e: PointerEvent) => {
    if (!this.dragging) {
      return;
    }
    this.offsetX.set(this.originX + (e.clientX - this.dragStartX));
    this.offsetY.set(Math.max(0, this.originY + (e.clientY - this.dragStartY)));
  };

  private readonly onPointerUp = () => {
    this.dragging = false;
    window.removeEventListener('pointermove', this.onPointerMove);
    window.removeEventListener('pointerup', this.onPointerUp);
  };

  private readonly onKeyDown = (e: KeyboardEvent) => {
    if (!this.voice.pushToTalk() || e.code !== 'Space' || e.repeat) {
      return;
    }
    const tag = (e.target as HTMLElement | null)?.tagName?.toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      return;
    }
    e.preventDefault();
    this.voice.startPushToTalk();
  };

  private readonly onKeyUp = (e: KeyboardEvent) => {
    if (!this.voice.pushToTalk() || e.code !== 'Space') {
      return;
    }
    if (this.voice.pttActive()) {
      e.preventDefault();
      this.voice.stopPushToTalk();
    }
  };

  constructor() {
    window.addEventListener('keydown', this.onKeyDown);
    window.addEventListener('keyup', this.onKeyUp);

    // Keep VoiceInputService synced with Settings (language, wake word, push-to-talk)
    effect(() => {
      const s = this.store.settings();
      if (!s) {
        return;
      }
      this.voice.configure({
        language: s.voice_language ?? 'en-US',
        wakeWordEnabled: Boolean(s.wake_word_enabled),
        wakeWord: s.wake_word ?? 'hey desk',
        pushToTalk: Boolean(s.push_to_talk),
      });
    });

    // Trigger mic synchronously inside the user's "Start Listening" click gesture
    this.store.registerPrivacyAcceptedHook(() => {
      if (!this.startedAlwaysListen) {
        this.startedAlwaysListen = true;
      }
      this.beginListening();
    });

    // Auto-start hands-free listening if privacy notice was already accepted on a prior visit
    effect(() => {
      if (this.store.privacyAccepted() && !this.startedAlwaysListen) {
        this.startedAlwaysListen = true;
        this.beginListening();
      }
    });

    // Auto-open the compact activity drawer when steps start arriving
    effect(() => {
      if (this.store.steps().length > 0 && this.store.isRunning()) {
        this.drawerOpen.set(true);
      }
    });
  }

  placeholderText(): string {
    if (this.store.isRunning()) {
      return 'Working… say "stop" / "ఆపు" / "रुको" or double-tap Esc';
    }
    if (this.voice.pushToTalk()) {
      return this.voice.pttActive() ? 'Release to send command…' : 'Hold Space or mic button to speak…';
    }
    if (this.voice.needsUserGesture()) {
      return 'Click the waveform once to enable voice, or type here…';
    }
    if (this.voice.muted()) {
      return 'Mic paused — type a command and press Enter…';
    }
    if (this.voice.wakeWordEnabled()) {
      return this.voice.wakeArmed()
        ? 'Awake — speak your command…'
        : `Say "${this.voice.wakeWord()}" + command, or type…`;
    }
    return 'Listening… speak naturally or type and press Enter';
  }

  private beginListening(): void {
    this.voice.startAlwaysListening(
      (spokenText) => {
        this.commandText = '';
        void this.store.startTask(spokenText);
      },
      () => !this.store.isRunning(),
      () => void this.store.stopActiveTask()
    );
  }

  onMicPointerDown(): void {
    if (this.voice.pushToTalk()) {
      this.voice.startPushToTalk();
    }
  }

  onMicPointerUp(): void {
    if (this.voice.pushToTalk() && this.voice.pttActive()) {
      this.voice.stopPushToTalk();
    }
  }

  handleMicToggle(): void {
    if (this.voice.pushToTalk()) {
      return;
    }
    if (this.voice.needsUserGesture()) {
      this.beginListening();
      return;
    }
    this.voice.setMuted(!this.voice.muted());
  }

  async saveCurrentAsRoutine(): Promise<void> {
    const id = this.store.currentTaskId();
    if (!id) {
      return;
    }
    const suggested = this.store.transcript().slice(0, 32) || 'My Routine';
    const name = window.prompt('Save this task as a routine (0 LLM tokens on replay):', suggested);
    if (!name || !name.trim()) {
      return;
    }
    try {
      await this.store.saveRoutine(name.trim(), id);
      this.store.uiMessage.set(`Saved routine '${name.trim()}'.`);
    } catch (err: any) {
      this.store.taskError.set(err?.error?.detail ?? String(err));
    }
  }

  submitText(): void {
    const text = this.commandText.trim();
    if (!text) {
      return;
    }
    this.commandText = '';
    // Phase 3 Step 15: typing/speaking while running sends a live correction!
    if (this.store.isRunning()) {
      void this.store.sendCorrection(text);
      return;
    }
    void this.store.startTask(text);
  }

  startDrag(event: PointerEvent): void {
    event.preventDefault();
    this.dragging = true;
    this.dragStartX = event.clientX;
    this.dragStartY = event.clientY;
    this.originX = this.offsetX();
    this.originY = this.offsetY();
    window.addEventListener('pointermove', this.onPointerMove);
    window.addEventListener('pointerup', this.onPointerUp);
  }

  ngOnDestroy(): void {
    this.voice.stop();
    this.onPointerUp();
    window.removeEventListener('keydown', this.onKeyDown);
    window.removeEventListener('keyup', this.onKeyUp);
  }
}
