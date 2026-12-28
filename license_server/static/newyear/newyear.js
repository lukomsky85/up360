/* Новогодняя тема: поздравление с обратным отсчётом, снег, выключатель. Без внешних библиотек и запросов. */
(function () {
  'use strict';
  var root = document.getElementById('ny-root');
  if (!root || !document.body) return;
  var body = document.body;
  var ribbon = root.querySelector('.ny-ribbon'), garland = root.querySelector('.ny-garland');
  var canvas = root.querySelector('#ny-snow'), toggle = root.querySelector('#ny-toggle');
  var reduce = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

  function lsGet(k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { window.localStorage.setItem(k, v); } catch (e) {} }

  // Гирлянда и поздравление — обёртка НАД <body>: так они не зависят от вёрстки страницы
  // (на страницах регистрации body — flex-контейнер, и вложенные в него блоки встали бы рядом с формой).
  var html = document.documentElement;
  var top = document.createElement('div');
  top.className = 'ny-top';
  top.appendChild(garland); top.appendChild(ribbon);
  html.insertBefore(top, body);
  var inline = {min: body.style.minHeight, h: body.style.height};
  function isFull(v) { return v === '100vh' || Math.abs(parseFloat(v) - window.innerHeight) < 2; }
  function layout() {                       // страницы высотой «на весь экран» укорачиваем на высоту обёртки — без лишней прокрутки
    body.style.minHeight = inline.min; body.style.height = inline.h;
    if (off) { html.style.removeProperty('--ny-h'); return; }
    var h = top.offsetHeight || 0;
    html.style.setProperty('--ny-h', h + 'px');
    var cs = window.getComputedStyle(body);
    if (isFull(cs.minHeight)) body.style.minHeight = 'calc(100vh - ' + h + 'px)';
    if (isFull(cs.height)) body.style.height = 'calc(100vh - ' + h + 'px)';
  }

  var off = lsGet('ny-off') === '1';
  var closedAt = parseInt(lsGet('ny-ribbon-closed') || '0', 10);
  if (closedAt && Date.now() - closedAt < 864e5) ribbon.hidden = true;     // закрыли — не показываем сутки

  function apply() {
    root.classList.add('ny-ready');
    html.classList.toggle('ny-on', !off);
    body.classList.toggle('ny-on', !off);
    toggle.setAttribute('aria-pressed', off ? 'true' : 'false');
    toggle.title = off ? 'Включить новогоднее оформление' : 'Выключить новогоднее оформление';
    toggle.setAttribute('aria-label', toggle.title);
    off ? stopSnow() : startSnow();
    layout();
  }
  toggle.addEventListener('click', function () { off = !off; lsSet('ny-off', off ? '1' : '0'); apply(); });
  ribbon.querySelector('button').addEventListener('click', function () {
    ribbon.hidden = true; lsSet('ny-ribbon-closed', String(Date.now())); layout();
  });

  // ── обратный отсчёт до 00:00 по Москве ──
  var cd = ribbon.querySelector('.ny-count'), msg = ribbon.querySelector('.ny-msg');
  var target = Date.parse(root.getAttribute('data-target'));
  var year = root.getAttribute('data-year');
  var phase = root.getAttribute('data-phase');
  var timer = null;
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function showAfter() {
    phase = 'after';
    msg.innerHTML = 'С Новым <b>' + year + '</b> годом! Лёгкого вам семестра и расписания без конфликтов 🎄';
    cd.hidden = true;
    if (timer) { clearInterval(timer); timer = null; }
  }
  function tick() {
    var ms = target - Date.now();
    if (isNaN(ms) || ms <= 0) { showAfter(); return; }
    var s = Math.floor(ms / 1000), d = Math.floor(s / 86400); s -= d * 86400;
    var h = Math.floor(s / 3600); s -= h * 3600; var m = Math.floor(s / 60); s -= m * 60;
    cd.textContent = 'до Нового года: ' + d + ' дн. ' + pad(h) + ':' + pad(m) + ':' + pad(s);
  }
  if (phase === 'before' && !isNaN(target)) { tick(); if (phase === 'before') timer = setInterval(tick, 1000); }
  else showAfter();

  // ── снег ──
  var ctx = null, flakes = [], raf = 0, running = false, last = 0, W = 0, H = 0, dpr = 1;
  function size() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
    if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    var n = Math.min(W < 640 ? 42 : 105, Math.round(W * H / 20000));
    while (flakes.length < n) flakes.push(make(true));
    flakes.length = n;
  }
  function make(anywhere) {
    return {x: Math.random() * W, y: anywhere ? Math.random() * H : -8, r: 1 + Math.random() * 2.4,
            vy: 0.35 + Math.random() * 0.9, ph: Math.random() * 6.28, sw: 0.4 + Math.random() * 0.9};
  }
  function frame(t) {
    raf = requestAnimationFrame(frame);
    if (t - last < 33) return;                                   // ~30 кадров/с — экономим батарею
    last = t;
    ctx.clearRect(0, 0, W, H);
    for (var i = 0; i < flakes.length; i++) {
      var f = flakes[i];
      f.y += f.vy * 1.6; f.ph += 0.02; f.x += Math.sin(f.ph) * f.sw;
      if (f.y > H + 8) { flakes[i] = f = make(false); }
      if (f.x < -8) f.x = W + 8; else if (f.x > W + 8) f.x = -8;
      ctx.beginPath(); ctx.arc(f.x, f.y, f.r, 0, 6.2832);
      ctx.fillStyle = 'rgba(255,255,255,.95)'; ctx.fill();
      ctx.lineWidth = 1; ctx.strokeStyle = 'rgba(140,170,230,.6)'; ctx.stroke();    // видно и на светлом фоне
    }
  }
  function startSnow() {
    if (running || reduce || off || document.hidden) return;
    if (!ctx) { ctx = canvas.getContext && canvas.getContext('2d'); if (!ctx) return; size(); }
    running = true; last = 0; raf = requestAnimationFrame(frame);
  }
  function stopSnow() {
    running = false; if (raf) cancelAnimationFrame(raf); raf = 0;
    if (ctx) ctx.clearRect(0, 0, W, H);
  }
  document.addEventListener('visibilitychange', function () { document.hidden ? stopSnow() : startSnow(); });
  var rt = 0;
  window.addEventListener('resize', function () { clearTimeout(rt); rt = setTimeout(function () { if (ctx) size(); layout(); }, 150); });
  window.addEventListener('load', layout);              // после загрузки шрифтов высота плашки может измениться

  apply();
})();
