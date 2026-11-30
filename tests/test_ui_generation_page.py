from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def workbench(monkeypatch):
    from playwright.sync_api import sync_playwright
    path = Path(__file__).resolve().parents[1] / 'docs' / 'UI自动化工作台原型.html'
    browsers = path.parent.parent / '.playwright-browsers'
    if browsers.is_dir():
        monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', str(browsers))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={'width': 1280, 'height': 800})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(path.as_uri()+'?embedded=1')
        page.evaluate("""() => {
            projects.splice(0,projects.length,{id:'page_test',name:'测试项目',repo:'',runner:'ui-runner',env:'本机'});
            modules.splice(0,modules.length,{id:'search',project:'page_test',name:'搜索'});
            cases.splice(0,cases.length);features=[{id:'f1',project:'page_test',module:'search',name:'关键词'}];
            points=[{id:'p1',project:'page_test',module:'search',featureId:'f1',name:'关键词搜索',expected:'显示搜索结果',risk:'readonly',priority:'P1'}];
            projectId='page_test';moduleId='search';featureId=null;view='modules';assetTab='points';render();
        }""")
        try:
            yield page
            assert not errors, errors
        finally:
            browser.close()


def test_generate_from_real_steps_and_csv_then_import_case_data_file(workbench, tmp_path):
    page = workbench
    page.locator('[data-ui="point-generate"][data-id="p1"]').click()
    page.locator('#g7-executable').fill(json.dumps([
        {'action': 'fill', 'by': 'label', 'value': '关键词', 'data_key': 'keyword'},
        {'action': 'expect_text', 'by': 'testid', 'value': 'result', 'data_key': 'expected'},
    ]))
    page.locator('#g7-data-format').select_option('CSV')
    page.locator('#g7-data-text').fill('data_id,keyword,expected\nONE,钢材,钢材\nTWO," 边界 "," 边界 "\n')
    page.locator('#dialog-save').click()
    assert page.locator('[data-g7-draft]').count() == 2
    page.locator('#dialog-save').click()
    assert page.evaluate('cases.length') == 2
    assert page.evaluate('JSON.parse(cases[1].dataText).keyword') == ' 边界 '
    page.locator('[data-ui="case-detail"]').first.click()
    file = tmp_path / 'rows.csv'
    file.write_text('data_id,keyword,expectedText\nA,"quoted, value",value\nB,,empty\n', encoding='utf-8')
    page.locator('#case-data-file').set_input_files(file)
    page.wait_for_function("document.querySelector('#case-data-preview').textContent.includes('2 行数据')")
    assert page.locator('#case-data-format').input_value() == 'CSV'
    page.locator('[data-data-sample="case-data"][data-format="JSON"]').click()
    assert page.locator('#case-data-format').input_value() == 'JSON'
    page.locator('#case-data-text').fill('[{"data_id":"duplicate"},{"data_id":"duplicate"}]')
    page.locator('[data-data-preview="case-data"]').click()
    assert '重复' in page.locator('#dialog-error').inner_text()


def test_handwritten_case_import_preview_is_invalidated_on_edit(workbench):
    page = workbench
    page.locator('[data-ui="point-import"][data-id="p1"]').click()
    page.locator('#import-input-mode').select_option('text')
    page.locator('#import-case-text').fill('用例编号,用例名称,操作步骤,预期结果\nUI-IMPORT-001,关键词查询,输入关键词|查询,显示结果\n')
    page.locator('[data-ui="preview-import-text"]').click()
    assert page.locator('#dialog-save').is_enabled()
    page.locator('#import-case-text').fill('bad')
    assert page.locator('#dialog-save').is_disabled()
    page.locator('#import-text-format').select_option('JSON')
    page.locator('#import-case-text').fill(json.dumps([{'id': 'UI-IMPORT-002', 'name': '关键词查询',
                                                    'steps': ['输入关键词', '查询'], 'expected': '显示结果'}]))
    page.locator('[data-ui="preview-import-text"]').click()
    page.locator('#dialog-save').click()
    assert page.evaluate("cases[0].id") == 'UI-IMPORT-002'
    assert page.evaluate("cases[0].status") == 'draft'
    assert page.evaluate("[cases[0].module,cases[0].featureId,cases[0].pointId,pointFilter]") == ['search', 'f1', 'p1', 'p1']
    assert page.evaluate('[modules.length,features.length,points.length]') == [1, 1, 1]


