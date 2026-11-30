"""一次性完成系统三占炉测试物料出库，并在炉室 2 装入一箱新物料。"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime
from pathlib import Path


PROJECT = Path(r"D:\qingfeng\steel_mill\src\SteelMill.Test\FieldOperationsTests\python_api_tests")
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "modules" / "现场作业" / "e2e"))

from common.config import load_settings  # noqa: E402
from common.database_assertions import PostgreSqlReadOnlyClient  # noqa: E402
from modules.现场作业.e2e.process_flow_e2e import (  # noqa: E402
    ApiClient,
    LoadingBoxPlan,
    LoadingPlan,
    ProcessFlowRunner,
    RedisClient,
    load_defaults,
)
from modules.现场作业.e2e.test_process_flow_e2e import (  # noqa: E402
    DATA,
    _resolve_existing_flow,
    _temporary_single_rack_layout,
)


ROOM_COUNTS = {2: 133, 3: 28, 10: 3, 13: 5, 14: 1, 17: 196}
SPEC_COUNTS = {1: 37, 5: 329}
TOTAL = sum(ROOM_COUNTS.values())
AUDIT_DIR = Path(__file__).resolve().parents[1] / "reports" / "system3_outbound_20261009"
REDIS_KEY = "Tansu:ProcessTrack:DevicePositions"


def save_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def journal(event: str, **details: object) -> None:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    record = {"at": datetime.now().isoformat(timespec="seconds"), "event": event, **details}
    with (AUDIT_DIR / "journal.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    print(f"[{event}] {details}", flush=True)


def occupied_rows(settings) -> list[dict]:
    sql = """
        SELECT b.furnace_room_id AS room_id, p.barcode, d.current_status,
               mi.spec_id, COUNT(*) AS occupied_positions
        FROM furnace_room_box_positions p
        JOIN furnace_room_boxes b ON b.id = p.furnace_room_box_id
        JOIN material_inbound_detail d ON d.barcode = p.barcode AND d.is_deleted = 0
        JOIN material_inbound mi ON mi.id = d.inbound_id AND mi.is_deleted = 0
        WHERE p.is_deleted = 0 AND p.status = 1 AND b.is_deleted = 0
          AND b.furnace_room_id BETWEEN 1 AND 20
        GROUP BY b.furnace_room_id, p.barcode, d.current_status, mi.spec_id
        ORDER BY b.furnace_room_id, p.barcode
    """
    with PostgreSqlReadOnlyClient(settings.database_profile("tansu")) as db:
        return db.fetch_all(sql)


def statuses(settings, barcodes: list[str]) -> dict[str, int]:
    sql = """
        SELECT barcode, current_status FROM material_inbound_detail
        WHERE is_deleted = 0 AND barcode = ANY(%(barcodes)s)
    """
    with PostgreSqlReadOnlyClient(settings.database_profile("tansu")) as db:
        return {row["barcode"]: row["current_status"] for row in db.fetch_all(sql, {"barcodes": barcodes})}


def available_by_spec(api: ApiClient) -> dict[int, int]:
    rows = api.get("/material-outbound/available/page", {"page": 1, "pageSize": 100})
    return {int(row["specId"]): int(row["availableCount"]) for row in rows}


def preflight(settings, api: ApiClient) -> tuple[dict[int, list[dict]], dict, dict[int, int]]:
    rows = occupied_rows(settings)
    by_room: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        by_room[int(row["room_id"])].append(row)
    counts = {room: len(items) for room, items in by_room.items()}
    specs = dict(Counter(int(row["spec_id"]) for row in rows))
    if counts != ROOM_COUNTS or specs != SPEC_COUNTS or len(rows) != TOTAL:
        raise RuntimeError(f"占炉集合发生变化：炉室={counts}，规格={specs}")
    if any(int(row["current_status"]) != 103 for row in rows):
        raise RuntimeError("目标集合中存在非冷却状态，拒绝批量处理")
    if available_by_spec(api):
        raise RuntimeError("执行前已有可出库物料，按规格出库可能误选，拒绝继续")
    detail = api.get("/process-tracks/config", {"systemNodeId": 3})
    if detail["config"]["racks"]:
        raise RuntimeError("系统三工艺配置已变化，拒绝覆盖现有架子")
    snapshot = {
        "systemNodeId": 3,
        "definitionVersion": detail["config"]["definitionVersion"],
        "rooms": counts,
        "specs": specs,
        "materials": rows,
    }
    return by_room, snapshot, detail


def position_for_room(api: ApiClient, redis: RedisClient, physical_slot: int, room_id: int) -> None:
    burning_slot = ((physical_slot - 3) % 20) + 1
    smoke_slot = burning_slot % 20 + 1
    redis.hset(REDIS_KEY, {7: burning_slot, 3: smoke_slot})
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        layout = api.get("/process-tracks/layout", {"systemNodeId": 3})
        positions = {
            int(slot["deviceId"]): int(slot["physicalSlot"])
            for slot in layout["slots"] if slot.get("deviceId") is not None
        }
        target = next((slot for slot in layout["slots"] if int(slot["furnaceRoomId"]) == room_id), None)
        if (layout["offsetConfirmed"] and positions.get(7) == burning_slot
                and positions.get(3) == smoke_slot and target
                and target.get("materialStatus") is None):
            return
        time.sleep(1)
    raise RuntimeError(f"炉室 {room_id} 未进入已确认的装出段")


def material_barcodes(detail: dict) -> set[str]:
    return {
        str(item["barcode"]).upper()
        for box in detail["boxes"] for item in box["materials"]
    }


def process_room(api: ApiClient, settings, room_id: int, expected: list[dict]) -> None:
    barcodes = {str(row["barcode"]).upper() for row in expected}
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        ready = api.get("/furnace-tapping/rooms", {"systemNodeId": 3})
        if any(int(row["furnaceRoomId"]) == room_id and not row["isTapped"] for row in ready):
            break
        time.sleep(1)
    else:
        raise RuntimeError(f"炉室 {room_id} 未进入可出炉列表")

    detail = api.get("/furnace-tapping/detail", {"furnaceRoomId": room_id})
    if detail["isTapped"] or material_barcodes(detail) != barcodes:
        raise RuntimeError(f"炉室 {room_id} 出炉详情与目标条码不一致")
    expected_positions = sum(int(row["occupied_positions"]) for row in expected)
    if int(detail["usedPositionCount"]) != expected_positions:
        raise RuntimeError(f"炉室 {room_id} 占用格位数量不一致")
    tapped = api.post("/furnace-tapping/confirm", {"furnaceRoomId": room_id})
    if int(tapped["materialCount"]) != len(barcodes) or int(tapped["releasedPositionCount"]) != expected_positions:
        raise RuntimeError(f"炉室 {room_id} 出炉返回数量不一致")
    journal("出炉", room_id=room_id, materials=len(barcodes), positions=expected_positions)

    for box in tapped["boxes"]:
        api.post("/furnace-tapping/box-spacing", {
            "furnaceRoomBoxOperationId": int(box["furnaceRoomBoxOperationId"]),
            "eastSpacingCm": 1, "westSpacingCm": 1,
        })
    journal("补录测试间距", room_id=room_id, boxes=len(tapped["boxes"]))

    inspection = api.get("/quality-inspection/detail", {"furnaceRoomId": room_id})
    if material_barcodes(inspection) != barcodes:
        raise RuntimeError(f"炉室 {room_id} 待质检条码与目标集合不一致")
    inspected = api.post("/quality-inspection/submit", {
        "furnaceRoomId": room_id,
        "results": [
            {"barcode": barcode, "inspectionResult": 1,
             "inspectionRemark": "系统三测试物料批量出库"}
            for barcode in sorted(barcodes)
        ],
    })
    if int(inspected["submittedCount"]) != len(barcodes):
        raise RuntimeError(f"炉室 {room_id} 质检返回数量不一致")
    current = statuses(settings, sorted(barcodes))
    if len(current) != len(barcodes) or set(current.values()) != {3}:
        raise RuntimeError(f"炉室 {room_id} 质检后状态未全部变为 3")
    journal("质检合格", room_id=room_id, materials=len(barcodes))


def seed_room_two(api: ApiClient, redis: RedisClient, settings, flow: dict, room_slot: int) -> dict:
    position_for_room(api, redis, room_slot, 2)
    usage = api.get("/furnace-loading/room-boxes-usage", {"furnaceRoomId": 2})
    if int(usage["usedPositionCount"]) != 0:
        raise RuntimeError("炉室 2 尚未清空，拒绝创建新批次")
    arguments = argparse.Namespace(
        system_node_id=3, reset_positions=False, movement_mode="queue",
        supplier_name=str(flow["supplier_name"]), spec_id=1,
        material_spec_value=None, weight=100.0,
    )
    runner = ProcessFlowRunner(api, redis, REDIS_KEY, arguments)
    runner.initialize()
    spec = runner.select_material_spec()
    if spec.spec_id != 1 or spec.occupy_space != 1:
        raise RuntimeError("新批次的规格 1 已变化，拒绝创建")
    chosen = None
    for box in usage["boxes"]:
        if int(box["usedPositionCount"]) != 0:
            continue
        box_usage = api.get("/furnace-loading/box-usage", {"furnaceRoomBoxId": int(box["id"])})
        groups = ProcessFlowRunner.allocate_connected_free_positions(box_usage, spec.occupy_space)
        if len(groups) >= 28:
            chosen = LoadingBoxPlan(int(box["id"]), str(box["boxName"]), groups[:28])
            break
    if chosen is None:
        raise RuntimeError("炉室 2 没有可容纳 28 件的一只空料箱")
    plan = LoadingPlan(2, "2#", [chosen], 28, 28)
    barcodes, batch_no = runner.create_inbound(spec, 28)
    journal("新批次入库", batch_no=batch_no, materials=28, box_id=chosen.furnace_room_box_id)
    loaded_room = runner.load_materials(barcodes, batch_no, plan, 1, spec.occupy_space)
    if loaded_room != 2:
        raise RuntimeError("新批次装炉目标不是炉室 2")
    current = statuses(settings, barcodes)
    if len(current) != 28 or set(current.values()) != {1}:
        raise RuntimeError("新批次装炉后状态不是全部为 1")
    journal("新批次装炉后停止", batch_no=batch_no, room_id=2, materials=28)
    return {"batchNo": batch_no, "barcodes": barcodes, "roomId": 2,
            "boxId": chosen.furnace_room_box_id, "status": 1}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true", help="执行 API 写操作；缺省仅预检")
    args = parser.parse_args()
    settings = load_settings()
    api = ApiClient(settings.environment.base_url, 90)
    account = settings.account()
    api.login(account.username, account.password)
    by_room, snapshot, original_detail = preflight(settings, api)
    save_json(AUDIT_DIR / "before.json", snapshot)
    journal("预检通过", rooms=ROOM_COUNTS, specs=SPEC_COUNTS, total=TOTAL)
    if not args.execute:
        return

    if not settings.environment.capabilities.allow_mutation or settings.environment.base_url != "http://127.0.0.1:5010":
        raise RuntimeError("仅允许本机已授权的碳素测试环境执行")
    flow = _resolve_existing_flow(DATA)
    if int(flow["system_node_id"]) != 3:
        raise RuntimeError("测试数据目标系统不是系统三")
    settings = replace(settings, report_directory=AUDIT_DIR)
    room_slots = {
        int(room["furnaceRoomId"]): int(room["physicalSlot"])
        for room in original_detail["config"]["furnaceRooms"]
    }
    all_barcodes = sorted(str(row["barcode"]).upper() for rows in by_room.values() for row in rows)
    defaults = load_defaults()
    new_batch = None
    try:
        with _temporary_single_rack_layout(settings, flow):
            with RedisClient(defaults["redis_host"], defaults["redis_port"], "",
                             defaults["redis_database"], 5.0) as redis:
                for room_id in (3, 10, 13, 14, 17, 2):
                    position_for_room(api, redis, room_slots[room_id], room_id)
                    process_room(api, settings, room_id, by_room[room_id])
                current = statuses(settings, all_barcodes)
                if len(current) != TOTAL or set(current.values()) != {3}:
                    raise RuntimeError("出库前 366 件物料未全部处于已质检状态")
                available = available_by_spec(api)
                if available != SPEC_COUNTS:
                    raise RuntimeError(f"可出库规格集合不等于目标 366 件：{available}")
                shipped = api.post("/material-outbound/submit", {
                    "remark": "系统三 366 件测试物料批量出库",
                    "items": [{"specId": spec_id, "quantity": quantity}
                              for spec_id, quantity in sorted(SPEC_COUNTS.items())],
                })
                shipped_barcodes = {str(item["barcode"]).upper() for item in shipped["details"]}
                if int(shipped["quantity"]) != TOTAL or shipped_barcodes != set(all_barcodes):
                    raise RuntimeError("出库结果条码集合与预检的 366 件不一致")
                journal("全部出库", outbound_no=shipped["outboundNo"], materials=TOTAL)
                current = statuses(settings, all_barcodes)
                if len(current) != TOTAL or set(current.values()) != {4}:
                    raise RuntimeError("出库后 366 件物料未全部处于状态 4")
                new_batch = seed_room_two(api, redis, settings, flow, room_slots[2])
    except Exception as error:
        journal("执行中断", error=str(error))
        raise

    remaining = occupied_rows(settings)
    if len(remaining) != 28 or {int(row["room_id"]) for row in remaining} != {2}:
        raise RuntimeError("最终占炉集合不是炉室 2 的 28 件")
    if {str(row["barcode"]).upper() for row in remaining} != set(new_batch["barcodes"]):
        raise RuntimeError("最终占炉条码不是新批次的 28 件")
    final_config = api.get("/process-tracks/config", {"systemNodeId": 3})
    if final_config["config"]["racks"] != original_detail["config"]["racks"]:
        raise RuntimeError("系统三原工艺架子配置未恢复")
    result = {"outboundNo": shipped["outboundNo"], "outboundCount": TOTAL,
              "newBatch": new_batch, "remainingRoomCounts": {2: 28},
              "restoredDefinitionVersion": final_config["config"]["definitionVersion"]}
    save_json(AUDIT_DIR / "result.json", result)
    journal("完成", outbound_no=shipped["outboundNo"], new_batch_no=new_batch["batchNo"])


if __name__ == "__main__":
    main()
