from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import urlsplit


_RECORD_EVENTS = r"""(() => {
  if (window.top !== window) return;
  const retainInputs = false;
  function labelFor(node) {
    const accessibleLabel = node.getAttribute('aria-label');
    const associatedLabels = Array.from(node.labels || [], label => label.textContent).join(' ');
    return (accessibleLabel || associatedLabels).trim().replace(/\s+/g, ' ');
  }
  function locate(node) {
    const id = node.getAttribute('data-testid');
    if (id && document.querySelectorAll('[data-testid="' + CSS.escape(id) + '"]').length === 1)
      return { by: 'testid', value: id };
    if (node.matches('input, textarea, select')) {
      const label = labelFor(node);
      if (label && [...document.querySelectorAll('input, textarea, select')].filter(item => labelFor(item) === label).length === 1)
        return { by: 'label', value: label };
      for (const attribute of ['name', 'placeholder']) {
        const value = node.getAttribute(attribute);
        if (!value) continue;
        const selector = node.localName + '[' + attribute + '="' + CSS.escape(value) + '"]';
        if (document.querySelectorAll(selector).length === 1) return { by: 'css', value: selector };
      }
    }
    if (node.id && !/^(?:el-id-|radix-|headlessui-|mat-input-|:r\w+:)/i.test(node.id) &&
        document.querySelectorAll('#' + CSS.escape(node.id)).length === 1)
      return { by: 'css', value: '#' + CSS.escape(node.id) };
    const path = [];
    while (node && node.nodeType === 1) {
      const tag = node.tagName.toLowerCase();
      const pos = node.parentElement ? [...node.parentElement.children].indexOf(node) + 1 : 1;
      path.unshift(tag + ':nth-child(' + pos + ')');
      node = node.parentElement;
    }
    return {by: 'css', value: path.join(' > ')};
  }
  function capture(action, node) {
    if (!node || !node.isConnected) return;
    const locator = locate(node);
    if (locator.value.length > 300) return;
    const field = [node.id, node.name, node.autocomplete, node.placeholder, node.getAttribute('aria-label'),
      ...Array.from(node.labels || [], label => label.textContent)].filter(Boolean).join(' ');
    let value;
    let inputType;
    if (action === 'fill' || action === 'select') {
      inputType = node.type;
      if (!retainInputs) value = '';
      else if (node.type === 'password' || /(?:password|passwd|密码|口令)/i.test(field)) value = '${TEST_PASSWORD}';
      else if (/(?:user.?name|login.?name|用户名|登录账号)/i.test(field) ||
        (node.form?.querySelector('input[type=password]') && /(?:account|账号|帐号|邮箱)/i.test(field))) value = '${TEST_USERNAME}';
      else if (/(?:token|secret|otp|one-time-code|verification.?code|credit.?card|cc-|verification|验证码|令牌|密钥|证件|银行卡)/i.test(field)) value = '';
      else value = node.value;
    }
    void window.testpilotCapture(action, locator, value ?? '', inputType ?? '').catch(() => {});
  }
  const fields = 'textarea, input:not([type]), input:is([type=text],[type=email],[type=search],[type=tel],[type=url],[type=password],[type=number],[type=date])';
  document.addEventListener('DOMContentLoaded', () => {
    if (performance.getEntriesByType('navigation')[0]?.type === 'reload')
      void window.testpilotCapture('reload', null, '', '').catch(() => {});
  }, {once: true});
  document.addEventListener('click', event => {
    if (event.isTrusted && event.target instanceof Element)
      capture('click', event.target.closest('a, button, [role=button], [role=menuitem], [role=tab], [role=option], input[type=submit], input[type=checkbox], input[type=radio]'));
  }, true);
  document.addEventListener('input', event => {
    if (event.isTrusted && !event.isComposing && event.target instanceof Element && event.target.matches(fields))
      capture('fill', event.target);
  }, true);
  document.addEventListener('change', event => {
    if (!event.isTrusted || !(event.target instanceof Element)) return;
    if (event.target.matches('select:not([multiple])')) capture('select', event.target);
    if (event.target.matches(fields)) capture('fill', event.target);
  }, true);
  document.addEventListener('keydown', event => {
    if (event.isTrusted && event.key === 'Enter' && !event.repeat && !event.isComposing && event.target instanceof Element &&
        event.target.matches('input:not([type]), input:is([type=text],[type=email],[type=search],[type=tel],[type=url],[type=password],[type=number])')) {
      capture('press_enter', event.target);
    }
  }, true);
})()"""


