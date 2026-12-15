from __future__ import annotations

from pathlib import Path
from hashlib import sha256
import re
from tempfile import NamedTemporaryFile

BROWSERS = ("chromium", "firefox", "webkit", "ego lite")
DEFAULT_TARGET = {"browser": "chromium", "width": 1280, "height": 720}
VISUAL_KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")
_DOWNLOAD = re.compile(r"(?:case-[1-9][0-9]?-)?(?:target-(?:[1-9][0-9]?|1[0-9]{2}|2[0-3][0-9]|240)-)?"
                       r"(trace\.zip|completed\.png|failure\.(?:png|webm)|visual-[1-9][0-9]?-(?:baseline|current|diff)\.png)")
WCAG_PROFILES = {"wcag21aa": ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
                 "wcag22aa": ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]}


def wcag_check(page, limit: int, profile: str) -> dict:
    from urllib.parse import urlsplit

    module = Path(__file__).resolve()
    bundled = module.parent.parent / "resources" / "axe.min.js"
    development = module.parents[3] / "client" / "node_modules" / "axe-core" / "axe.min.js"
    engine = bundled if bundled.is_file() else development
    if not engine.is_file():
        return {"status": "error", "message": "缺少 axe-core 扫描引擎。"}
    page.evaluate(engine.read_text(encoding="utf-8"))
    results = page.evaluate("""async (tags) => {
      const { violations, incomplete, passes } = await axe.run(document, {runOnly: {type: 'tag', values: tags}});
      const issues = [];
      let total = 0, manual = 0;
      for (const [group, review] of [[violations, false], [incomplete, true]]) {
        for (const rule of group) {
          if (review) manual += rule.nodes.length;
          else total += rule.nodes.length;
          for (const node of rule.nodes) {
            if (issues.length >= 200) break;
            const locator = JSON.stringify(node.target).slice(0, 800);
            issues.push({rule: rule.id, element: locator, locator, impact: node.impact,
                         help: rule.help, manual: review});
          }
        }
      }
      return {issues, total, manual, checked: violations.length + incomplete.length + passes.length};
    }""", WCAG_PROFILES[profile])
    return {"status": "failed" if results["total"] > limit else "passed",
            "issues": results["issues"], "issues_truncated": results["total"] + results["manual"] > len(results["issues"]),
            "issue_count": results["total"], "manual_count": results["manual"], "checked_rules": results["checked"],
            "axe_profile": profile, "page_path": urlsplit(page.url).path or "/"}


def browser_targets(value) -> list[dict]:
    if value is None:
        return [DEFAULT_TARGET.copy()]
    if not isinstance(value, list) or not 1 <= len(value) <= 16:
        raise ValueError("浏览器矩阵须包含 1–16 个组合。")
    targets = []
    for target in value:
        if not isinstance(target, dict) or target.get("browser") not in BROWSERS:
            raise ValueError("浏览器须为 Chromium、Firefox、WebKit 或 ego lite。")
        width, height = target.get("width"), target.get("height")
        if type(width) is not int or type(height) is not int or not 240 <= width <= 2560 or not 240 <= height <= 1800:
            raise ValueError("视口宽度须为 240–2560，高度须为 240–1800。")
        normalized = {"browser": target["browser"], "width": width, "height": height}
        if normalized in targets:
            raise ValueError("浏览器矩阵存在重复组合。")
        targets.append(normalized)
    return targets


def artifact_type(name: str) -> str | None:
    if not _DOWNLOAD.fullmatch(name):
        return None
    return {".zip": "application/zip", ".png": "image/png", ".webm": "video/webm"}[Path(name).suffix]


