import { Routes } from '@angular/router';
import { ControlPageComponent } from './pages/control-page.component';
import { HistoryPageComponent } from './pages/history-page.component';
import { SettingsPageComponent } from './pages/settings-page.component';

export const routes: Routes = [
  { path: '', component: ControlPageComponent },
  { path: 'history', component: HistoryPageComponent },
  { path: 'settings', component: SettingsPageComponent },
  { path: '**', redirectTo: '' },
];