class Recorder:
    def __init__(self, project_id, url, path, validate_locator, *, retain_inputs=False):
        self.project_id = project_id
        self.url = url
        self._origin = self._get_origin(url)
        self._validate_locator = validate_locator
        self._retain_inputs = retain_inputs
        self._stop = Event()
        self._lock = Lock()
        self._state = "starting"
        self._deadline = monotonic() + 600
        self._steps = [{"kind": "ui", "name": "打开起始页面", "action": "goto", "path": path}]
        self.thread = Thread(target=self._record, daemon=True)

    def snapshot(self):
        with self._lock:
            return {"state": self._state, "steps": list(self._steps)}

    @property
    def init_script(self):
        return (_RECORD_EVENTS.replace("const retainInputs = false;", "const retainInputs = true;")
                if self._retain_inputs else _RECORD_EVENTS)

    def stop(self):
        with self._lock:
            self._stop.set()
            if self._state in ("starting", "recording"):
                self._state = "finished"

    @staticmethod
    def _get_origin(url):
        parsed = urlsplit(url)
        return parsed.scheme, parsed.hostname, parsed.port or {"http": 80, "https": 443}.get(parsed.scheme)

    def _capture(self, source, action, locator, value="", input_type=""):
        frame = source["frame"]
        labels = {"click": "点击元素", "fill": "填写输入", "select": "选择下拉选项",
                  "press_enter": "按 Enter", "reload": "刷新页面"}
        if frame.parent_frame or self._get_origin(frame.url) != self._origin or not isinstance(action, str) or action not in labels:
            return
        step = {"kind": "ui", "name": labels[action], "action": action}
        if action != "reload":
            try:
                step["locator"] = self._validate_locator(locator)
            except ValueError:
                return
        if action in ("fill", "select"):
            allowed = isinstance(value, str) and len(value) <= 2000 and (
                value in ("${TEST_USERNAME}", "${TEST_PASSWORD}") or (self._retain_inputs and input_type != "password"))
            step["value"] = value if allowed else ""
            if action == "fill" and input_type in ("number", "date", "email", "tel", "url"):
                step["input_type"] = input_type
        with self._lock:
            if self._stop.is_set():
                return
            previous = self._steps[-1]
            if action in ("fill", "select") and previous["action"] == action and previous["locator"] == step["locator"]:
                self._steps[-1] = step
            elif len(self._steps) < 50:
                self._steps.append(step)

    def _record(self):
        try:
            from playwright.sync_api import Error, sync_playwright

            with sync_playwright() as playwright, playwright.chromium.launch(headless=False, timeout=15000) as browser:
                context = browser.new_context(service_workers="block")
                context.expose_binding("testpilotCapture", self._capture)
                context.add_init_script(self.init_script)
                context.route("**/*", lambda route: route.abort() if route.request.is_navigation_request()
                              and self._get_origin(route.request.url) != self._origin else route.continue_())
                page = context.new_page()
                page.goto(self.url, wait_until="domcontentloaded", timeout=15000)
                with self._lock:
                    if not self._stop.is_set():
                        self._state = "recording"
                while not self._stop.is_set() and not page.is_closed() and monotonic() < self._deadline:
                    try:
                        page.wait_for_timeout(150)
                    except Error:
                        if page.is_closed():
                            break
                        raise
            with self._lock:
                self._state = "finished"
        except Exception:
            with self._lock:
                if not self._stop.is_set():
                    self._state = "error"
