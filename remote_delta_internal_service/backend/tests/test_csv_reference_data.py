from __future__ import annotations

import csv
import json
import sys
from types import ModuleType
from types import SimpleNamespace

if "jdy_client" not in sys.modules:
    jdy_client = ModuleType("jdy_client")
    jdy_client.JdyClient = object
    jdy_client.JdyCredentials = object
    sys.modules["jdy_client"] = jdy_client

from app.services import delta_reference_data
from app.services.delta_reference_data import DeltaReferenceDataService
from delta_customer_request.reference_data.csv_loader import CsvReferenceDataProvider


def _write_csv(path, headers: list[str], rows: list[dict[str, object]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _write_minimal_package(data_dir) -> None:
    _write_csv(
        data_dir / "06_客户矿点标准表.csv",
        ["客户/矿点主键", "客户/矿点名称", "省", "市", "区县", "位置", "默认发货仓库", "维修距离KM", "大工责任人", "中工责任人", "车辆台数", "原始JSON"],
        [
            {
                "客户/矿点主键": "上湾煤矿",
                "客户/矿点名称": "上湾煤矿",
                "位置": "上湾煤矿",
                "默认发货仓库": "深圳仓",
                "维修距离KM": "12.5",
                "大工责任人": "刘孟富",
                "车辆台数": "3",
            }
        ],
    )
    _write_csv(
        data_dir / "07_车辆档案标准表.csv",
        ["车辆主键", "车辆识别码/车牌", "车架号/VIN", "车型", "客户名称", "出厂日期", "到矿验收日期", "质保到期日期", "是否在保", "大修日期", "备注", "原始JSON"],
        [
            {
                "车辆主键": "Z1201",
                "车辆识别码/车牌": "Z1201",
                "车架号/VIN": "LDTWLR5BA0E0A0009",
                "车型": "WLR-5B(A)",
                "客户名称": "上湾煤矿",
                "是否在保": "是",
            }
        ],
    )
    _write_csv(
        data_dir / "08_历史案例标准表.csv",
        [
            "历史单号",
            "提报类型",
            "车辆识别码/车牌",
            "矿点/客户",
            "车架号/VIN",
            "车型",
            "当前里程",
            "是否停运",
            "是否安全问题",
            "故障描述",
            "申报人",
            "申报日期",
            "重要程度",
            "问题分类",
            "故障类型",
            "真实维修方案",
            "是否派遣大工",
            "是否需要研发",
            "维修人员",
            "备件JSON",
            "知识库推荐JSON",
            "系统推荐",
            "对比差异",
            "审计来源",
            "原始JSON",
        ],
        [
            {
                "历史单号": "KHFK2024121800019",
                "车辆识别码/车牌": "Z1201",
                "矿点/客户": "上湾煤矿",
                "车型": "WLR-5B(A)",
                "是否停运": "True",
                "故障描述": "右后钢板断",
                "问题分类": "机械",
                "真实维修方案": "更换钢板",
                "维修人员": "邹加强",
                "备件JSON": json.dumps({"后钢板弹簧": {"code": "XS-1", "quantity": 1}}, ensure_ascii=False),
            }
        ],
    )
    _write_csv(
        data_dir / "09_大工能力与身份表.csv",
        ["大工姓名", "大工ID", "企业微信userid", "身份来源", "是否启用", "机械维修", "强电维修", "液压维修", "软件维修", "可用日期", "上次任务", "排班原始JSON", "身份更新时间"],
        [
            {
                "大工姓名": "刘孟富",
                "企业微信userid": "liumengfu",
                "是否启用": "是",
                "机械维修": "是",
                "强电维修": "否",
                "可用日期": "2026-06-24",
                "上次任务": "上湾煤矿巡检",
            }
        ],
    )
    _write_csv(
        data_dir / "10_物料标准表.csv",
        ["物料编码", "最新通用编码", "物料名称", "适用车型", "来源车型Sheet", "车用数量", "库存JSON", "报价JSON", "编码映射JSON", "配件目录JSON"],
        [
            {
                "物料编码": "OLD-1",
                "最新通用编码": "NEW-1",
                "物料名称": "后钢板弹簧",
                "适用车型": "WLR-5B(A)",
                "来源车型Sheet": "WLR-5B(A)",
                "车用数量": "1",
                "库存JSON": json.dumps({"model": "WLR-5B(A)", "warehouses": {"深圳仓": {"stock": 2}}}, ensure_ascii=False),
                "报价JSON": json.dumps({"new_name": "后钢板弹簧", "unit_price": 100}, ensure_ascii=False),
            }
        ],
    )


def test_csv_reference_provider_loads_normalized_package(tmp_path) -> None:
    _write_minimal_package(tmp_path)

    snapshot = CsvReferenceDataProvider(tmp_path).current_snapshot()

    assert snapshot.source == "csv"
    assert snapshot.customers["上湾煤矿"]["warehouse"] == "深圳仓"
    assert snapshot.vehicles["Z1201"]["car_type"] == "WLR-5B(A)"
    assert snapshot.history_cases[0]["spares"]["后钢板弹簧"]["quantity"] == 1
    assert snapshot.senior_skills["刘孟富"]["机械"] is True
    assert snapshot.senior_skills["刘孟富"]["电气"] is True
    assert snapshot.staff_schedule["刘孟富"]["available_date"] == "2026-06-24"
    assert snapshot.engineer_userids == {"刘孟富": "liumengfu"}
    assert snapshot.material_codes["OLD-1"]["new_code"] == "NEW-1"
    assert snapshot.pricing["NEW-1"]["unit_price"] == 100.0
    assert snapshot.inventory["OLD-1"]["warehouses"]["深圳仓"]["stock"] == 2


def test_delta_reference_service_can_select_csv_provider(monkeypatch, tmp_path) -> None:
    used_dirs: list[str] = []

    class FakeCsvProvider:
        def __init__(self, data_dir) -> None:
            used_dirs.append(str(data_dir))

        def current_snapshot(self):
            return {"snapshot": "csv"}

    monkeypatch.setattr(delta_reference_data, "CsvReferenceDataProvider", FakeCsvProvider)
    settings = SimpleNamespace(
        delta_processor=SimpleNamespace(
            reference_data_provider="csv",
            reference_data_dir=str(tmp_path),
            refresh_interval_seconds=0,
        ),
        jiandaoyun=SimpleNamespace(local_db_path="", snapshot_db_path=""),
    )

    snapshot = DeltaReferenceDataService(settings).current_snapshot()

    assert snapshot == {"snapshot": "csv"}
    assert used_dirs == [str(tmp_path)]
