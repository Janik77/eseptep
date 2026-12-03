/* Keep the real multipart input in the tab order and submission. */
(() => {
  // A language change preserves the live FileList node but replaces its surrounding markup.
  const bindings = new WeakMap();
  const initialize = () => document.querySelectorAll('[data-file-picker]').forEach(root => {
    const input = root.querySelector('input[type=file]');
    const zone = root.querySelector('.journey-file__zone');
    const chosen = root.querySelector('[data-file-chosen]');
    const name = root.querySelector('[data-file-name]');
    const remove = root.querySelector('[data-file-remove]');
    const status = root.querySelector('[data-file-status]');
    const error = root.querySelector('[data-file-error]');
    if (!input || !zone || !chosen || !name || !remove || !status || !error) return;

    const previous = bindings.get(input);
    if (previous?.root === root) return;
    previous?.controller.abort();
    const controller = new AbortController();
    const options = {signal: controller.signal};
    bindings.set(input, {root, controller});

    const append = (...ids) => [...new Set(ids.filter(id => id && document.getElementById(id)))].join(' ');
    const describedBy = append(...(input.getAttribute('aria-describedby') || '').split(' '),
      input.id + '-format', input.id + '-drop-error',
      input.id === 'id_file' && 'plan-file-selection-error');
    input.setAttribute('aria-describedby', describedBy);
    const pickLabel = root.querySelector('.journey-file__pick').textContent.trim();
    const replaceLabel = root.querySelector('.journey-file__replace').textContent.trim();
    root.dataset.enhanced = 'true';

    function display(message) {
      const file = input.files?.[0];
      chosen.hidden = !file;
      name.textContent = file ? file.name : '';
      root.toggleAttribute('data-has-file', !!file);
      input.setAttribute('aria-label', file ? replaceLabel : pickLabel);
      status.textContent = message || (file ? root.dataset.ready + ': ' + file.name : '');
    }
    function setDropError(message) {
      error.textContent = message;
      error.hidden = !message;
    }
    input.addEventListener('change', () => {
      setDropError('');
      display();
    }, options);
    remove.addEventListener('click', () => {
      input.value = '';
      input.dispatchEvent(new Event('change', {bubbles: true}));
      display(root.dataset.removed);
      input.focus();
    }, options);
    let nesting = 0;
    const isFiles = e => Array.from(e.dataTransfer?.types || []).includes('Files');
    zone.addEventListener('dragenter', e => {
      if (!isFiles(e)) return;
      e.preventDefault();
      ++nesting;
      root.dataset.drag = 'true';
    }, options);
    zone.addEventListener('dragover', e => {
      if (!isFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
      root.dataset.drag = 'true';
    }, options);
    zone.addEventListener('dragleave', e => {
      if (!isFiles(e)) return;
      nesting = Math.max(0, nesting - 1);
      if (!nesting) delete root.dataset.drag;
    }, options);
    zone.addEventListener('drop', e => {
      if (!isFiles(e)) return;
      e.preventDefault();
      delete root.dataset.drag;
      nesting = 0;
      const files = e.dataTransfer.files;
      if (files.length !== 1) return setDropError(root.dataset.one);
      input.files = files;
      input.dispatchEvent(new Event('change', {bubbles: true}));
      input.focus({preventScroll: true});
    }, options);
    window.addEventListener('pageshow', () => { delete root.dataset.drag; display(); }, options);
    display();
  });
  initialize();
  document.addEventListener('DOMContentLoaded', initialize);
})();