def test_ai_method_waits_for_response_and_shows_missing_context(workbench):
    page = workbench
    page.evaluate("""() => {window.testpilotBridge={
        generate_cases:(raw,callback)=>{const r=JSON.parse(raw);callback('');setTimeout(()=>receiveGeneratedCases(JSON.stringify({request_id:r.request_id,cases:[{pointId:'p1',scenario:'negative',name:'空关键词校验',precondition:'',steps:['清空关键词','点击查询'],expected:'显示必填提示',path:'/',stepsJson:'[]',dataText:'{\"data_id\":\"EMPTY\",\"keyword\":\"\"}',missing:['请提供提示区域定位']}]})),20);},save_state:(_raw,callback)=>callback('')};}""")
    page.locator('[data-ui="point-generate"][data-id="p1"]').click()
    page.locator('#g7-method').select_option('ai')
    page.locator('[data-g7-mode="normal"]').uncheck()
    page.locator('[data-g7-mode="negative"]').check()
    page.locator('#g7-prompt').fill('关键词不能为空，空字符串显示必填提示')
    page.locator('#dialog-save').click()
    page.wait_for_function("document.querySelectorAll('[data-g7-draft]').length===1")
    assert '请提供提示区域定位' in page.locator('#generation-editors').inner_text()
    assert page.locator('#g7-expected-0').input_value() == '显示必填提示'
    page.locator('#g7-name-0').fill('空关键词阻止查询')
    page.locator('#dialog-save').click()
    assert page.evaluate('cases[0].name') == '空关键词阻止查询'
    assert page.evaluate('cases[0].stepsJson') == '[]'


def test_editing_published_data_requires_new_asset_but_name_edit_preserves_it(workbench):
    page = workbench
    page.evaluate("""() => {cases.push({id:'UI-EDIT-001',project:'page_test',module:'search',pointId:'p1',name:'搜索',
        steps:['输入关键词','检查结果'],expected:'显示结果',status:'ready',assetPath:'tests/test_search.py',path:'/',
        stepsJson:JSON.stringify([{action:'fill',by:'label',value:'关键词',data_key:'keyword'},
        {action:'expect_text',by:'testid',value:'result',data_key:'expected'}]),
        dataText:JSON.stringify({data_id:'A',keyword:'钢材',expected:'钢材'})});caseDialog('UI-EDIT-001');}""")
    page.locator('#case-name').fill('修改名称')
    page.locator('#dialog-save').click()
    assert page.evaluate('cases[0].status') == 'ready'
    assert page.evaluate('cases[0].assetPath') == 'tests/test_search.py'
    page.evaluate("caseDialog('UI-EDIT-001')")
    page.locator('#case-data-text').fill('{"data_id":"A","keyword":"其他","expected":"其他"}')
    page.locator('#dialog-save').click()
    assert page.evaluate('cases[0].status') == 'draft'
    assert page.evaluate('cases[0].assetPath') == ''
    assert page.evaluate('cases[0].assetRevision') == 1


def _published_case(page):
    page.evaluate("""() => {
        Object.assign(projects[0],{status:'active',baseUrl:'http://127.0.0.1:5010'});
        features.push({id:'uncovered',project:'page_test',module:'search',name:'其他功能'});
        cases.push({id:'UI-FLOW-001',project:'page_test',module:'search',featureId:'f1',pointId:'p1',
            name:'关键词查询',risk:'readonly',priority:'P1',status:'ready',path:'/',operation:'read',
            assetPath:'tests/test_search.py',steps:['输入关键词','检查结果'],expected:'显示结果'});
        caseSelection=new Set(['UI-FLOW-001']);assetTab='cases';render();
    }""")


def test_selected_case_execution_does_not_require_unrelated_features_or_crud(workbench):
    page = workbench
    _published_case(page)
    page.locator('.selection-actions [data-ui="queue-cases"]').click()
    assert page.evaluate('taskConfig().testType') == 'selected'
    assert page.evaluate('validateConfig()') is None
    assert page.evaluate('selectedExecution().map(c=>c.id)') == ['UI-FLOW-001']
    assert page.evaluate('execStep') == 2
    page.locator('[data-ui="exec-prev"]').click()
    page.locator('[data-v6="task-mode"][data-value="smoke"]').click()
    assert '其他功能' in page.evaluate('validateConfig()')
    page.locator('[data-v6="task-mode"][data-value="crud"]').click()
    assert '新增' in page.evaluate('validateConfig()')


