/* MDL Gestion — JS vanilla (aucune dépendance hormis Chart.js chargé à la demande). */
(function () {
  'use strict';

  var root = document.documentElement;
  var body = document.body;

  function csrf() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
  }

  /* ---------------------------------------------------------------- toasts */
  function toast(message, kind) {
    var box = document.getElementById('toasts');
    if (!box) { return; }
    var el = document.createElement('div');
    el.className = 'toast' + (kind ? ' toast-' + kind : '');
    el.textContent = message;
    box.appendChild(el);
    setTimeout(function () { el.remove(); }, 5200);
  }
  window.mdlToast = toast;

  /* ------------------------------------------------- messages Django → toasts */
  var messages = document.getElementById('django-messages');
  if (messages) {
    Array.prototype.forEach.call(messages.children, function (node) {
      var kind = (node.className.match(/message-(\w+)/) || [])[1];
      toast(node.textContent.trim(), kind === 'error' ? 'error' : kind);
    });
    setTimeout(function () { messages.hidden = true; }, 400);
  }
  document.addEventListener('click', function (event) {
    if (event.target.closest('[data-dismiss]')) {
      var node = event.target.closest('.message');
      if (node) { node.remove(); }
    }
  });

  /* --------------------------------------------------------------- sidebar */
  var collapsed = localStorage.getItem('mdl.sidebar') === 'collapsed';
  if (collapsed) { body.classList.add('sidebar-collapsed'); }

  /* Sous 900 px la sidebar devient un tiroir : voile cliquable, défilement de la page
     bloqué, arrière-plan rendu inerte, focus placé dans le tiroir puis restitué. */
  var mobileQuery = window.matchMedia('(max-width: 900px)');
  var sidebar = document.getElementById('sidebar');
  var sidebarOpener = document.querySelector('[data-sidebar-open]');

  function setBackgroundInert(state) {
    Array.prototype.forEach.call(
      document.querySelectorAll('.main, #django-messages, #toasts, #install-banner'),
      function (node) {
        if (state) { node.setAttribute('inert', ''); } else { node.removeAttribute('inert'); }
      });
  }

  function openSidebar() {
    if (!sidebar || body.classList.contains('sidebar-open')) { return; }
    body.classList.add('sidebar-open');
    if (sidebarOpener) { sidebarOpener.setAttribute('aria-expanded', 'true'); }
    setBackgroundInert(true);
    var first = sidebar.querySelector('.nav-item');
    if (first) { first.focus({ preventScroll: true }); }
  }

  function closeSidebar(restoreFocus) {
    if (!body.classList.contains('sidebar-open')) { return; }
    body.classList.remove('sidebar-open');
    if (sidebarOpener) { sidebarOpener.setAttribute('aria-expanded', 'false'); }
    setBackgroundInert(false);
    if (restoreFocus && sidebarOpener) { sidebarOpener.focus({ preventScroll: true }); }
  }

  document.addEventListener('click', function (event) {
    if (event.target.closest('[data-sidebar-toggle]')) {
      body.classList.toggle('sidebar-collapsed');
      localStorage.setItem('mdl.sidebar', body.classList.contains('sidebar-collapsed') ? 'collapsed' : 'open');
    }
    if (event.target.closest('[data-sidebar-open]')) { openSidebar(); return; }
    if (event.target.closest('[data-sidebar-close]')) { closeSidebar(true); return; }
    if (sidebar && event.target.closest('.sidebar a')) { closeSidebar(false); }
  });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') { closeSidebar(true); return; }
    if (event.key !== 'Tab' || !sidebar || !body.classList.contains('sidebar-open')) { return; }
    var items = Array.prototype.slice.call(
      sidebar.querySelectorAll('a[href], button:not([disabled])'));
    if (!items.length) { return; }
    var first = items[0];
    var last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });
  mobileQuery.addEventListener('change', function (event) {
    if (!event.matches) { closeSidebar(false); }
  });

  /* ------------------------------------------------- recherche (téléphone) */
  var searchToggle = document.querySelector('[data-search-toggle]');
  var searchForm = document.getElementById('global-search');
  function setSearchOpen(open) {
    body.classList.toggle('search-open', open);
    if (searchToggle) { searchToggle.setAttribute('aria-expanded', open ? 'true' : 'false'); }
    if (open && searchForm) {
      var input = searchForm.querySelector('input');
      if (input) { input.focus(); }
    }
  }
  if (searchToggle) {
    searchToggle.addEventListener('click', function () {
      setSearchOpen(!body.classList.contains('search-open'));
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && body.classList.contains('search-open')) {
        setSearchOpen(false);
        searchToggle.focus();
      }
    });
  }

  /* ------------------------------------- aide : sommaire replié sur téléphone */
  var helpNav = document.querySelector('details.help-nav');
  if (helpNav) {
    var syncHelpNav = function (event) { helpNav.open = !event.matches; };
    mobileQuery.addEventListener('change', syncHelpNav);
    syncHelpNav(mobileQuery);
  }

  /* ------------------------- tableaux : indication quand ils dépassent l'écran */
  function refreshTableHints() {
    Array.prototype.forEach.call(document.querySelectorAll('.table-wrap'), function (wrap) {
      wrap.classList.toggle('has-overflow', wrap.scrollWidth > wrap.clientWidth + 1);
    });
  }
  window.addEventListener('resize', refreshTableHints);
  refreshTableHints();

  /* ------------------------------------------------------------------ thème */
  function applyMode(mode) {
    root.setAttribute('data-mode', mode);
    localStorage.setItem('mdl.mode', mode);
  }
  var savedMode = localStorage.getItem('mdl.mode');
  if (savedMode && !root.getAttribute('data-locked')) { applyMode(savedMode); }
  var savedDensity = localStorage.getItem('mdl.density');
  if (savedDensity) { root.setAttribute('data-density', savedDensity); }

  document.addEventListener('click', function (event) {
    if (event.target.closest('[data-mode-toggle]')) {
      var order = ['light', 'dark', 'auto'];
      var current = root.getAttribute('data-mode') || 'light';
      var next = order[(order.indexOf(current) + 1) % order.length];
      applyMode(next);
      persistPrefs({ mode: next });
      toast('Apparence : ' + (next === 'light' ? 'clair' : next === 'dark' ? 'sombre' : 'automatique'));
      redrawCharts();
    }
    if (event.target.closest('[data-density-toggle]')) {
      var density = root.getAttribute('data-density') === 'compacte' ? 'confort' : 'compacte';
      root.setAttribute('data-density', density);
      localStorage.setItem('mdl.density', density);
      persistPrefs({ density: density });
      toast('Densité : ' + density);
    }
    if (event.target.closest('[data-print]')) { window.print(); }
  });

  function persistPrefs(prefs) {
    if (!document.body.classList.contains('with-sidebar')) { return; }
    fetch('/parametres/prefs/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf(), 'X-Requested-With': 'fetch' },
      body: JSON.stringify(prefs)
    }).catch(function () { /* hors ligne : réglage conservé localement */ });
  }
  window.mdlPrefs = persistPrefs;

  /* ---------------------------------------------------------------- hors ligne */
  /* Les notifications ne doivent recouvrir ni le bandeau hors ligne ni la bannière
     d'installation : on les remonte au-dessus (variable --toasts-lift). */
  function liftToasts() {
    var banner = document.getElementById('install-banner');
    var lift = body.classList.contains('is-offline') ? 48 : 0;
    if (banner && !banner.hidden) { lift = Math.max(lift, banner.offsetHeight + 24); }
    body.style.setProperty('--toasts-lift', lift + 'px');
  }

  function setOffline(state) {
    localStorage.setItem('offline', state ? '1' : '0');
    body.classList.toggle('is-offline', state);
    var existing = document.querySelector('.offline-banner');
    if (state && !existing) {
      var banner = document.createElement('div');
      banner.className = 'offline-banner';
      banner.setAttribute('role', 'alert');
      banner.textContent = 'Vous êtes hors ligne — saisies suspendues. Les pages déjà ouvertes restent consultables.';
      document.body.appendChild(banner);
    } else if (!state && existing) {
      existing.remove();
    }
    Array.prototype.forEach.call(document.querySelectorAll('form button[type=submit], form input[type=submit]'), function (button) {
      button.disabled = state;
      button.title = state ? 'Vous êtes hors ligne : les saisies reprendront à la reconnexion.' : '';
    });
    liftToasts();
  }
  window.addEventListener('online', function () { setOffline(false); toast('Connexion rétablie', 'success'); });
  window.addEventListener('offline', function () { setOffline(true); });
  if (!navigator.onLine) { setOffline(true); }

  /* ------------------------------------------------------- service worker + PWA */
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('/service-worker.js', { scope: '/' }).then(function (registration) {
        registration.addEventListener('updatefound', function () {
          var worker = registration.installing;
          if (!worker) { return; }
          worker.addEventListener('statechange', function () {
            if (worker.state === 'installed' && navigator.serviceWorker.controller) {
              toast('Nouvelle version disponible, rechargez la page.');
              var button = document.createElement('button');
              button.className = 'btn btn-sm btn-primary';
              button.textContent = 'Recharger';
              button.style.marginLeft = '10px';
              button.addEventListener('click', function () {
                worker.postMessage('skip-waiting');
                window.location.reload();
              });
              var last = document.querySelector('#toasts .toast:last-child');
              if (last) { last.appendChild(button); }
            }
          });
        });
      }).catch(function () { /* PWA inactive en HTTP simple */ });
    });
  }

  var deferredPrompt = null;
  window.addEventListener('beforeinstallprompt', function (event) {
    event.preventDefault();
    deferredPrompt = event;
    var banner = document.getElementById('install-banner');
    if (banner && localStorage.getItem('mdl.install-dismissed') !== '1') { banner.hidden = false; liftToasts(); }
  });
  document.addEventListener('click', function (event) {
    if (event.target.closest('[data-install-accept]') && deferredPrompt) {
      deferredPrompt.prompt();
      deferredPrompt.userChoice.then(function () {
        deferredPrompt = null;
        var banner = document.getElementById('install-banner');
        if (banner) { banner.hidden = true; liftToasts(); }
      });
    }
    if (event.target.closest('[data-install-dismiss]')) {
      localStorage.setItem('mdl.install-dismissed', '1');
      var banner = document.getElementById('install-banner');
      if (banner) { banner.hidden = true; liftToasts(); }
    }
    if (event.target.closest('[data-clear-cache]')) {
      if (navigator.serviceWorker && navigator.serviceWorker.controller) {
        navigator.serviceWorker.controller.postMessage('clear-cache');
      }
      if (window.caches) {
        caches.keys().then(function (keys) { keys.forEach(function (key) { caches.delete(key); }); });
      }
      toast('Cache vidé', 'success');
    }
  });

  /* ------------------------------------------------------------- formulaires */
  document.addEventListener('submit', function (event) {
    var form = event.target;
    var confirmText = form.getAttribute('data-confirm');
    if (confirmText && !window.confirm(confirmText)) { event.preventDefault(); return; }
    if (!form.hasAttribute('data-ajax')) { return; }
    event.preventDefault();
    var button = form.querySelector('button[type=submit]');
    if (button) { button.disabled = true; }
    fetch(form.action, {
      method: form.method || 'POST',
      body: new FormData(form),
      headers: { 'X-CSRFToken': csrf(), 'X-Requested-With': 'fetch' }
    }).then(function (response) {
      return response.json().catch(function () { return { ok: response.ok }; });
    }).then(function (data) {
      if (data.message) { toast(data.message, data.ok === false ? 'error' : 'success'); }
      if (data.reload) { window.location.reload(); return; }
      if (data.redirect) { window.location = data.redirect; return; }
      if (data.html && data.target) {
        var target = document.querySelector(data.target);
        if (target) { target.innerHTML = data.html; }
      }
    }).catch(function () { toast('Envoi impossible : vérifiez la connexion.', 'error'); })
      .finally(function () { if (button) { button.disabled = false; } });
  });

  document.addEventListener('change', function (event) {
    if (event.target.matches('[data-autosubmit]')) {
      var form = event.target.closest('form');
      if (form) { form.submit(); }
    }
  });

  /* ------------------------------------------------- robustesse du mot de passe */
  var COMMON = ['motdepasse', 'azerty', 'bonjour', '123456', 'soleil', 'admin', 'mdl', 'password'];
  function scorePassword(value) {
    if (!value) { return 0; }
    var low = value.toLowerCase();
    if (COMMON.some(function (word) { return low.indexOf(word) >= 0; })) { return 0; }
    var score = 0;
    if (value.length >= 10) { score += 1; }
    if (value.length >= 14) { score += 1; }
    var kinds = 0;
    if (/[a-z]/.test(value)) { kinds += 1; }
    if (/[A-Z]/.test(value)) { kinds += 1; }
    if (/[0-9]/.test(value)) { kinds += 1; }
    if (/[^A-Za-z0-9]/.test(value)) { kinds += 1; }
    if (kinds >= 3) { score += 1; }
    if (kinds === 4 && value.length >= 16) { score += 1; }
    return Math.min(score, 4);
  }
  var LABELS = ['Trop faible', 'Faible', 'Correct', 'Bon', 'Excellent'];
  document.addEventListener('input', function (event) {
    var input = event.target;
    if (!input.matches('[data-strength]')) { return; }
    var meter = document.querySelector('[data-strength-meter]');
    var label = document.querySelector('[data-strength-label]');
    if (!meter) { return; }
    var score = scorePassword(input.value);
    Array.prototype.forEach.call(meter.children, function (bar, index) {
      bar.className = index < score ? 'on-' + score : '';
    });
    if (label) { label.textContent = input.value ? LABELS[score] : ''; }
  });

  /* ---------------------------------------------------------------- graphiques */
  function chartColors() {
    var style = getComputedStyle(root);
    var colors = [];
    for (var i = 1; i <= 8; i += 1) {
      var value = style.getPropertyValue('--chart-' + i).trim();
      if (value) { colors.push(value); }
    }
    if (!colors.length) { colors = ['#33556e', '#a76a43', '#2c6f52', '#96700f', '#3a6d94', '#7a4f6d', '#5c7f99', '#c2a878']; }
    return colors;
  }
  function semanticColor(name, fallback) {
    return getComputedStyle(root).getPropertyValue('--' + name).trim() || fallback;
  }
  var charts = [];
  function drawCharts() {
    if (typeof window.Chart === 'undefined') { return; }
    var palette = chartColors();
    Array.prototype.forEach.call(document.querySelectorAll('canvas[data-chart]'), function (canvas) {
      if (canvas.dataset.drawn === '1') { return; }
      canvas.dataset.drawn = '1';
      var spec;
      try { spec = JSON.parse(canvas.getAttribute('data-chart')); } catch (e) { return; }
      var text = semanticColor('text', '#1d2732');
      var border = semanticColor('border', '#d3dbe3');
      var datasets = (spec.series || []).map(function (serie, index) {
        var color = serie.css ? semanticColor(serie.css, palette[index % palette.length]) : palette[index % palette.length];
        return {
          label: serie.label || '',
          data: serie.data || [],
          backgroundColor: spec.type === 'line' ? color + '33' : color,
          borderColor: color,
          borderWidth: spec.type === 'line' ? 2 : 1,
          fill: spec.type === 'line',
          tension: 0.25
        };
      });
      charts.push(new window.Chart(canvas.getContext('2d'), {
        type: spec.type || 'bar',
        data: { labels: spec.labels || [], datasets: datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          plugins: {
            legend: { display: (spec.series || []).length > 1 && spec.type !== 'doughnut', position: 'bottom',
                      labels: { color: text, boxWidth: 10, font: { size: 10 } } },
            tooltip: { enabled: true }
          },
          scales: spec.type === 'doughnut' ? {} : {
            x: { ticks: { color: text, font: { size: 9 } }, grid: { color: border } },
            y: { ticks: { color: text, font: { size: 9 } }, grid: { color: border }, beginAtZero: true }
          }
        }
      }));
    });
  }
  function redrawCharts() {
    charts.forEach(function (chart) { chart.destroy(); });
    charts = [];
    Array.prototype.forEach.call(document.querySelectorAll('canvas[data-chart]'), function (canvas) {
      canvas.dataset.drawn = '0';
    });
    drawCharts();
  }
  if (typeof window.Chart !== 'undefined') { drawCharts(); }
  else {
    window.addEventListener('load', function () { setTimeout(drawCharts, 60); });
  }

  /* ------------------------------------------------------------ divers clics */
  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-confirm-click]');
    if (button && !window.confirm(button.getAttribute('data-confirm-click'))) {
      event.preventDefault();
      event.stopPropagation();
    }
    var copy = event.target.closest('[data-copy]');
    if (copy) {
      var value = copy.getAttribute('data-copy');
      if (navigator.clipboard) {
        navigator.clipboard.writeText(value).then(function () { toast('Copié dans le presse-papiers', 'success'); });
      }
    }
    /* Date butoir : boutons « + N jours » qui décalent la date du champ. */
    var shift = event.target.closest('[data-deadline-shift]');
    if (shift) {
      var form = shift.closest('form');
      var input = form && form.querySelector('[data-deadline-input]');
      var parts = input && input.value ? input.value.split('-').map(Number) : null;
      if (!parts || parts.length !== 3 || parts.some(isNaN)) { return; }
      var date = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
      date.setUTCDate(date.getUTCDate() + parseInt(shift.getAttribute('data-deadline-shift'), 10));
      input.value = date.toISOString().slice(0, 10);
    }
  });
})();

