from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from tempfile import TemporaryDirectory

from testpilot.engines.ui_case_assets import publish_case_assets
from testpilot.engines.ui_runner import run_ui_manifest
from testpilot.storage.database import Database
from testpilot.storage.ui_automation import EMPTY_WORKSPACE, UIAutomationStore


def _case():
    return {'id': 'UI-DATA-001', 'project': 'sample', 'path': '/', 'status': 'draft',
            'dataFormat': 'CSV', 'dataText': 'data_id,keyword,expected\nGOOD,钢材,钢材\nBAD,其他,错误预期\n',
            'stepsJson': json.dumps([
                {'action': 'fill', 'by': 'label', 'value': '关键词', 'data_key': 'keyword'},
                {'action': 'click', 'by': 'role', 'role': 'button', 'name': '搜索'},
                {'action': 'expect_text', 'by': 'testid', 'value': 'result', 'data_key': 'expected'},
            ])}


def test_real_browser_executes_each_data_row_and_reports_failed_row(tmp_path):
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
    artifacts = TemporaryDirectory(prefix='ui-row-')
    try:
        assets = tmp_path / 'assets'
        assets.mkdir()
        selected = publish_case_assets(assets, _case())
        manifest = {'schema_version': '1.0', 'run_id': 'ui_data_rows', 'project_id': 'sample',
                    'runner': {'name': 'ui-runner', 'version': '0.1.0'}, 'environment_id': 'local',
                    'selection': {'paths': [selected]},
                    'policy': {'allow_mutation': False, 'timeout_seconds': 90},
                    'artifacts_dir': artifacts.name,
                    'metadata': {'kind': 'ui', 'base_url': f'http://127.0.0.1:{server.server_port}',
                                 'case_ids': ['UI-DATA-001'], 'case_data_counts': {'UI-DATA-001': 2},
                                 'case_data_ids': {'UI-DATA-001': ['GOOD', 'BAD']}, 'browsers': ['chromium']}}
        result = run_ui_manifest(manifest, assets)
        assert result['summary']['total'] == 2, result.get('error') or result
        assert result['summary']['passed'] == 1, result
        assert result['summary']['failed'] == 1, result
        assert result['status'] == 'failed'
        assert [(c['data_id'], c['status']) for c in result['cases']] == [('GOOD', 'passed'), ('BAD', 'failed')]
    finally:
        server.shutdown()
        thread.join(timeout=5)
        artifacts.cleanup()


_APP = None


def test_batch_publication_preserves_changes_made_during_collection(tmp_path, monkeypatch):
    import pytest
    pytest.importorskip('PySide6')
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from testpilot.ui import ui_automation_workspace as workspace

    global _APP
    _APP = QApplication.instance() or QApplication([])
    assets = tmp_path / 'assets'
    assets.mkdir()
    database = Database(tmp_path / 'platform.db')
    store = UIAutomationStore(database)
    store.save({**EMPTY_WORKSPACE, 'projects': [{'id': 'sample', 'name': '样例', 'repo': str(assets)}],
                'cases': [_case()]})
    bridge = workspace.UIAutomationBridge(database)
    original_run = workspace.subprocess.run

    def collect_and_save_task(*args, **kwargs):
        result = original_run(*args, **kwargs)
        latest = store.load()
        latest['tasks'].append({'id': 'during_collection', 'project': 'sample'})
        store.save(latest)
        return result

    monkeypatch.setattr(workspace.subprocess, 'run', collect_and_save_task)
    try:
        reply = json.loads(bridge._publish_cases(json.dumps({'project': 'sample', 'cases': ['UI-DATA-001']})))
        assert len(reply['published']) == 1, reply
        assert not reply['errors']
        latest = store.load()
        assert latest['tasks'][0]['id'] == 'during_collection'
        assert latest['cases'][0]['status'] == 'ready'
        assert (assets / latest['cases'][0]['assetPath']).is_file()
    finally:
        bridge._schedule_timer.stop()


def test_ai_generation_returns_async_preview_without_saving_fake_cases(tmp_path, monkeypatch):
    import pytest
    pytest.importorskip('PySide6')
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from testpilot.ui.ui_automation_workspace import UIAutomationBridge

    global _APP
    _APP = QApplication.instance() or QApplication([])
    bridge = UIAutomationBridge(Database(tmp_path / 'ai.db'))
    response = {'cases': [{'pointId': 'p1', 'scenario': 'normal', 'name': '关键词搜索',
                          'precondition': '', 'steps': ['填写关键词', '点击搜索', '检查结果'],
                          'expected': '显示匹配结果', 'path': '/', 'stepsJson': '[]',
                          'dataText': '{"data_id":"ROW-1","keyword":"钢材"}',
                          'missing': ['需提供结果区域定位']} ]}
    class Provider:
        def generate_structured(self, *_):
            return response

    monkeypatch.setattr(bridge, '_generation_provider', lambda: Provider())
    received = []
    bridge.generation_finished.connect(lambda raw: received.append(json.loads(raw)))
    request = json.dumps({'request_id': 'async_preview', 'points': [{'id': 'p1'}], 'modes': ['normal']})
    before = bridge.store.load()
    try:
        assert bridge.generate_cases(request) == ''
        assert '等待' in bridge.generate_cases(request)
        for _ in range(200):
            if received:
                break
            QTest.qWait(25)
        assert received and received[0]['request_id'] == 'async_preview'
        assert received[0]['cases'][0]['missing']
        assert bridge.store.load() == before
    finally:
        bridge._schedule_timer.stop()
