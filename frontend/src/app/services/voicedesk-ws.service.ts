import { Injectable, OnDestroy, signal } from '@angular/core';
import { WsEvent } from '../models';

export type WsConnectionState = 'connecting' | 'connected' | 'reconnecting' | 'disconnected';

@Injectable({ providedIn: 'root' })
export class VoiceDeskWsService implements OnDestroy {
  readonly connectionState = signal<WsConnectionState>('disconnected');

  private socket: WebSocket | null = null;
  private reconnectTimer: number | null = null;
  private pingTimer: number | null = null;
  private reconnectAttempts = 0;
  private destroyed = false;
  private listeners = new Set<(event: WsEvent) => void>();

  connect(): void {
    if (this.destroyed || this.socket?.readyState === WebSocket.OPEN || this.socket?.readyState === WebSocket.CONNECTING) {
      return;
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    let token = '';
    try {
      token = sessionStorage.getItem('voicedesk_auth_token') || '';
    } catch {
      token = '';
    }
    const query = token ? `?token=${encodeURIComponent(token)}` : '';
    const wsUrl = `${protocol}//${window.location.host}/ws${query}`;

    this.connectionState.set(this.reconnectAttempts > 0 ? 'reconnecting' : 'connecting');

    try {
      this.socket = new WebSocket(wsUrl);
    } catch {
      this.scheduleReconnect();
      return;
    }

    this.socket.onopen = () => {
      this.reconnectAttempts = 0;
      this.connectionState.set('connected');
      this.startPing();
    };

    this.socket.onmessage = (msg) => {
      try {
        const event = JSON.parse(msg.data) as WsEvent;
        for (const cb of this.listeners) {
          cb(event);
        }
      } catch {
        // Ignore malformed payloads
      }
    };

    this.socket.onerror = () => {
      this.socket?.close();
    };

    this.socket.onclose = () => {
      this.stopPing();
      this.socket = null;
      if (!this.destroyed) {
        this.connectionState.set('reconnecting');
        this.scheduleReconnect();
      } else {
        this.connectionState.set('disconnected');
      }
    };
  }

  subscribe(listener: (event: WsEvent) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private startPing(): void {
    this.stopPing();
    this.pingTimer = window.setInterval(() => {
      if (this.socket?.readyState === WebSocket.OPEN) {
        this.socket.send('ping');
      }
    }, 25000);
  }

  private stopPing(): void {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer !== null || this.destroyed) {
      return;
    }
    const delayMs = Math.min(10000, 1000 * Math.pow(1.6, this.reconnectAttempts));
    this.reconnectAttempts += 1;
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, delayMs);
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    this.stopPing();
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.socket?.close();
    this.socket = null;
  }
}
