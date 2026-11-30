import json

from testpilot.parsers.difference_checker import compare_documents
from testpilot.parsers.openapi_parser import OpenApiParser
from testpilot.parsers.curl_parser import parse_curl
from testpilot.parsers.har_parser import HarParser


def test_har_and_difference(tmp_path):
    har = tmp_path / "sample.har"
    har.write_text("""{"log":{"version":"1.2","entries":[{"request":{
      "method":"GET","url":"https://api.example.test/users?id=1",
      "queryString":[{"name":"id","value":"1"}],"headers":[{"name":"Authorization","value":"secret"}]
    },"response":{"status":200,"statusText":"OK"}}]}}""", encoding="utf-8")
    captured = HarParser().parse_file(har)
    curl = parse_curl("curl https://api.example.test/users")
    result = compare_documents(captured, curl)
    assert captured.endpoints[0].security
    assert result["shared_count"] == 1
    assert result["differences"][0]["security_mismatch"]


def test_compare_contract_with_har_json_fields_without_copying_response_values(tmp_path):
    schema = {"type": "object", "required": ["id", "requiredField"], "properties": {
        "id": {"type": "integer"}, "requiredField": {"type": "string"}, "optional": {"type": "string"},
        "items": {"type": "array", "items": {"properties": {"value": {"type": "number"}}}},
    }}
    reference = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Payload"}}}}
    contract = OpenApiParser().parse_dict({
        "openapi": "3.0.0", "components": {"schemas": {"Payload": schema}},
        "paths": {"/items/{id}": {"post": {"requestBody": reference, "responses": {"200": reference}}}},
    })
    request = {"method": "POST", "url": "https://api.example.test/items/42", "postData": {
        "mimeType": "application/json; charset=utf-8", "text": '{"id": 1, "requiredField": "ok"}',
    }}
    response = {"status": 200, "content": {"mimeType": "application/json", "text": json.dumps({
        "id": True, "items": [{"value": 10}, {"value": 2.5}], "extra": "private response value",
    })}}
    path = tmp_path / "captured.har"
    path.write_text(json.dumps({"log": {"entries": [{"request": request, "response": response}]}}), encoding="utf-8")
    captured = HarParser().parse_file(path)
    assert "private response value" not in json.dumps(captured.endpoints[0].responses)
    changes = compare_documents(contract, captured)["differences"][0]["field_differences"]
    assert {(change["scope"], change["path"], change["change"]) for change in changes} == {
        ("response:200", '$["id"]', "type_mismatch"),
        ("response:200", '$["requiredField"]', "required_not_observed"),
        ("response:200", '$["extra"]', "observed_only"),
    }
    reversed_changes = compare_documents(captured, contract)["differences"][0]["field_differences"]
    assert [{**change, "left": change["right"], "right": change["left"]} for change in reversed_changes] == changes