def test_execution_prepares_script_automatically_then_requires_run_confirmation(workbench):
    page = workbench
    _published_case(page)
    page.evaluate("""() => {
        cases[0].assetPath='';cases[0].status='draft';
        cases[0].stepsJson=JSON.stringify([{action:'expect_visible',by:'testid',value:'result'}]);
        cases[0].dataText=JSON.stringify({data_id:'A'});
        window.testpilotBridge={save_state:(_raw,callback)=>callback(''),publish_cases:(raw,callback)=>{
            const r=JSON.parse(raw);callback('');setTimeout(()=>receivePublishedCases(JSON.stringify({request_id:r.request_id,
            published:[{id:'UI-FLOW-001',assetPath:'tests/test_search.py'}],errors:[]})),20);
        }};render();
    }""")
    page.locator('.selection-actions [data-ui="queue-cases"]').click()
    assert page.locator('#config-baseUrl').input_value() == 'http://127.0.0.1:5010'
    assert page.evaluate('selectedExecution().map(c=>c.id)') == ['UI-FLOW-001']
    assert page.locator('#start-task').is_enabled()
    page.locator('#start-task').click()
    page.wait_for_function("document.querySelector('#dialog-title').textContent==='确认本次任务'")
    assert page.evaluate('tasks.filter(t=>t.project===projectId).length') == 0
    assert page.evaluate('cases[0].assetPath') == 'tests/test_search.py'
    assert page.locator('#dialog-save').inner_text() == '开始真实执行'


def test_recorded_steps_invalidate_old_asset_and_explain_next_step(workbench):
    page = workbench
    _published_case(page)
    page.evaluate("""() => {
        cases[0].stepsJson='[]';cases[0].dataText=JSON.stringify({data_id:'A'});
        applyRecordedSteps(cases[0],[{action:'fill',by:'label',value:'关键词',text:'钢材'}],true);render();
    }""")
    assert page.evaluate('cases[0].assetPath') == ''
    assert page.evaluate('cases[0].assetRevision') == 1
    assert '业务断言' in page.locator('.case-workflow').inner_text()
    assert page.locator('.case-workflow [data-ui="workflow-edit"]').is_enabled()
    page.locator('.selection-actions [data-ui="queue-cases"]').click()
    assert page.locator('#start-task').is_disabled()


def test_small_window_keeps_execution_next_button_visible(workbench):
    page = workbench
    _published_case(page)
    page.set_viewport_size({'width': 900, 'height': 600})
    page.locator('.selection-actions [data-ui="queue-cases"]').click()
    page.locator('[data-ui="exec-prev"]').click()
    for selected in (False, True):
        if not selected:
            page.locator('[data-ui="exec-clear"]').click()
        else:
            page.locator('[data-exec-check="UI-FLOW-001"]').check()
        bounds = page.locator('[data-ui="exec-next"]').bounding_box()
        assert bounds['y'] >= 0
        assert bounds['y'] + bounds['height'] <= 600
    page.locator('[data-ui="exec-next"]').click()
    bounds = page.locator('#start-task').bounding_box()
    assert bounds['y'] + bounds['height'] <= 600


def test_write_and_import_belong_to_test_point_and_project_has_no_case_entry(workbench, tmp_path):
    page = workbench
    page.evaluate("navigate('projects')")
    assert page.locator('[data-ui="import-cases"], [data-ui="point-import"]').count() == 0
    page.locator('[data-ui="enter-project"]').first.click()
    page.locator('[data-ui="point-write"][data-id="p1"]').click()
    assert page.locator('#case-expected').input_value() == '显示搜索结果'
    assert not page.locator('#case-executable-options').get_attribute('open')
    page.locator('#case-name').fill('手动搜索')
    page.locator('#case-steps').fill('输入关键词\n点击搜索\n检查结果')
    page.locator('#case-data-format').select_option('CSV')
    page.locator('#case-data-text').fill('data_id,keyword\nA,钢材\nB,板材\n')
    page.locator('#dialog-save').click()
    assert page.evaluate('[cases[0].source,cases[0].pointId,cases[0].module,pointFilter]') == ['手动编写', 'p1', 'search', 'p1']
    assert page.evaluate('parseCaseData(cases[0].dataText,cases[0].dataFormat).length') == 2
    assert page.locator('.active-filter').inner_text().startswith('测试点：关键词搜索')
    page.locator('.active-filter [data-ui="point-import"]').click()
    file = tmp_path / 'cases.json'
    file.write_text(json.dumps([{'id': 'UI-FILE-001', 'name': '文件导入搜索', 'steps': ['搜索'],
                                'expected': '显示结果', 'module': '其他模块', 'feature': '其他功能',
                                'point': '其他测试点'}]), encoding='utf-8')
    page.locator('#import-case-file').set_input_files(file)
    page.wait_for_function("document.querySelector('#dialog-save').disabled===false")
    assert '关键词搜索' in page.locator('#import-case-preview').inner_text()
    page.locator('#dialog-save').click()
    assert page.evaluate('[cases[1].pointId,cases[1].module,cases[1].featureId]') == ['p1', 'search', 'f1']
    assert page.evaluate('[modules.length,features.length,points.length]') == [1, 1, 1]