/* ------------------------------------------------------------------ modales */
(function () {
  'use strict';
  document.addEventListener('click', function (event) {
    var opener = event.target.closest('[data-open-modal]');
    if (opener) {
      var dialog = document.getElementById(opener.getAttribute('data-open-modal'));
      if (dialog && dialog.showModal) { dialog.showModal(); }
    }
    var closer = event.target.closest('[data-close-modal]');
    if (closer) {
      var open = closer.closest('dialog');
      if (open && open.close) { open.close(); }
    }
    if (event.target.closest('[data-keep-offline]')) {
      var url = event.target.closest('[data-keep-offline]').getAttribute('data-keep-offline');
      if (window.caches) {
        caches.open('mdl-offline').then(function (cache) {
          return cache.add(url);
        }).then(function () { window.mdlToast('Document conservé hors ligne', 'success'); })
          .catch(function () { window.mdlToast('Impossible de conserver ce document.', 'error'); });
      }
    }
  });
})();

/* ------------------------------------------------------------ notifications push */
/* Abonnement de l'appareil, réparation silencieuse et fenêtre d'activation à l'ouverture. */
(function () {
  'use strict';

  var VAPID_URL = '/notifications/vapid/';
  var SUBSCRIBE_URL = '/notifications/push/abonner/';
  var STATE_URL = '/notifications/push/etat/';
  var PROMPT_URL = '/notifications/push/rappel/';
  var SW_TIMEOUT = 8000;

  function csrf() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
  }

  function toast(message, kind) {
    if (window.mdlToast) { window.mdlToast(message, kind); }
  }

  function headers(extra) {
    var base = { 'X-CSRFToken': csrf(), 'X-Requested-With': 'fetch' };
    if (extra) { Object.keys(extra).forEach(function (key) { base[key] = extra[key]; }); }
    return base;
  }

  function supported() {
    return ('Notification' in window) && ('serviceWorker' in navigator) && !!window.PushManager;
  }

  function isIOS() {
    return /iPad|iPhone|iPod/.test(navigator.userAgent) ||
      (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  }

  function isStandalone() {
    return (!!window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
      window.navigator.standalone === true;
  }

  function toBase64Url(buffer) {
    var bytes = new Uint8Array(buffer);
    var binary = '';
    for (var i = 0; i < bytes.length; i += 1) { binary += String.fromCharCode(bytes[i]); }
    return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function fromBase64Url(value) {
    var padded = value.replace(/-/g, '+').replace(/_/g, '/');
    while (padded.length % 4) { padded += '='; }
    var binary = atob(padded);
    var bytes = new Uint8Array(binary.length);
    for (var i = 0; i < binary.length; i += 1) { bytes[i] = binary.charCodeAt(i); }
    return bytes;
  }

  /* La clé VAPID du serveur a-t-elle changé depuis l'abonnement ? (abonnement alors mort) */
  function sameKey(subscription, key) {
    var current = subscription.applicationServerKey;
    if (!current) { return true; }
    return toBase64Url(current) === key.replace(/=+$/, '');
  }

  function getRegistration() {
    return new Promise(function (resolve, reject) {
      if (!('serviceWorker' in navigator)) { reject(new Error('service worker indisponible')); return; }
      var done = false;
      var timer = setTimeout(function () {
        if (!done) { done = true; reject(new Error('service worker indisponible')); }
      }, SW_TIMEOUT);
      navigator.serviceWorker.ready.then(function (registration) {
        if (!done) { done = true; clearTimeout(timer); resolve(registration); }
      }, function (error) {
        if (!done) { done = true; clearTimeout(timer); reject(error); }
      });
    });
  }

  /* Le service worker peut avoir à renvoyer un abonnement renouvelé : on lui confie le jeton CSRF. */
  function shareToken(registration) {
    try {
      if (registration && registration.active) {
        registration.active.postMessage({ type: 'mdl-csrf', token: csrf() });
      }
    } catch (error) { /* le service worker s'en passera */ }
  }

  function ensureSubscription(registration, key) {
    return registration.pushManager.getSubscription().then(function (existing) {
      if (existing && sameKey(existing, key)) { return existing; }
      var start = (existing && existing.unsubscribe) ? existing.unsubscribe().catch(function () {}) : Promise.resolve();
      return start.then(function () {
        return registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: fromBase64Url(key)
        });
      });
    });
  }

  function registerOnServer(subscription) {
    return fetch(SUBSCRIBE_URL, {
      method: 'POST',
      headers: headers({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(subscription.toJSON())
    }).then(function (response) {
      if (!response.ok) { throw new Error('enregistrement refusé'); }
      return response.json();
    });
  }

  function activate(key) {
    return getRegistration().then(function (registration) {
      shareToken(registration);
      return ensureSubscription(registration, key);
    }).then(function (subscription) {
      if (!subscription) { throw new Error('abonnement impossible'); }
      return registerOnServer(subscription);
    });
  }

  function fetchKey() {
    return fetch(VAPID_URL, { headers: { 'X-Requested-With': 'fetch' } })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        if (!data || !data.key) { throw new Error('push non configuré'); }
        return data.key;
      });
  }

  function requestPermission(callback) {
    var settled = false;
    function finish(state) { if (!settled) { settled = true; callback(state); } }
    var result;
    try { result = Notification.requestPermission(finish); } catch (error) { finish('denied'); return; }
    if (result && typeof result.then === 'function') {
      result.then(finish, function () { finish('default'); });
    }
  }

  /* Réparation silencieuse : permission déjà accordée, mais abonnement absent, périmé ou désactivé. */
  function sync() {
    if (!supported() || Notification.permission !== 'granted') { return; }
    Promise.all([getRegistration(), fetchKey().catch(function () { return ''; })]).then(function (parts) {
      var registration = parts[0];
      var key = parts[1];
      shareToken(registration);
      if (!key) { return null; }
      return ensureSubscription(registration, key).then(function (subscription) {
        if (!subscription) { return null; }
        return fetch(STATE_URL + '?endpoint=' + encodeURIComponent(subscription.endpoint),
          { headers: { 'X-Requested-With': 'fetch' } })
          .then(function (response) { return response.json(); })
          .then(function (etat) {
            if (etat && etat.known && !etat.disabled) { return null; }
            return registerOnServer(subscription).then(function () { return 'repaired'; });
          });
      });
    }).then(function (result) {
      if (result) { toast('Notifications réactivées sur cet appareil', 'success'); }
    }).catch(function () { /* silencieux : le bouton d'activation reste disponible */ });
  }

  /* « Ne plus me le rappeler » : mémorisé par le serveur (compte) et localement (appareil). */
  function remember(dialog) {
    var box = dialog.querySelector('[data-push-never]');
    if (!box || !box.checked) { return; }
    try { localStorage.setItem('mdl.push-prompt-dismissed', '1'); } catch (error) { /* stockage refusé */ }
    fetch(PROMPT_URL, {
      method: 'POST',
      headers: headers({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ ne_plus_rappeler: true })
    }).catch(function () { /* hors ligne : la fermeture locale suffira */ });
  }

  function initPrompt() {
    var dialog = document.querySelector('[data-push-prompt]');
    if (!dialog) { return; }
    var blocked = dialog.querySelector('[data-push-blocked]');
    var ios = dialog.querySelector('[data-push-ios]');
    var accept = dialog.querySelector('[data-push-accept]');
    var later = dialog.querySelector('[data-push-later]');
    // La fermeture locale est propre au compte : un autre membre sur le même navigateur doit la revoir.
    var dismissKey = 'mdl.push-prompt-dismissed.' + (dialog.getAttribute('data-push-user') || '');
    var laterKey = 'mdl.push-prompt-later.' + (dialog.getAttribute('data-push-user') || '');
    var dismissed = false;
    try { dismissed = localStorage.getItem(dismissKey) === '1'; } catch (error) { dismissed = false; }
    var alreadyAsked = false;
    try { alreadyAsked = sessionStorage.getItem(laterKey) === '1'; } catch (error) { alreadyAsked = false; }

    function close() {
      if (dialog.open && dialog.close) { dialog.close(); }
      else { dialog.removeAttribute('open'); }
    }

    /* « Plus tard » : la fenêtre ne revient pas pendant cette session, seulement à la prochaine ouverture. */
    function postpone() {
      remember(dialog);
      try { sessionStorage.setItem(laterKey, '1'); } catch (error) { /* stockage refusé : elle reviendra */ }
      close();
    }

    function showBlocked() {
      if (blocked) { blocked.hidden = false; }
      if (accept) { accept.textContent = 'Vérifier le réglage'; }
    }

    function onPermission(state) {
      if (state === 'granted') {
        accept.disabled = true;
        activate(dialog.getAttribute('data-push-key')).then(function () {
          remember(dialog);
          close();
          toast('Notifications activées sur cet appareil', 'success');
        }).catch(function () {
          accept.disabled = false;
          toast('Activation impossible sur cet appareil (push indisponible).', 'error');
        });
      } else if (state === 'denied') {
        showBlocked();
        toast('Notifications refusées dans le navigateur.', 'error');
      } else {
        toast('Demande fermée : vous pourrez l\'accepter plus tard.');
      }
    }

    if (dismissed || alreadyAsked) { dialog.remove(); return; }
    if (!supported()) {
      // iPhone/iPad : le push n'existe que depuis l'application installée sur l'écran d'accueil.
      if (!(isIOS() && !isStandalone())) { dialog.remove(); return; }
      if (ios) { ios.hidden = false; }
      if (accept) { accept.hidden = true; }
    } else if (Notification.permission === 'granted') {
      dialog.remove();
      return;
    } else if (Notification.permission === 'denied') {
      showBlocked();
    }

    if (accept) {
      accept.addEventListener('click', function () {
        if (Notification.permission === 'denied') {
          // Le navigateur ne redemandera rien : le réglage se change dans ses options, puis reload.
          toast('Les notifications sont toujours bloquées dans le navigateur.', 'error');
          return;
        }
        requestPermission(onPermission);
      });
    }
    if (later) {
      later.addEventListener('click', postpone);
    }
    dialog.addEventListener('cancel', postpone);

    setTimeout(function () {
      if (dialog.open || document.querySelector('dialog[open]')) { return; }
      if (typeof dialog.showModal === 'function') { dialog.showModal(); }
      else { dialog.setAttribute('open', ''); }
    }, 900);
  }

  document.addEventListener('click', function (event) {
    if (!event.target.closest('[data-request-push]')) { return; }
    if (!('Notification' in window)) { toast('Ce navigateur ne gère pas les notifications.', 'error'); return; }
    requestPermission(function (state) {
      if (state !== 'granted') {
        toast('Notifications refusées : vous garderez le badge et l\'e-mail.', 'error');
        return;
      }
      if (!supported()) { toast('Push indisponible sur ce navigateur.', 'error'); return; }
      fetchKey().then(activate).then(function () {
        toast('Notifications activées sur cet appareil', 'success');
      }).catch(function () {
        toast('Abonnement impossible (clés VAPID absentes ?).', 'error');
      });
    });
  });

  window.mdlPush = { sync: sync, activate: activate };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { initPrompt(); sync(); });
  } else {
    initPrompt();
    sync();
  }
})();

