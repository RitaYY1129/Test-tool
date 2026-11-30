const emit = (type, data) => console.log('TESTPILOT:' + JSON.stringify({ type, ...data }));
const pause = (ms) => new Promise(resolve => setTimeout(resolve, ms));
const origin = new URL(replay.baseUrl).origin;
const deadline = Date.now() + replay.timeout;
const values = { ...replay.variables };
const timeout = () => Math.max(1, Math.min(30000, deadline - Date.now()));
let task, page, popupGuard, ready = false, blocked = false;

async function checkEnvironment() {
  const url = new URL(await page.url());
  if (url.origin !== origin || await page.evaluate(() => !!window[Symbol.for('testpilot.replay.blocked')])) {
    blocked = true;
    throw new Error('outside environment');
  }
}

function lookup({ spec, locate, inspectInput, privateInput }) {
  const css = element => {
    const path = [];
    while (element?.nodeType === 1) {
      const parent = element.parentElement;
      const position = parent ? Array.from(parent.children).indexOf(element) + 1 : 1;
      path.unshift(`${element.localName}:nth-child(${position})`);
      element = parent;
    }
    return path.join(' > ');
  };
  let matches;
  if (spec.by === 'css') matches = [...document.querySelectorAll(spec.value)];
  else if (spec.by === 'testid') matches = [...document.querySelectorAll(`[data-testid="${CSS.escape(spec.value)}"]`)];
  else {
    const clean = (value) => (value ?? '').trim().replace(/\s+/g, ' ');
    const name = (node) => clean(node.getAttribute('aria-labelledby')?.split(/\s+/).map(id => document.getElementById(id)?.textContent).join(' ') ||
      node.getAttribute('aria-label') || [...(node.labels ?? [])].map(label => label.textContent).join(' '));
    if (spec.by === 'label') {
      matches = [...document.querySelectorAll('input, textarea, select, button, [aria-label], [aria-labelledby]')]
        .filter(node => name(node) === clean(spec.value));
    } else {
      const implicit = { button: 'button, input[type=button], input[type=submit]', heading: 'h1,h2,h3,h4,h5,h6',
        link: 'a[href]', textbox: 'textarea,input:not([type]),input[type=text],input[type=email],input[type=search],input[type=tel],input[type=url]',
        checkbox: 'input[type=checkbox]', combobox: 'select:not([multiple])', row: 'tr', cell: 'td', columnheader: 'th' };
      matches = [...document.querySelectorAll(`[role="${CSS.escape(spec.value)}"]${implicit[spec.value] ? ',' + implicit[spec.value] : ''}`)]
        .filter(node => (!node.getAttribute('role') || node.getAttribute('role') === spec.value) &&
          (name(node) || clean(node.textContent) || clean(node.value)) === clean(spec.name));
    }
  }
  if (inspectInput) {
    if (matches.length !== 1) return true;
    const node = matches[0];
    const metadata = ['type', 'name', 'id', 'autocomplete', 'aria-label'].map(name => node.getAttribute(name) || '').join(' ');
    const sensitive = privateInput || /password|passwd|secret|token|api.?key|one-time-code|密码|令牌|验证码/i.test(metadata);
    if (sensitive) node.setAttribute('data-testpilot-private', '');
    return sensitive;
  }
  if (matches.length > 1) throw new Error('ambiguous selector');
  if (!matches.length) return null;
  return locate ? css(matches[0]) : matches[0].innerText?.trim() ?? '';
}

async function selectorFor(spec, action) {
  if (spec.by === 'role') return `loc=role:${spec.value}[name=${JSON.stringify(spec.name)}]`;
  if (spec.by === 'css') return `loc=css:${spec.value}`;
  if (spec.by === 'testid') return `loc=css:[data-testid=${JSON.stringify(spec.value)}]`;
  const end = Date.now() + timeout();
  do {
    const css = await page.evaluate(lookup, { spec, locate: true });
    if (css) return `loc=css:${css}`;
    if (action === 'expect_hidden') return null;
    await pause(100);
  } while (Date.now() < end);
  throw new Error('missing selector');
}

