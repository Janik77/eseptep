/* Navigation only. Room and purchase calculation remain server-owned. */
(() => {
  let selection = null;
  const root = () => document.getElementById('whole-result');
  const key = () => 'eseptep:room:' + root()?.dataset.planUpload;
  const target = event => event.target instanceof Element ? event.target : null;

  function select(index, { open = false, scroll = false } = {}) {
    const sheet = root();
    const row = sheet?.querySelector('[data-floor-row="' + index + '"]');
    if (!row) return;
    selection = index;
    try { sessionStorage.setItem(key(), index); } catch {}
    sheet.querySelectorAll('[data-floor-row]').forEach(item =>
      item.classList.toggle('is-floor-active', item === row));
    sheet.querySelectorAll('[data-floor-map]').forEach(item => {
      if (item.dataset.floorMap === index) item.setAttribute('aria-current', 'true');
      else item.removeAttribute('aria-current');
    });
    const tip = sheet.querySelector('[data-floor-tip]');
    if (tip) tip.hidden = true;
    const summary = row.querySelector('summary');
    const status = sheet.querySelector('[data-floor-selection]');
    if (status) {
      const room = summary?.querySelector('span:first-child')?.textContent.trim();
      const size = summary?.querySelector('.whole-room-area')?.textContent.trim();
      const coverage = row.querySelector('select[name="finish"]')?.selectedOptions[0]?.textContent.trim();
      status.textContent = [room, size, coverage].filter(Boolean).join(' · ');
      status.hidden = false;
    }
    if (open) row.querySelector('details').open = true;
    if (scroll) {
      const finish = row.querySelector('select[name="finish"]');
      finish?.focus({preventScroll:true});
      row.scrollIntoView({block:'nearest'});
    }
  }

  function restore() {
    let saved = selection;
    if (saved === null) {
      try { saved = sessionStorage.getItem(key()); } catch {}
    }
    if (saved && /^[0-9]{1,2}$/.test(saved)) select(saved);
  }

  document.addEventListener('click', event => {
    const node = target(event);
    const polygon = node?.closest('[data-floor-map]');
    if (polygon) {
      event.preventDefault();
      select(polygon.dataset.floorMap, {scroll:true});
      return;
    }
    const rowControl = node?.closest('[data-floor-select]');
    if (rowControl) select(rowControl.dataset.floorSelect);
  });
  document.addEventListener('focusin', event => {
    const editor = target(event)?.closest('[data-floor-edit]');
    if (editor) select(editor.dataset.floorEdit);
  });
  document.addEventListener('eseptep:estimate-rendered', restore);
  window.addEventListener('pageshow', restore);
  restore();
})();
