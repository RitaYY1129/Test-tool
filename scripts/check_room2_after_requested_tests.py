"""只读确认只读 Runner 和 UI 登录测试没有推进炉室 2 新批次。"""

import json
from collections import Counter

from system3_outbound_and_seed import AUDIT_DIR, load_settings, occupied_rows, statuses


saved = json.loads((AUDIT_DIR / "result.json").read_text(encoding="utf-8"))
barcodes = saved["newBatch"]["barcodes"]
settings = load_settings()
current = statuses(settings, barcodes)
occupied = occupied_rows(settings)
rooms = Counter(int(row["room_id"]) for row in occupied)
assert len(current) == 28 and set(current.values()) == {1}
assert rooms == {2: 28}
assert {str(row["barcode"]).upper() for row in occupied} == set(barcodes)
print(json.dumps({"batchNo": saved["newBatch"]["batchNo"],
                  "currentStatus": 1, "roomCounts": dict(rooms)}, ensure_ascii=False))