/* ---------------------------------------------------------------- glisser-déposer */
(function () {
  'use strict';
  document.addEventListener('DOMContentLoaded', function () {
    var form = document.querySelector('form[data-dropzone]');
    var zone = document.querySelector('[data-dropzone-target]');
    if (!form || !zone) { return; }
    var input = form.querySelector('input[type=file]');
    ['dragenter', 'dragover'].forEach(function (name) {
      zone.addEventListener(name, function (event) { event.preventDefault(); zone.classList.add('is-over'); });
    });
    ['dragleave', 'drop'].forEach(function (name) {
      zone.addEventListener(name, function (event) { event.preventDefault(); zone.classList.remove('is-over'); });
    });
    zone.addEventListener('drop', function (event) {
      if (!input || !event.dataTransfer) { return; }
      input.files = event.dataTransfer.files;
      var label = zone.querySelector('p');
      if (label) { label.textContent = event.dataTransfer.files.length + ' fichier(s) prêt(s) à être déposé(s).'; }
    });
  });
})();

/* ---------------------------------------------------------------- cloche notifications */
/* ---------------------------------------------------------------- cloche notifications */
(function () {
  'use strict';

  function initBell() {
    var toggle = document.querySelector('[data-bell-toggle]');
    var panel = document.querySelector('[data-bell-panel]');
    if (!toggle || !panel) { return; }
    var loaded = false;

    function fermer() { panel.hidden = true; }

    function charger() {
      fetch('/notifications/panneau/', { headers: { 'x-requested-with': 'fetch' } })
        .then(function (reponse) { return reponse.json(); })
        .then(function (data) {
          var list = panel.querySelector('[data-bell-list]');
          list.innerHTML = '';
          if (!data.items || !data.items.length) {
            var vide = document.createElement('li');
            vide.className = 'bell-empty';
            vide.textContent = 'Aucune notification non lue.';
            list.appendChild(vide);
            return;
          }
          data.items.forEach(function (item) {
            var li = document.createElement('li');
            var a = document.createElement('a');
            a.href = '/notifications/' + item.id + '/';
            var titre = document.createElement('span');
            titre.className = 'bell-title';
            titre.textContent = item.title;
            var date = document.createElement('span');
            date.className = 'bell-date';
            date.textContent = item.at;
            a.appendChild(titre);
            a.appendChild(date);
            li.appendChild(a);
            list.appendChild(li);
          });
        })
        .catch(function () {
          var list = panel.querySelector('[data-bell-list]');
          list.innerHTML = '<li class="bell-empty">Impossible de charger les notifications.</li>';
        });
    }

    toggle.addEventListener('click', function (event) {
      event.stopPropagation();
      if (panel.hidden) {
        panel.hidden = false;
        if (!loaded) { loaded = true; charger(); }
      } else {
        fermer();
      }
    });

    document.addEventListener('click', function (event) {
      if (!panel.hidden && !event.target.closest('.bell-wrap')) { fermer(); }
    });

    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && !panel.hidden) { fermer(); }
    });

    var markall = panel.querySelector('[data-bell-markall]');
    if (markall) {
      markall.addEventListener('submit', function (event) {
        event.preventDefault();
        fetch(markall.action, {
          method: 'POST',
          body: new FormData(markall),
          headers: { 'x-requested-with': 'fetch' }
        }).then(function () { window.location.reload(); })
          .catch(function () { window.location.reload(); });
      });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initBell);
  } else {
    initBell();
  }
})();

/* ------------------------------------------- acceptation obligatoire de la charte */
(function () {
  'use strict';
  var gate = document.querySelector('[data-charte-gate]');
  if (!gate) { return; }
  var form = gate.querySelector('[data-charte-form]');
  var box = form && form.querySelector('input[name="accept"]');
  var error = gate.querySelector('[data-charte-error]');
  var card = gate.querySelector('.charte-gate-card');
  if (card) { card.focus(); }
  if (!form || !box) { return; }
  form.addEventListener('submit', function (event) {
    if (!box.checked) {
      event.preventDefault();
      if (error) { error.hidden = false; }
      box.focus();
    }
  });
})();
