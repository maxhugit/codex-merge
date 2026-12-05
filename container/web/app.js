'use strict';
const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value; };
const bytes = value => {
  if (value === null || value === undefined) return '—';
  const units = ['o', 'Kio', 'Mio', 'Gio', 'Tio'];
  let index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index++; }
  return new Intl.NumberFormat('fr-FR', {maximumFractionDigits: 1}).format(value) + ' ' + units[index];
};
const duration = seconds => {
  const days = Math.floor(seconds / 86400), hours = Math.floor(seconds / 3600) % 24;
  const minutes = Math.floor(seconds / 60) % 60;
  return days ? `${days} j ${hours} h` : hours ? `${hours} h ${minutes} min` : minutes ? `${minutes} min` : `${seconds} s`;
};
function showLogin() { $('login').hidden = false; $('dashboard').hidden = true; }
function showStatus(data) {
  $('login').hidden = true; $('dashboard').hidden = false; $('connection-error').hidden = data.fresh;
  text('summary', data.healthy && data.fresh ? 'Les services sont opérationnels. Ton espace est disponible.' : 'Un service nécessite ton attention.');
  $('live-dot').classList.toggle('bad', !data.healthy || !data.fresh);
  text('live-label', data.fresh ? 'En direct' : 'Données anciennes');
  text('ssh-state', data.ssh ? 'En ligne' : 'Hors ligne');
  $('ssh-dot').classList.toggle('bad', !data.ssh);
  text('codex-version', data.codex_version.replace(/^codex-cli\s*/, 'v'));
  text('codex-auth', data.codex_authenticated === true ? 'Compte connecté' : data.codex_authenticated === false ? 'Compte à connecter en SSH' : 'État du compte indisponible');
  text('app-servers', data.app_servers);
  const mobile = data.mobile;
  const mobileFresh = mobile && Date.now() / 1000 - mobile.updated_at < 90;
  text('mobile-state', !mobileFresh ? 'État indisponible' : !mobile.enabled ? 'Désactivé' : mobile.connected ? 'En ligne' : 'Reconnexion');
  text('mobile-detail', mobileFresh && mobile.enabled ? 'Reprise automatique après redémarrage' : 'Activation et association depuis SSH');
  text('cpu', data.cpu_percent === null ? '—' : `${data.cpu_percent} %`);
  text('cpu-detail', `${data.cpu_cores} cœur(s) disponible(s)`);
  $('cpu-bar').style.width = `${data.cpu_percent || 0}%`;
  text('memory', bytes(data.memory_used));
  text('memory-detail', `sur ${bytes(data.memory_limit)} disponibles`);
  $('memory-bar').style.width = `${Math.min(100, data.memory_limit ? data.memory_used / data.memory_limit * 100 : 0)}%`;
  text('session-count', `${data.sessions.length} active${data.sessions.length > 1 ? 's' : ''}`);
  $('empty').hidden = data.sessions.length > 0; $('session-table').hidden = !data.sessions.length;
  $('session-rows').replaceChildren(...data.sessions.map(session => {
    const row = document.createElement('tr');
    [session.user, session.remote, session.terminal === 'notty' ? 'Application / commande' : session.terminal, duration(session.seconds)].forEach(value => {
      const cell = document.createElement('td'); cell.textContent = value; row.append(cell);
    }); return row;
  }));
  text('hostname', data.hostname); text('uptime', duration(data.uptime));
  text('disk', bytes(data.disk_free) + ' libres');
  text('disk-detail', `sur ${bytes(data.disk_total)} · volume /workspace`);
  text('build', `Codex Merge · ${data.build.revision.slice(0, 7)}`);
  text('updated', `Actualisé à ${new Date(data.updated_at).toLocaleTimeString('fr-FR')}`);
}
async function refresh() {
  try {
    const response = await fetch('/api/status', {cache: 'no-store', signal: AbortSignal.timeout(8000)});
    if (response.status === 401) { showLogin(); return; }
    if (!response.ok) throw new Error('unavailable');
    showStatus(await response.json());
  } catch (_) {
    if (!$('dashboard').hidden) {
      $('connection-error').hidden = false; $('live-dot').classList.add('bad'); text('live-label', 'Déconnecté');
    } else { showLogin(); text('login-error', 'Serveur en cours de démarrage ou indisponible.'); }
  }
}
$('login-form').addEventListener('submit', async event => {
  event.preventDefault(); const button = event.currentTarget.querySelector('button'); button.disabled = true;
  try {
    const response = await fetch('/api/login', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({password: $('password').value}), signal: AbortSignal.timeout(8000)});
    const result = await response.json();
    if (!response.ok) { text('login-error', result.error || 'Connexion impossible'); return; }
    $('password').value = ''; text('login-error', ''); await refresh();
  } catch (_) { text('login-error', 'Connexion au serveur impossible.'); }
  finally { button.disabled = false; }
});
$('logout').addEventListener('click', async () => {
  try { await fetch('/api/logout', {method: 'POST'}); showLogin(); }
  catch (_) { $('connection-error').hidden = false; }
});
refresh(); setInterval(refresh, 5000);