def atomic_image(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_baseline(path: Path, content: bytes) -> None:
    if path.is_file():
        previous = path.read_bytes()
        if previous != content:
            archived = path.parent / "history" / path.stem / (sha256(previous).hexdigest() + ".png")
            atomic_image(archived, previous)
    atomic_image(path, content)


def visual_check(page, step, index: int, directory: Path, baselines: Path, capture: bool, timeout: float) -> dict:
    from PIL import Image, ImageChops

    directory.mkdir(parents=True, exist_ok=True)
    current = directory / f"visual-{index}-current.png"
    masks = [page.locator(selector) for selector in step.get("mask", [])]
    target = page.locator(step["selector"]) if step.get("selector") else page
    target.screenshot(path=current, timeout=timeout, animations="disabled", caret="hide", scale="css", mask=masks)
    artifacts = [current.name]
    baseline = baselines / f"{step['key']}.png"
    previous = baseline.read_bytes() if baseline.is_file() else None
    evidence = {"visual_key": step["key"], "baseline_digest": sha256(previous).hexdigest() if previous else None}
    if capture:
        write_baseline(baseline, current.read_bytes())
        return {**evidence, "status": "passed", "baseline_recorded": True, "artifacts": artifacts}
    if previous is None:
        return {**evidence, "status": "error", "failure_kind": "baseline_missing", "message": "请先采集该视口的视觉基线。", "artifacts": artifacts}
    comparison = directory / f"visual-{index}-baseline.png"
    atomic_image(comparison, previous)
    artifacts.append(comparison.name)
    with Image.open(current) as actual, Image.open(comparison) as expected:
        if actual.size != expected.size:
            return {**evidence, "status": "failed", "message": "截图尺寸与基线不同。", "artifacts": artifacts}
        difference = ImageChops.difference(actual.convert("RGB"), expected.convert("RGB"))
        red, green, blue = difference.split()
        pixels = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        ratio = 1 - pixels.histogram()[0] / (actual.width * actual.height)
        if ratio:
            diff = directory / f"visual-{index}-diff.png"
            difference.save(diff)
            artifacts.append(diff.name)
    threshold = step.get("max_changed_ratio", 0)
    return {**evidence, "status": "passed" if ratio <= threshold else "failed", "actual": ratio,
            "expected": threshold, "artifacts": artifacts}


def accessibility_check(page, limit: int) -> dict:
    issues = page.evaluate(r"""() => {
      const issues = [];
      const add = (rule, element) => {
        if (issues.length >= 200) return;
        const tag = element.tagName.toLowerCase();
        const position = element.parentElement ? Array.from(element.parentElement.children).indexOf(element) + 1 : 1;
        const locator = element.id ? '#' + CSS.escape(element.id) : element.parentElement
          ? element.parentElement.tagName.toLowerCase() + ' > ' + tag + ':nth-child(' + position + ')'
          : tag;
        issues.push({rule, element: tag, locator});
      };
      if (!document.documentElement.lang.trim()) add('document-language', document.documentElement);
      if (!document.title.trim()) add('document-title', document.documentElement);
      for (const image of document.querySelectorAll('img:not([alt])')) add('image-alt', image);
      const ids = new Set();
      for (const element of document.querySelectorAll('[id]')) {
        if (element.id && ids.has(element.id)) add('duplicate-id', element);
        ids.add(element.id);
      }
      for (const control of document.querySelectorAll('input:not([type=hidden]), select, textarea')) {
        if (!control.getClientRects().length) continue;
        const label = control.getAttribute('aria-labelledby')?.trim().split(/\s+/)
          .some(id => document.getElementById(id)?.textContent.trim());
        if (!label && !control.getAttribute('aria-label')?.trim() && !control.title.trim() &&
            !Array.from(control.labels ?? []).some(item => item.textContent.trim()) &&
            !['submit', 'reset', 'button', 'image'].includes(control.type)) add('control-label', control);
      }
      return issues;
    }""")
    failed = len(issues) > limit or len(issues) == 200
    return {"status": "failed" if failed else "passed", "issues": issues, "checked_rules": 5,
            "issues_truncated": len(issues) == 200, "allowed_issues": limit}