async function runStep(step) {
  let inputHidden;
  if (step.action === 'goto' || step.action === 'reload') {
    const url = step.action === 'goto' ? new URL(step.path, replay.baseUrl) : new URL(await page.url());
    if (url.origin !== origin) throw new Error('outside environment');
    if (step.action === 'reload') {
      const before = await page.evaluate(() => performance.timeOrigin);
      await page.cdp('Page.reload', {}, { timeout: timeout() });
      await page.waitForFunction(start => performance.timeOrigin !== start && document.readyState !== 'loading', before, { timeout: timeout() });
    } else await page.goto(url.href, { timeout: timeout(), waitUntil: 'domcontentloaded' });
    const state = await page.evaluate(() => ({ url: location.href, code: performance.getEntriesByType('navigation')[0]?.responseStatus ?? 0 }));
    const committed = new URL(state.url);
    if (committed.origin !== origin) { blocked = true; throw new Error('outside environment'); }
    if (state.code >= 400) return { status: 'failed', status_code: state.code, message: '页面返回 HTTP ' + state.code };
    const hashRoute = committed.hash.startsWith('#/') ? committed.hash.split('?')[0] : '';
    return { status: 'passed', page_path: committed.pathname + hashRoute };
  }
  const value = String(step.value ?? '').replace(/\$\{([^{}]+)\}/g, (match, key) => String(values[key] ?? match));
  if (step.action === 'expect_title') {
    await page.waitForFunction(expected => document.title === expected, value, { timeout: timeout() });
  } else if (step.action === 'expect_text' || step.action === 'extract_text') {
    const end = Date.now() + timeout();
    while (true) {
      const text = await page.evaluate(lookup, { spec: step.locator });
      if (step.action === 'extract_text' && text !== null) { values[step.variable] = text; break; }
      if (step.action === 'expect_text' && text?.replace(/\s+/g,' ') === value.trim().replace(/\s+/g,' ')) break;
      if (Date.now() >= end) throw new Error('text unavailable');
      await pause(100);
    }
  } else {
    const selector = await selectorFor(step.locator, step.action);
    if (step.action === 'expect_hidden') {
      if (selector) await page.waitForSelector(selector, { state: 'hidden', timeout: timeout() });
    } else {
      await page.waitForSelector(selector, { state: 'visible', timeout: timeout() });
      await checkEnvironment();
      let receipt;
      if (step.action === 'fill' || step.action === 'select') {
        inputHidden = await page.evaluate(lookup, { spec: step.locator, inspectInput: true, privateInput: step.privateInput });
      }
      if (step.action === 'click') receipt = await page.click(selector, { label: '执行用例点击步骤' });
      else if (step.action === 'fill') receipt = await page.fill(selector, value);
      else if (step.action === 'select') receipt = await page.selectOption(selector, value);
      else if (step.action === 'press_enter') receipt = await page.press(selector, 'Enter');
      if (receipt?.dialog) throw new Error('dialog');
      await pause(160);
    }
  }
  return { status: 'passed', ...(inputHidden ? { input_hidden: true } : {}) };
}

let failed = false;
let finished = 0;
try {
  task = await taskSpace(replay.space);
  page = (await task.pages())[0] ?? await task.newPage();
  await page.cdp('Page.bringToFront');
  await page.cdp('Page.enable');
  await page.cdp('Emulation.setDeviceMetricsOverride', { ...replay.viewport, mobile: false, deviceScaleFactor: 1 });
  popupGuard = await page.cdp('Page.addScriptToEvaluateOnNewDocument', { source: `
    (() => {
      const originalOpen = window.open;
      const abort = new AbortController();
      window[Symbol.for('testpilot.replay.restore')] = () => { window.open = originalOpen; abort.abort(); };
      window.open = () => null;
      const outside = (address) => {
        if (new URL(address, location.href).origin === ${JSON.stringify(origin)}) return false;
        window[Symbol.for('testpilot.replay.blocked')] = true;
        return true;
      };
      document.addEventListener('click', event => {
        const target = event.target.closest?.('a[href]');
        if (target && (outside(target.href) || (target.target && target.target.toLowerCase() !== '_self'))) event.preventDefault();
      }, { capture: true, signal: abort.signal });
      document.addEventListener('submit', event => {
        const form = event.target;
        if (outside(event.submitter?.getAttribute('formaction') || form.action) ||
          (form.target && form.target.toLowerCase() !== '_self')) event.preventDefault();
      }, { capture: true, signal: abort.signal });
    })();
  ` });
  ready = true;
  for (const [index, step] of replay.steps.entries()) {
    if (Date.now() >= deadline) break;
    const start = Date.now();
    let result;
    try {
      if (index || !['goto', 'reload'].includes(step.action)) await checkEnvironment();
      result = await runStep(step);
      await checkEnvironment();
    } catch {
      const assertion = step.action.startsWith('expect_') && !blocked;
      result = { status: assertion ? 'failed' : 'error', failure_kind: assertion ? 'assertion' : 'engine',
        message: blocked ? '检测到授权环境之外的导航，已停止回放。' : assertion ? 'ego lite 页面断言未通过。' : 'ego lite 步骤执行失败，请检查窗口、定位或页面状态。' };
    }
    emit('step', { index, result: { ...result, elapsed_ms: Date.now() - start } });
    finished++;
    if (result.status !== 'passed') { failed = true; break; }
  }
  if (!blocked && (failed || finished === replay.steps.length)) {
    try {
      await page.evaluate(() => {
        const nodes = [...document.querySelectorAll('input[type=password], [data-testpilot-private]')];
        const previous = nodes.map(node => [node, node.style.getPropertyValue('visibility'), node.style.getPropertyPriority('visibility')]);
        window[Symbol.for('testpilot.report.restoreMask')] = () => {
          previous.forEach(([node, value, priority]) => node.style.setProperty('visibility', value, priority));
          delete window[Symbol.for('testpilot.report.restoreMask')];
        };
        nodes.forEach(node => node.style.setProperty('visibility', 'hidden', 'important'));
      });
      await page.screenshot({ path: failed ? replay.failureImage : replay.completedImage });
    } catch { /* 报告保留原步骤结果。 */ }
    finally {
      try { await page.evaluate(() => window[Symbol.for('testpilot.report.restoreMask')]?.()); } catch { /* 页面可能已经关闭。 */ }
    }
  }
} catch {
  emit('error', {});
} finally {
  if (page) {
    try { await page.cdp('Page.stopLoading'); } catch { /* 页面可能已经关闭。 */ }
    if (replay.keep && ready && !blocked) {
      try {
        if (popupGuard?.identifier) await page.cdp('Page.removeScriptToEvaluateOnNewDocument', { identifier: popupGuard.identifier });
        await page.evaluate(() => window[Symbol.for('testpilot.replay.restore')]?.());
      } catch { /* 即使页面卸载，仍可保留结果检查。 */ }
    }
  }
  if (task) {
    try { await task.finish({ keep: replay.keep && ready && !blocked ? [page.label] : [] }); } catch { /* 用户可能已接管窗口。 */ }
  }
}
