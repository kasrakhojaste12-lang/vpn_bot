// Exercise the real inline client with fake Telegram, storage and API responses.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '../webapp/index.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const store = new Map();
const storage = {
  getItem: key => store.get(key), setItem: (key, value) => store.set(key, value), removeItem: key => store.delete(key),
};
const requests = [], alerts = [], confirms = [];
let cardNumber, services = [{id: 123, renewable: true}], paid = null, loseReply = true, failRefresh = false;
async function fetch(url, opts) {
  const body = opts.body && JSON.parse(opts.body);
  requests.push({url, body});
  const ok = data => ({ok: true, json: async () => data});
  switch (url) {
    case '/api/me':
      if (failRefresh) throw Error('refresh failed');
      return ok({id: 77, first_name: 'test', balance: 1000});
    case '/api/plans': return ok({plans: [{key: 'vol', title: '30 گیگ', price: 200, volume_gb: 30, duration_days: 30}], custom: null});
    case '/api/payment-info': return ok({card_number: cardNumber, card_holder: 'test'});
    case '/api/transactions': return ok({transactions: []});
    case '/api/support': return ok({support: 'support'});
    case '/api/services': return ok({services});
    case '/api/quote': return ok({expected_plan: {title: 'test', price: 200}, expected_amount: 200});
    case '/api/order-status': return ok(paid || {ok: false});
    case '/api/abandon-order': return ok({ok: false, abandoned: true});
    case '/api/buy': return ok({ok: true, tx_id: 200, idempotency_key: body.idempotency_key, uid: 77, status: 'provisioned'});
    case '/api/renew':
      if (loseReply) throw Error('lost response');
      failRefresh = true;
      return ok({ok: true, tx_id: 100, idempotency_key: body.idempotency_key, uid: 77, status: 'provisioned'});
    default: throw Error(url);
  }
}
const tick = () => new Promise(resolve => setImmediate(resolve));
async function start(localStorage = storage) {
  const els = {};
  const element = key => els[key] ||= {
    dataset: {renew: '123', go: 'services'}, classList: {toggle(name, on) { this[name] = on; },add(){},remove(){}},
    addEventListener(type, cb) { this['on'+type] = cb; }, querySelectorAll: () => [], focus(){},
    // The checkout sheet: answer it with the next queued choice, by default «پرداخت».
    showModal() {
      this.open = true;
      queueMicrotask(() => {
        if (!this.innerHTML.includes('id="pay"')) return;
        if (confirms.shift() ?? true) element('pay').onclick(); else this.close();
      });
    },
    close() { this.open = false; this.onclose(); },
  };
  const document = {getElementById: element, querySelector: element, addEventListener(){},
    querySelectorAll: key => [element(key)]};
  const tg = {ready(){},expand(){},initData:'user',showAlert: msg => alerts.push(msg),
    showConfirm: (msg, callback) => callback(confirms.shift() ?? true)};
  vm.runInNewContext(script, {document, localStorage, window:{Telegram:{WebApp:tg},scrollTo(){}},
    fetch, FormData: class {}, setTimeout(){}, clearTimeout(){}});
  await tick();
  element('nav [data-go]').onclick();
  await tick();
  return {renew: element('[data-renew]'), retry: element('retry-checkout'), nav: element('nav [data-go]'), buy: element('buy-btn'), plans: element('plans'), radios: element('#plans [name=plan]'), card: element('card-copy')};
}
(async () => {
  const attempts = () => requests.filter(r => r.url === '/api/renew');
  let page = await start();
  page.renew.onclick(); await tick();
  assert.equal(attempts().length, 1);
  const key = attempts()[0].body.idempotency_key;
  page = await start();
  loseReply = false;
  await page.retry.onclick(); await tick();
  assert.equal(attempts()[1].body.idempotency_key, key);
  assert.equal(store.size, 0);
  assert.match(alerts.at(-1), /وضعیت سفارش ثبت شد/);
  assert.equal(page.renew.disabled, true);
  page.renew.onclick(); await tick();
  assert.equal(attempts().length, 2);
  failRefresh = false; loseReply = true;
  page = await start();
  page.renew.onclick(); await tick();
  paid = {ok: true, tx_id: 101, uid: 77, idempotency_key: attempts()[2].body.idempotency_key};
  page = await start();
  await page.retry.onclick(); await tick();
  assert.equal(attempts().length, 3);
  assert.equal(store.size, 0);
  paid = null;
  page = await start();
  page.renew.onclick(); await tick();
  confirms.push(false, true);
  await page.retry.onclick(); await tick();
  assert.equal(requests.at(-1).url, '/api/abandon-order');
  assert.equal(store.size, 0);
  page = await start({getItem(){throw Error('disabled');}});
  page.renew.onclick(); await tick();
  assert.match(alerts.at(-1), /ذخیره‌سازی مرورگر/);
  assert.equal(attempts().length, 4);
  // Only a blu card may look like one: a wrong bank on the card would mislead the payer.
  for (const [number, blu] of [['6219-8619-1234-5678', true], ['6219861812345678', true], ['6219-8612-1234-5678', false], ['6037-9912-3456-7890', false]]) {
    cardNumber = number; failRefresh = false;
    page = await start();
    page.nav.dataset.go = 'wallet';
    page.nav.onclick(); await tick();
    assert.equal(page.card.classList.blu, blu, number);
  }
  // A purchase names the service it is for: the latest one that can grow, else a new one.
  const service = (username, status) => ({id: 1, kind: 'paid', username, title: username, status, extendable: status === 'active'});
  for (const [list, target] of [[[], undefined], [[service('a', 'active'), service('b', 'active')], 'a'],
    [[service('a', 'limited'), service('b', 'active')], ''], [[service('a', 'limited')], undefined]]) {
    services = list; failRefresh = false;
    page = await start();
    page.nav.dataset.go = 'buy'; Object.assign(page.radios, {value: 'vol', checked: true, closest: () => page.radios});
    page.nav.onclick(); await tick();
    assert.match(page.plans.innerHTML, /۳۰ گیگابایت/); assert.doesNotMatch(page.plans.innerHTML, /گیگ(?!ابایت)/); // the size is not said twice
    await page.buy.onclick(); await tick();
    assert.equal(requests.findLast(r => r.url === '/api/buy').body.target, target, JSON.stringify(list));
    assert.equal(store.size, 0);
  }
})().catch(err => {console.error(err); process.exitCode = 1;});
