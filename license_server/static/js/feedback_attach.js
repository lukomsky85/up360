/* Вложения к обращениям: несколько файлов, вставка скриншота (Ctrl+V), перетаскивание, превью.
   Подключение: FeedbackAttach.init({input, list, targets:[textarea…], dropZone:form, max:5, maxSize:10*1024*1024}).
   Файлы остаются в обычном <input type="file" multiple>, форма отправляется как раньше. */
(function (w) {
  'use strict';
  var EXT = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf', 'doc', 'docx', 'xls', 'xlsx', 'txt', 'log', 'zip'];
  var IMG = ['png', 'jpg', 'jpeg', 'gif', 'webp'];
  var styled = false;

  function css() {
    if (styled) return; styled = true;
    var s = document.createElement('style');
    s.textContent =
      '.fa-list{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}' +
      '.fa-chip{display:flex;align-items:center;gap:8px;max-width:240px;padding:4px 6px 4px 4px;border:1px solid #e8ecf0;border-radius:10px;background:#fff;font-size:.75rem;color:#334155}' +
      '.fa-chip img,.fa-chip .fa-ico{width:34px;height:34px;border-radius:7px;object-fit:cover;flex:none;background:#f1f5f9;display:flex;align-items:center;justify-content:center}' +
      '.fa-chip .fa-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:140px}' +
      '.fa-chip small{color:#94a3b8;display:block}' +
      '.fa-chip button{border:none;background:none;color:#94a3b8;font-size:1rem;line-height:1;cursor:pointer;padding:2px 4px}' +
      '.fa-chip button:hover{color:#dc2626}' +
      '.fa-error{flex-basis:100%;color:#dc2626;font-size:.75rem}' +
      '.fa-drop{outline:2px dashed #1a56db;outline-offset:-4px}';
    document.head.appendChild(s);
  }
  function ext(name) { var i = name.lastIndexOf('.'); return i < 0 ? '' : name.slice(i + 1).toLowerCase(); }
  function size(n) { return n < 1024 ? n + ' Б' : n < 1048576 ? Math.round(n / 1024) + ' КБ' : (n / 1048576).toFixed(1) + ' МБ'; }
  function stamp() {
    var d = new Date(), p = function (x) { return (x < 10 ? '0' : '') + x; };
    return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '-' + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
  }

  function init(o) {
    css();
    var input = o.input, list = o.list, max = o.max || 5, maxSize = o.maxSize || 10 * 1024 * 1024;
    var files = [], seq = 0;
    if (!input || !list) return null;
    input.multiple = true;
    list.classList.add('fa-list');
    var canSync = typeof w.DataTransfer !== 'undefined';

    function sync() {
      if (!canSync) return;
      var dt = new w.DataTransfer();
      files.forEach(function (f) { dt.items.add(f); });
      try { input.files = dt.files; } catch (e) {}
    }
    function render(errors) {
      list.innerHTML = '';
      files.forEach(function (f, i) {
        var chip = document.createElement('div'); chip.className = 'fa-chip';
        var thumb;
        if (IMG.indexOf(ext(f.name)) !== -1 && w.URL && w.URL.createObjectURL) {
          thumb = document.createElement('img'); thumb.src = w.URL.createObjectURL(f); thumb.alt = '';
        } else { thumb = document.createElement('span'); thumb.className = 'fa-ico'; thumb.textContent = '📄'; }
        var t = document.createElement('div');
        var n = document.createElement('div'); n.className = 'fa-name'; n.title = f.name; n.textContent = f.name;
        var sm = document.createElement('small'); sm.textContent = size(f.size);
        t.appendChild(n); t.appendChild(sm);
        var b = document.createElement('button'); b.type = 'button'; b.title = 'Убрать'; b.textContent = '×';
        b.addEventListener('click', function () { files.splice(i, 1); sync(); render(); });
        chip.appendChild(thumb); chip.appendChild(t); chip.appendChild(b); list.appendChild(chip);
      });
      (errors || []).forEach(function (m) {
        var e = document.createElement('div'); e.className = 'fa-error'; e.textContent = m; list.appendChild(e);
      });
    }
    function add(incoming) {
      var errors = [];
      Array.prototype.forEach.call(incoming, function (f) {
        var e = ext(f.name);
        if (EXT.indexOf(e) === -1) { errors.push(f.name + ': формат не поддерживается'); return; }
        if (f.size > maxSize) { errors.push(f.name + ': больше ' + size(maxSize)); return; }
        if (f.size === 0) { errors.push(f.name + ': пустой файл'); return; }
        var dup = files.some(function (x) { return x.name === f.name && x.size === f.size && x.lastModified === f.lastModified; });
        if (dup) return;
        if (files.length >= max) { errors.push(f.name + ': не больше ' + max + ' файлов за раз'); return; }
        files.push(f);
      });
      sync(); render(errors);
    }

    input.addEventListener('change', function () {
      var chosen = Array.prototype.slice.call(input.files || []);
      if (!canSync) { files = chosen; render(); return; }     // без DataTransfer остаётся обычное поведение поля
      add(chosen);
    });
    (o.targets || []).forEach(function (el) {
      el.addEventListener('paste', function (ev) {
        var cd = ev.clipboardData; if (!cd || !cd.files || !cd.files.length) return;
        if (cd.getData && cd.getData('text')) return;              // обычная вставка текста не трогаем
        var arr = Array.prototype.map.call(cd.files, function (f) {
          var named = /^image\.(png|jpe?g|gif|webp)$/i.test(f.name) || !f.name;
          if (!named) return f;
          var e = (f.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
          return new File([f], 'screenshot-' + stamp() + (++seq > 1 ? '-' + seq : '') + '.' + e, {type: f.type, lastModified: f.lastModified});
        });
        ev.preventDefault(); add(arr);
      });
    });
    var dz = o.dropZone;
    if (dz) {
      ['dragenter', 'dragover'].forEach(function (n) {
        dz.addEventListener(n, function (ev) {
          if (ev.dataTransfer && Array.prototype.indexOf.call(ev.dataTransfer.types || [], 'Files') !== -1) { ev.preventDefault(); dz.classList.add('fa-drop'); }
        });
      });
      ['dragleave', 'dragend'].forEach(function (n) { dz.addEventListener(n, function () { dz.classList.remove('fa-drop'); }); });
      dz.addEventListener('drop', function (ev) {
        dz.classList.remove('fa-drop');
        if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) { ev.preventDefault(); add(ev.dataTransfer.files); }
      });
    }
    return {add: add, files: function () { return files.slice(); }};
  }
  w.FeedbackAttach = {init: init};
})(window);
