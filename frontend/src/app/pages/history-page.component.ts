import { CommonModule } from '@angular/common';
import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { TaskState } from '../models';
import { VoiceDeskStore } from '../services/voicedesk-store.service';

@Component({
  selector: 'app-history-page',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink],
  template: `
    <section class="card history-card">
      <div class="top-row">
        <a routerLink="/" class="btn">← Back to Voice Bar</a>
        <div class="top-actions">
          <button type="button" class="btn" (click)="refresh()">Refresh</button>
          <a routerLink="/settings" class="btn">Settings</a>
        </div>
      </div>

      <h1>Routines &amp; Task History</h1>
      @if (notice()) {
        <div class="notice ok">{{ notice() }}</div>
      }
      @if (error()) {
        <div class="notice err">{{ error() }}</div>
      }

      <!-- Saved Routines (Zero-LLM Replay) -->
      <section class="section">
        <h2>Saved Routines <span class="muted small">(0 LLM tokens on replay)</span></h2>
        @if (store.routines().length === 0) {
          <p class="muted small">
            No routines saved yet. Complete a task below and click <strong>Save as Routine</strong>.
          </p>
        } @else {
          <ul class="item-list">
            @for (r of store.routines(); track r.name) {
              <li class="item-row">
                <div class="item-main">
                  <strong>{{ r.name }}</strong>
                  <span class="badge">{{ r.executor }}</span>
                  <span class="muted small">{{ r.steps.length }} step(s)</span>
                  <div class="muted small">{{ r.task_text }}</div>
                </div>
                <div class="item-actions">
                  <button type="button" class="btn btn-primary" (click)="runRoutine(r.name)">Run</button>
                  <button type="button" class="btn" (click)="deleteRoutine(r.name)">Delete</button>
                </div>
              </li>
            }
          </ul>
        }
      </section>

      <!-- Task History with Replay and Honest Undo -->
      <section class="section">
        <h2>Task History</h2>
        @if (store.history().length === 0) {
          <p class="muted small">No tasks recorded yet.</p>
        } @else {
          <ul class="item-list">
            @for (t of store.history(); track t.task_id) {
              <li class="task-card">
                <div class="item-row">
                  <div class="item-main">
                    <div class="title-line">
                      <span class="badge" [ngClass]="t.status">{{ t.status }}</span>
                      <strong>{{ t.task_text }}</strong>
                    </div>
                    <div class="muted small">
                      {{ t.executor }} · {{ t.steps.length }} step(s) · {{ t.token_usage.total_tokens }} tok · {{ t.created_at | date:'short' }}
                    </div>
                    @if (t.summary) {
                      <div class="small">{{ t.summary }}</div>
                    }
                  </div>
                  <div class="item-actions">
                    <button type="button" class="btn btn-primary" (click)="replay(t.task_id)">Replay</button>
                    @if (t.status === 'completed') {
                      <button type="button" class="btn" (click)="promptSaveRoutine(t)">Save as Routine</button>
                    }
                    <button type="button" class="btn" (click)="toggleExpand(t.task_id)">
                      {{ expandedId() === t.task_id ? 'Hide Steps' : 'Steps' }}
                    </button>
                  </div>
                </div>

                @if (expandedId() === t.task_id) {
                  <ol class="steps-list">
                    @for (s of t.steps; track s.step) {
                      <li class="step-item">
                        <div class="step-main">
                          <span class="step-num">{{ s.step }}</span>
                          <code>{{ s.action }}</code>
                          <span class="badge" [ngClass]="s.status">{{ s.status }}</span>
                          @if (s.duration_ms !== undefined) {
                            <span class="muted small">{{ s.duration_ms | number:'1.0-0' }}ms</span>
                          }
                          <div class="small muted">{{ s.result }}</div>
                        </div>
                        <div class="step-undo">
                          @if (s.undo?.undoable) {
                            <button type="button" class="btn" (click)="undo(t.task_id, s.step)">
                              Undo: {{ s.undo?.label }}
                            </button>
                          } @else {
                            <span class="not-undoable">{{ s.undo?.label || 'Not undoable' }}</span>
                          }
                        </div>
                      </li>
                    }
                  </ol>
                }
              </li>
            }
          </ul>
        }
      </section>
    </section>
  `,
  styles: `
    .history-card {
      max-width: 820px;
      margin: 1.5rem auto;
      display: flex;
      flex-direction: column;
      gap: 1.25rem;
    }
    .top-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.75rem;
    }
    .top-actions {
      display: flex;
      gap: 0.5rem;
    }
    h1 { margin: 0; font-size: 1.45rem; }
    h2 { margin: 0 0 0.6rem; font-size: 1.05rem; }
    .small { font-size: 0.82rem; }
    .section {
      border-top: 1px solid var(--border);
      padding-top: 1rem;
    }
    .notice {
      padding: 0.6rem 0.85rem;
      border-radius: 10px;
      font-size: 0.88rem;
    }
    .notice.ok { background: rgba(34, 197, 94, 0.14); color: #86efac; }
    .notice.err { background: rgba(239, 68, 68, 0.16); color: #fca5a5; }
    .item-list, .steps-list {
      list-style: none;
      margin: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      gap: 0.65rem;
    }
    .item-row, .task-card {
      background: var(--bg-elevated);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.75rem 0.9rem;
    }
    .task-card .item-row {
      background: transparent;
      border: none;
      padding: 0;
    }
    .item-row {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 1rem;
      flex-wrap: wrap;
    }
    .item-main {
      display: flex;
      flex-direction: column;
      gap: 0.25rem;
      min-width: 220px;
      flex: 1;
    }
    .title-line {
      display: flex;
      align-items: center;
      gap: 0.45rem;
      flex-wrap: wrap;
    }
    .item-actions {
      display: flex;
      gap: 0.4rem;
      flex-wrap: wrap;
    }
    .steps-list {
      margin-top: 0.75rem;
      padding-top: 0.65rem;
      border-top: 1px solid var(--border);
    }
    .step-item {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.75rem;
      flex-wrap: wrap;
      padding: 0.4rem 0.5rem;
      border-radius: 8px;
      background: rgba(255, 255, 255, 0.03);
    }
    .step-main {
      display: flex;
      align-items: center;
      gap: 0.45rem;
      flex-wrap: wrap;
      flex: 1;
    }
    .step-num {
      font-weight: 700;
      color: var(--accent);
      font-size: 0.8rem;
    }
    .not-undoable {
      font-size: 0.76rem;
      color: var(--text-muted);
      font-style: italic;
    }
  `,
})
export class HistoryPageComponent {
  readonly store = inject(VoiceDeskStore);
  private readonly router = inject(Router);

