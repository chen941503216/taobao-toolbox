// Offline interaction contract: standard Node only, no browser or network.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(0, 'utf8');
function element(extra = {}) {
  const listeners = {}, classes = new Set();
  return Object.assign({listeners, hidden: false, tagName: 'DIV',
    addEventListener(name, fn) { listeners[name] = fn; },
    classList: {add: x => classes.add(x), remove: x => classes.delete(x), contains: x => classes.has(x)},
    setAttribute(name, value) { this[name] = value; },
    scrollIntoView() { this.scrolled = true; }
  }, extra);
}
const cards = ['done', 'dry', 'failed', 'skipped'].map((group, i) => element({dataset: {group}, textContent: `${i} 商品${i} 备注`}));
const buttons = ['all', 'done', 'dry', 'failed', 'skipped'].map(filter => element({dataset: {filter}}));
const search = element({value: '', tagName: 'INPUT'}), count = element(), close = element(), preview = element();
const thumbnail = element({getAttribute: name => name === 'src' ? 'proofs/1234567890123/media.png' : null});
const dialog = element({open: false, showModal() { this.open = true; }, close() { this.open = false; }, querySelector: name => name === 'img' ? preview : close});
const document = element({
  querySelector: selector => ({'#search': search, '#visible-count': count, dialog})[selector],
  querySelectorAll: selector => ({article: cards, '[data-filter]': buttons, 'article img': [thumbnail]})[selector]
});
vm.runInNewContext(source, {document, fetch() { throw new Error('Network forbidden'); }});
assert.equal(count.textContent, '4 个链接');
buttons[1].listeners.click();
assert.deepEqual(cards.map(c => c.hidden), [false, true, true, true]);
assert.equal(buttons[1]['aria-pressed'], 'true');
buttons[0].listeners.click();
search.value = '商品2'; search.listeners.input();
assert.deepEqual(cards.map(c => c.hidden), [true, true, false, true]);
search.value = ''; search.listeners.input();
function key(value, target = document) { document.listeners.keydown({key: value, target, preventDefault() {}}); }
key('j'); assert.ok(cards[0].classList.contains('active'));
key('ArrowDown'); assert.ok(cards[1].classList.contains('active'));
key('k'); assert.ok(cards[0].classList.contains('active'));
key('ArrowDown', search); assert.ok(cards[0].classList.contains('active'));
thumbnail.listeners.click();
assert.equal(dialog.open, true); assert.equal(preview.src, 'proofs/1234567890123/media.png');
key('j'); assert.ok(cards[0].classList.contains('active'));
close.listeners.click(); assert.equal(dialog.open, false);
search.value = 'no-match'; search.listeners.input(); key('j');
assert.equal(count.textContent, '0 个链接');
console.log('visual interaction contract passed: filter, search, keyboard, lightbox, no network');
