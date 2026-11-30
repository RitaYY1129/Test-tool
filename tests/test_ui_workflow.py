from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


def test_point_import_record_and_execute_with_automatic_preparation(tmp_path):
    pytest.importorskip('PySide6')
    if sys.platform != 'win32':
        pytest.skip('需要 Windows 原生 WebEngine 工作台')
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, 'QT_QPA_PLATFORM': 'windows', 'PYTHONIOENCODING': 'utf-8',
           'PYTHONPATH': str(root / 'src')}
    with TemporaryDirectory(prefix='ui-flow-') as directory:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), directory, str(tmp_path)],
                                cwd=root, env=env, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise_workflow(directory: Path, screenshots: Path):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from time import monotonic

    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from testpilot.storage.database import Database
    from testpilot.storage.ui_automation import EMPTY_WORKSPACE, UIAutomationStore
    from testpilot.ui.ui_automation_workspace import UIAutomationWorkspace

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = ('<meta charset="utf-8"><label>关键词<input id="q"></label>'
                    '<button onclick="document.querySelector(\'[data-testid=result]\').textContent='
                    'document.querySelector(\'#q\').value">搜索</button>'
                    '<div data-testid="result"></div>').encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    app = QApplication([])
    database = Database(directory / 'testpilot.db')
    UIAutomationStore(database).save(EMPTY_WORKSPACE)
    assets = directory / 'assets'
    assets.mkdir()
    workspace = UIAutomationWorkspace(database)
    workspace.resize(1280, 850)
    workspace.show()

    def js(source):
        replies = []
        workspace.page().runJavaScript(source, replies.append)
        deadline = monotonic() + 5
        while not replies and monotonic() < deadline:
            QTest.qWait(10)
        assert replies, source
        return replies[0]

    def wait_for(source, timeout=15):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if js(source):
                return
            QTest.qWait(30)
        raise AssertionError(f'{source}\n{js("document.body.innerText")}')

    def fill(selector, value):
        js(f"document.querySelector({json.dumps(selector)}).value={json.dumps(value)}")

    def click(selector):
        assert js(f"!!document.querySelector({json.dumps(selector)})"), selector
        js(f"document.querySelector({json.dumps(selector)}).click()")

    try:
        wait_for('window.testpilotWorkspaceReady && !!window.testpilotBridge')
        click('[data-ui="new-project"]')
        for field, value in {'entity-name': '完整流程验证', 'entity-id': 'workflow',
                             'entity-repo': str(assets), 'entity-env': '本机',
                             'entity-base-url': f'http://127.0.0.1:{server.server_port}'}.items():
            fill('#' + field, value)
        click('#dialog-save')
        assert js("projects.length===1 && projects[0].status==='active'"), js("JSON.stringify({projects,body:document.body.innerText,invalid:[...document.querySelectorAll(':invalid')].map(n=>n.id)})")
        js("navigate('modules')")
        click('[data-ui="new-module"]')
        for field, value in {'entity-name': '搜索', 'entity-id': 'search', 'entity-owner': '测试'}.items():
            fill('#' + field, value)
        click('#dialog-save')
        click('[data-ui="combined-new"]')
        fill('#combine-name', '查询')
        fill('[data-point-field="name"]', '关键词搜索')
        fill('[data-point-field="expected"]', '结果与关键词一致')
        click('#dialog-save')
        assert js('points.length===1 && modules.length===1 && features.length===1')
        click('[data-ui="point-import"]')
        fill('#import-input-mode', 'text')
        js("document.querySelector('#import-input-mode').dispatchEvent(new Event('change',{bubbles:true}))")
        fill('#import-text-format', 'JSON')
        fill('#import-case-text', json.dumps([{
            'id': 'UI-FLOW-001', 'name': '关键词搜索', 'steps': ['输入关键词', '点击搜索', '检查结果'],
            'expected': '结果与关键词一致', 'module': '搜索', 'feature': '查询', 'path': '/',
            'data': [{'data_id': 'A', 'keyword': '钢材', 'expected': '钢材'},
                     {'data_id': 'B', 'keyword': '板材', 'expected': '板材'}],
        }], ensure_ascii=False))
        click('[data-ui="preview-import-text"]')
        click('#dialog-save')
        assert js("cases.length===1 && caseNextStep(cases[0]).kind==='complete'")
        assert js('cases[0].pointId===points[0].id && pointFilter===points[0].id && modules.length===1 && features.length===1 && points.length===1')
        click('.case-workflow [data-ui="workflow-record"]')
        assert js("view==='execution' && selectedExecution()[0].id==='UI-FLOW-001'")
        fill('#record-script', '''from playwright.sync_api import expect
def test_search(page):
    page.get_by_label("关键词").fill("钢材")
    page.get_by_role("button", name="搜索").click()
    expect(page.get_by_test_id("result")).to_have_text("钢材")
''')
        click('#record-reviewed')
        click('#dialog-save')
        wait_for("!document.querySelector('#dialog').open && JSON.parse(cases[0].stepsJson).length===3")
        js("caseDialog('UI-FLOW-001')")
        fill('#case-steps-json', json.dumps([
            {'action': 'fill', 'by': 'label', 'value': '关键词', 'data_key': 'keyword'},
            {'action': 'click', 'by': 'role', 'role': 'button', 'name': '搜索'},
            {'action': 'expect_text', 'by': 'testid', 'value': 'result', 'data_key': 'expected'},
        ], ensure_ascii=False))
        click('#dialog-save')
        js("features.push({id:'other',project:projectId,module:moduleId,name:'暂不执行的功能'});render()")
        assert js("view==='execution' && execStep===2 && taskConfig().testType==='selected' && validateConfig(true)===null")
        workspace.grab().save(str(screenshots / 'workflow-execution.png'))
        click('#start-task')
        wait_for("document.querySelector('#dialog').open && document.querySelector('#dialog-title').textContent==='确认本次任务'", 40)
        assert js("cases[0].status==='ready' && !!cases[0].assetPath && tasks.length===0")
        click('#dialog-save')
        wait_for("tasks.length===1 && ['passed','failed','error'].includes(tasks[0].status)", 40)
        task = json.loads(js('JSON.stringify(tasks[0])'))
        assert task['status'] == 'passed', task
        assert [r['data_id'] for r in task['snapshots'][0]['dataResults']] == ['A', 'B']
        assert all(r['status'] == 'passed' for r in task['snapshots'][0]['dataResults'])
        stored = database.get_runner_run(task['platform_id'])
        assert stored['result']['summary']['total'] == 2
        assert stored['manifest']['metadata']['test_type'] == 'selected'
        click('[data-ui="open-report"]')
        assert js("view==='reports' && document.body.innerText.includes('真实 Runner')")
        click('[data-ui="report-tab"][data-value="cases"]')
        assert '数据行执行结果' in js('document.body.innerText')
        QTest.qWait(100)
        workspace.grab().save(str(screenshots / 'workflow-report.png'))
        print('PASS: import -> recorded steps -> real publication -> selected execution -> two data rows -> report')
    finally:
        workspace.bridge._schedule_timer.stop()
        workspace.close()
        app.processEvents()
        server.shutdown()
        thread.join(timeout=5)


if __name__ == '__main__':
    _exercise_workflow(Path(sys.argv[1]), Path(sys.argv[2]))