def test_failed_script_preparation_does_not_start_or_drop_selected_cases(workbench):
    page = workbench
    _published_case(page)
    page.evaluate("""() => {
        cases[0].assetPath='';cases[0].status='draft';
        cases[0].stepsJson=JSON.stringify([{action:'expect_visible',by:'testid',value:'result'}]);
        cases[0].dataText=JSON.stringify({data_id:'A'});
        window.testpilotBridge={save_state:(_raw,callback)=>callback(''),publish_cases:(raw,callback)=>{
            const r=JSON.parse(raw);callback('');setTimeout(()=>receivePublishedCases(JSON.stringify({request_id:r.request_id,
                published:[],errors:[{id:'UI-FLOW-001',error:'Runner 收集失败'}]})),20);
        }};render();
    }""")
    page.locator('.selection-actions [data-ui="queue-cases"]').click()
    page.locator('#start-task').click()
    page.wait_for_function("document.querySelector('#dialog-title').textContent==='脚本准备未完成'")
    assert 'Runner 收集失败' in page.locator('#dialog-content').inner_text()
    assert page.evaluate('tasks.filter(t=>t.project===projectId).length') == 0
    assert page.evaluate('selectedExecution().map(c=>c.id)') == ['UI-FLOW-001']


def test_preparation_keeps_ready_cases_and_does_not_confirm_changed_config(workbench):
    page = workbench
    _published_case(page)
    page.evaluate("""() => {
        cases.push({...cases[0],id:'UI-FLOW-002',status:'draft',assetPath:'',
            stepsJson:JSON.stringify([{action:'expect_visible',by:'testid',value:'result'}]),
            dataText:JSON.stringify({data_id:'B'})});caseSelection.add('UI-FLOW-002');
        window.testpilotBridge={save_state:(_raw,callback)=>callback(''),publish_cases:(raw,callback)=>{
            window.pendingPublication=JSON.parse(raw);callback('');
        }};render();
    }""")
    page.locator('.selection-actions [data-ui="queue-cases"]').click()
    page.locator('#start-task').click()
    assert page.evaluate('pendingPublication.cases') == ['UI-FLOW-002']
    assert page.locator('#start-task').is_disabled()
    page.locator('#config-baseUrl').fill('http://127.0.0.1:5020')
    page.evaluate("""receivePublishedCases(JSON.stringify({request_id:pendingPublication.request_id,
        published:[{id:'UI-FLOW-002',assetPath:'tests/test_other.py'}],errors:[]}))""")
    assert not page.locator('#dialog').evaluate('n=>n.open')
    assert page.evaluate('selectedExecution().map(c=>c.id)') == ['UI-FLOW-001', 'UI-FLOW-002']
    page.locator('#start-task').click()
    assert page.locator('#dialog-title').inner_text() == '确认本次任务'
    assert 'http://127.0.0.1:5020' in page.locator('#dialog-content').inner_text()


def test_selected_points_generate_and_scoped_case_view_clears_previous_selection(workbench):
    page = workbench
    assert page.locator('.module-local-head [data-ui="generate-context"]').is_disabled()
    page.locator('[data-asset-check="p1"]').check()
    assert page.locator('.module-local-head [data-ui="generate-context"]').is_enabled()
    page.locator('.module-local-head [data-ui="generate-context"]').click()
    assert page.evaluate('generationPoints.map(p=>p.id)') == ['p1']
    page.locator('[data-ui="close-dialog"]').first.click()
    page.evaluate("caseSelection=new Set(['stale-case'])")
    page.locator('[data-ui="point-cases"][data-id="p1"]').click()
    assert page.evaluate('caseSelection.size') == 0
    assert page.evaluate('pointFilter') == 'p1'