  readonly expandedId = signal<string>('');
  readonly notice = signal<string>('');
  readonly error = signal<string>('');

  constructor() {
    this.refresh();
  }

  refresh(): void {
    void this.store.loadHistory();
    void this.store.loadRoutines();
  }

  toggleExpand(taskId: string): void {
    this.expandedId.set(this.expandedId() === taskId ? '' : taskId);
  }

  async replay(taskId: string): Promise<void> {
    this.error.set('');
    await this.store.replayTask(taskId);
    void this.router.navigateByUrl('/');
  }

  async runRoutine(name: string): Promise<void> {
    this.error.set('');
    await this.store.runRoutine(name);
    void this.router.navigateByUrl('/');
  }

  async deleteRoutine(name: string): Promise<void> {
    this.error.set('');
    try {
      await this.store.deleteRoutine(name);
      this.notice.set(`Deleted routine '${name}'.`);
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? String(err));
    }
  }

  async promptSaveRoutine(task: TaskState): Promise<void> {
    const suggested = task.task_text.slice(0, 32);
    const name = window.prompt('Routine name (replays without calling the AI model):', suggested);
    if (!name || !name.trim()) {
      return;
    }
    this.error.set('');
    try {
      await this.store.saveRoutine(name.trim(), task.task_id);
      this.notice.set(`Saved routine '${name.trim()}'.`);
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? String(err));
    }
  }

  async undo(taskId: string, step: number): Promise<void> {
    this.error.set('');
    this.notice.set('');
    try {
      const label = await this.store.undoStep(taskId, step);
      this.notice.set(`Step ${step} undone (${label}).`);
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? String(err));
    }
  }
}
