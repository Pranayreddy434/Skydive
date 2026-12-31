import { inject, Injectable, signal } from '@angular/core';
import { VoiceDeskApiService } from './voicedesk-api.service';

interface SpeechRecognitionAlternativeLike {
  transcript: string;
}

interface SpeechRecognitionResultLike {
  isFinal: boolean;
  0: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: ArrayLike<SpeechRecognitionResultLike>;
}

interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: ((ev: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort?(): void;
}

@Injectable({ providedIn: 'root' })
export class VoiceInputService {
  private readonly api = inject(VoiceDeskApiService);

  readonly listening = signal(false);
  readonly muted = signal(false);
  readonly transcribing = signal(false);
  readonly interimTranscript = signal('');
  readonly voiceError = signal('');
  readonly needsUserGesture = signal(false);
  readonly wakeArmed = signal(false);
  readonly language = signal<string>('en-US');
  readonly wakeWordEnabled = signal<boolean>(false);
  readonly wakeWord = signal<string>('hey desk');
  readonly pushToTalk = signal<boolean>(false);
  readonly pttActive = signal<boolean>(false);

  private recognition: SpeechRecognitionLike | null = null;
  private mediaRecorder: MediaRecorder | null = null;
  private recordedChunks: Blob[] = [];
  private restartTimer: number | null = null;
  private silenceSubmitTimer: number | null = null;
  private wakeArmedTimer: number | null = null;
  private latestInterim = '';
  private continuousEnabled = false;
  private onFinalHandler: ((text: string) => void) | null = null;
  private onStopCommandHandler: (() => void) | null = null;
  private canAcceptHandler: (() => boolean) | null = null;
  private lastSubmitted = '';
  private lastSubmittedAt = 0;

  configure(opts: {
    language?: string;
    wakeWordEnabled?: boolean;
    wakeWord?: string;
    pushToTalk?: boolean;
  }): void {
    const langChanged = opts.language && opts.language !== this.language();
    if (opts.language) {
      this.language.set(opts.language);
    }
    if (opts.wakeWordEnabled !== undefined) {
      this.wakeWordEnabled.set(opts.wakeWordEnabled);
    }
    if (opts.wakeWord !== undefined) {
      this.wakeWord.set((opts.wakeWord || 'hey desk').trim().toLowerCase());
    }
    if (opts.pushToTalk !== undefined) {
      this.pushToTalk.set(opts.pushToTalk);
      if (opts.pushToTalk && this.recognition) {
        this.clearRestartTimer();
        this.recognition.stop();
        this.recognition = null;
        this.listening.set(false);
      } else if (!opts.pushToTalk && this.continuousEnabled && !this.muted() && !this.recognition) {
        this.launchContinuousSession();
      }
    }
    // Restart recognition when voice language changes so the new locale applies right away
    if (langChanged && this.recognition) {
      this.recognition.stop();
    }
  }

  private isStopPhrase(text: string): boolean {
    const norm = text.trim().toLowerCase().replace(/[.!?,;:]+/g, '');
    return (
      norm === 'stop' ||
      norm === 'stop now' ||
      norm === 'cancel' ||
      norm === 'abort' ||
      norm === 'ఆపు' ||
      norm === 'ఆపండి' ||
      norm === 'aapu' ||
      norm === 'aapandi' ||
      norm === 'रुको' ||
      norm === 'रुक जाओ' ||
      norm === 'बंद करो' ||
      norm === 'ruko' ||
      norm === 'band karo'
    );
  }

  get webSpeechSupported(): boolean {
    const win = window as unknown as Record<string, unknown>;
    return Boolean(win['SpeechRecognition'] || win['webkitSpeechRecognition']);
  }

  get mediaRecorderSupported(): boolean {
    return typeof MediaRecorder !== 'undefined' && Boolean(navigator.mediaDevices?.getUserMedia);
  }

  /**
   * Starts hands-free, always-listening mode using the browser Web Speech API.
   * Automatically submits finalized spoken commands and restarts if Chrome
   * closes the recognition stream after a pause.
   */
  startAlwaysListening(
    onFinal: (text: string) => void,
    canAccept: () => boolean,
    onStopCommand?: () => void
  ): void {
    this.onFinalHandler = onFinal;
    this.canAcceptHandler = canAccept;
    this.onStopCommandHandler = onStopCommand ?? null;
    this.continuousEnabled = true;
    this.muted.set(false);
    this.voiceError.set('');
    this.needsUserGesture.set(false);

    if (!this.webSpeechSupported) {
      this.voiceError.set(
        'Hands-free voice requires Chrome or Edge (Web Speech API). You can still type below and press Enter.'
      );
      return;
    }

    if (!this.pushToTalk()) {
      this.launchContinuousSession();
    }
  }

  startPushToTalk(): void {
    if (!this.webSpeechSupported) {
      this.voiceError.set('Push-to-talk requires Chrome or Edge (Web Speech API).');
      return;
    }
    this.pttActive.set(true);
    this.muted.set(false);
    this.launchContinuousSession(true);
  }

  stopPushToTalk(): void {
    this.pttActive.set(false);
    this.clearSilenceSubmitTimer();
    if (this.latestInterim.trim()) {
      const pending = this.latestInterim.trim();
      this.latestInterim = '';
      this.interimTranscript.set('');
      this.dispatchFinal(pending, true);
    }
    if (this.recognition) {
      try {
        this.recognition.stop();
      } catch {
        // ignore
      }
      this.recognition = null;
    }
    this.listening.set(false);
  }

  private launchContinuousSession(isPtt = false): void {
    if ((!this.continuousEnabled && !isPtt) || this.muted() || this.recognition) {
      return;
    }
    if (this.pushToTalk() && !isPtt) {
      return;
    }

    const win = window as unknown as Record<string, new () => SpeechRecognitionLike>;
    const Ctor = win['SpeechRecognition'] || win['webkitSpeechRecognition'];
    const rec = new Ctor();
    rec.lang = this.language() || navigator.language || 'en-US';
    rec.continuous = true;
    rec.interimResults = true;

    rec.onresult = (event) => {
      let interim = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const res = event.results[i];
        const piece = (res[0]?.transcript ?? '').trim();
        if (!piece) {
          continue;
        }
        if (res.isFinal) {
          this.clearSilenceSubmitTimer();
          this.latestInterim = '';
          this.interimTranscript.set('');
          this.dispatchFinal(piece);
        } else {
          interim += (interim ? ' ' : '') + piece;
        }
      }
      if (interim) {
        // Spoken "stop" ALWAYS works immediately, even while a task is running!
        if (this.isStopPhrase(interim)) {
          this.clearSilenceSubmitTimer();
          this.latestInterim = '';
          this.interimTranscript.set('');
          this.dispatchFinal(interim);
          return;
        }
        if (!this.canAcceptHandler || this.canAcceptHandler()) {
          this.latestInterim = interim;
          this.interimTranscript.set(interim);
          // Snappy silence trigger: 320ms for short complete commands, 420ms otherwise
          const delayMs = this.isShortCompleteCommand(interim) ? 320 : 420;
          this.scheduleSilenceSubmit(interim, delayMs);
        }
      }
    };

    rec.onerror = (event) => {
      if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
        this.needsUserGesture.set(true);
        this.voiceError.set('Allow microphone access once so VoiceDesk can listen hands-free.');
        this.continuousEnabled = false;
        this.listening.set(false);
        return;
      }
      if (event.error === 'audio-capture') {
        this.voiceError.set('No microphone detected. Check your Windows microphone settings.');
        this.continuousEnabled = false;
        this.listening.set(false);
        return;
      }
      // `no-speech` / `aborted` / `network` are expected intermittently; onend will restart
      if (event.error !== 'no-speech' && event.error !== 'aborted') {
        this.voiceError.set(`Voice status: ${event.error} (retrying...)`);
      }
    };

    rec.onend = () => {
      this.recognition = null;
      this.listening.set(false);
      if (this.continuousEnabled && !this.muted() && !this.pushToTalk()) {
        // Hot restart in 60ms so the first syllable of the next command isn't clipped
        this.scheduleRestart(60);
      }
    };

    this.recognition = rec;
    try {
      rec.start();
      this.listening.set(true);
      this.needsUserGesture.set(false);
      this.voiceError.set('');
    } catch {
      this.recognition = null;
      this.listening.set(false);
      this.needsUserGesture.set(true);
      this.scheduleRestart(1200);
    }
  }

  private dispatchFinal(text: string, bypassWakeWord = false): void {
    let cleaned = text.trim();
    if (!cleaned) {
      return;
    }
    // Spoken "stop" ALWAYS works immediately — regardless of wake word or running state!
    if (this.isStopPhrase(cleaned)) {
      this.onStopCommandHandler?.();
      if (this.recognition && this.continuousEnabled) {
        try {
          this.recognition.abort ? this.recognition.abort() : this.recognition.stop();
        } catch {
          // ignore
        }
      }
      return;
    }

    if (this.canAcceptHandler && !this.canAcceptHandler()) {
      return;
    }

    // Optional wake word gate (e.g. "Hey Desk open Notepad")
    if (this.wakeWordEnabled() && !bypassWakeWord && !this.pushToTalk()) {
      const wake = (this.wakeWord() || 'hey desk').trim().toLowerCase();
      const lower = cleaned.toLowerCase();
      if (this.wakeArmed()) {
        this.wakeArmed.set(false);
        this.clearWakeArmedTimer();
      } else if (lower.startsWith(wake)) {
        const remainder = cleaned.slice(wake.length).replace(/^[\s,.:;!?-]+/, '').trim();
        if (!remainder) {
          this.wakeArmed.set(true);
          this.interimTranscript.set(`Awake — listening for command...`);
          this.clearWakeArmedTimer();
          this.wakeArmedTimer = window.setTimeout(() => {
            this.wakeArmed.set(false);
            this.interimTranscript.set('');
          }, 8000);
          return;
        }
        cleaned = remainder;
      } else {
        // Ignore background speech when wake word is required and not heard
        return;
      }
    }

    // Deduplicate accidental double-dispatch between silence timer and Chrome isFinal
    const now = Date.now();
    if (
      cleaned.toLowerCase() === this.lastSubmitted.toLowerCase() &&
      now - this.lastSubmittedAt < 3500
    ) {
      return;
    }
    this.lastSubmitted = cleaned;
    this.lastSubmittedAt = now;
    // Flush Chrome's recognition buffer immediately so the next spoken phrase starts fresh
    if (this.recognition && this.continuousEnabled && !this.pushToTalk()) {
      try {
        this.recognition.abort ? this.recognition.abort() : this.recognition.stop();
      } catch {
        // Ignore abort race
      }
    }
    this.onFinalHandler?.(cleaned);
  }

  private clearWakeArmedTimer(): void {
    if (this.wakeArmedTimer !== null) {
      clearTimeout(this.wakeArmedTimer);
      this.wakeArmedTimer = null;
    }
  }

  private isShortCompleteCommand(text: string): boolean {
    const cleaned = text.trim().toLowerCase().replace(/[.!?]+$/, '');
    return /^(?:hey\s+|please\s+)?(?:open|launch|start|minimize|maximize|switch\s+to|focus)\s+[a-z0-9.\s]{2,28}$/.test(cleaned)
      && !/\b(?:and|then|to\s+type|search|find)\b/.test(cleaned);
  }

  private scheduleSilenceSubmit(text: string, delayMs: number): void {
    this.clearSilenceSubmitTimer();
    this.silenceSubmitTimer = window.setTimeout(() => {
      this.silenceSubmitTimer = null;
      if (!this.continuousEnabled || this.muted()) {
        return;
      }
      if (this.latestInterim === text) {
        this.latestInterim = '';
        this.interimTranscript.set('');
        this.dispatchFinal(text);
      }
    }, delayMs);
  }

  private clearSilenceSubmitTimer(): void {
    if (this.silenceSubmitTimer !== null) {
      clearTimeout(this.silenceSubmitTimer);
      this.silenceSubmitTimer = null;
    }
  }

  private scheduleRestart(delayMs: number): void {
    this.clearRestartTimer();
    this.restartTimer = window.setTimeout(() => {
      this.restartTimer = null;
      this.launchContinuousSession();
    }, delayMs);
  }

  private clearRestartTimer(): void {
    if (this.restartTimer !== null) {
      clearTimeout(this.restartTimer);
      this.restartTimer = null;
    }
  }

  setMuted(muted: boolean): void {
    this.muted.set(muted);
    if (muted) {
      this.clearRestartTimer();
      this.clearSilenceSubmitTimer();
      this.latestInterim = '';
      this.interimTranscript.set('');
      this.recognition?.stop();
      this.listening.set(false);
    } else if (this.continuousEnabled) {
      this.voiceError.set('');
      this.launchContinuousSession();
    } else if (this.onFinalHandler && this.canAcceptHandler) {
      this.startAlwaysListening(this.onFinalHandler, this.canAcceptHandler);
    }
  }

  async startBackendRecording(onFinal: (text: string) => void): Promise<void> {
    this.voiceError.set('');
    this.interimTranscript.set('Recording audio...');
    if (!this.mediaRecorderSupported) {
      this.voiceError.set('Audio recording is not supported in this browser.');
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      this.recordedChunks = [];
      const recorder = new MediaRecorder(stream);
      recorder.ondataavailable = (ev) => {
        if (ev.data.size > 0) {
          this.recordedChunks.push(ev.data);
        }
      };
      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        this.listening.set(false);
        const blob = new Blob(this.recordedChunks, { type: recorder.mimeType || 'audio/webm' });
        this.recordedChunks = [];
        if (blob.size === 0) {
          this.interimTranscript.set('');
          return;
        }
        this.transcribing.set(true);
        try {
          const resp = await this.api.transcribeAudio(blob);
          this.interimTranscript.set(resp.text);
          if (resp.text.trim()) {
            onFinal(resp.text.trim());
          }
        } catch (err: any) {
          const detail = err?.error?.detail ?? String(err);
          this.voiceError.set(`Transcription failed: ${detail}`);
          this.interimTranscript.set('');
        } finally {
          this.transcribing.set(false);
        }
      };
      this.mediaRecorder = recorder;
      this.listening.set(true);
      recorder.start();
    } catch (err) {
      this.listening.set(false);
      this.interimTranscript.set('');
      this.voiceError.set(`Could not access microphone: ${String(err)}`);
    }
  }

  stop(): void {
    this.continuousEnabled = false;
    this.clearRestartTimer();
    this.clearSilenceSubmitTimer();
    this.clearWakeArmedTimer();
    this.wakeArmed.set(false);
    this.pttActive.set(false);
    this.latestInterim = '';
    if (this.recognition) {
      this.recognition.stop();
      this.recognition = null;
    }
    if (this.mediaRecorder && this.mediaRecorder.state !== 'inactive') {
      this.mediaRecorder.stop();
    }
    this.listening.set(false);
  }
}
