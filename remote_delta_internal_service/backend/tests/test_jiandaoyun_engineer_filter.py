from __future__ import annotations

import sys
from types import ModuleType
from pathlib import Path

if "jdy_client" not in sys.modules:
    jdy_client = ModuleType("jdy_client")
    jdy_client.JdyClient = object
    jdy_client.JdyCredentials = object
    sys.modules["jdy_client"] = jdy_client

package = ModuleType("delta_customer_request")
package.__path__ = [str(Path(__file__).parents[1] / "delta_customer_request")]
sys.modules.setdefault("delta_customer_request", package)

from delta_customer_request.reference_data.jiandaoyun_loader import JiandaoyunReferenceDataProvider


def _provider() -> JiandaoyunReferenceDataProvider:
    return JiandaoyunReferenceDataProvider(api_key="x", app_id="app", forms={}, field_map={})


def test_engineer_users_enabled_filters_senior_candidates() -> None:
    sources = _provider()._map_sources(
        {
            "engineer_users": [
                {"engineer_name": {"name": "在职大工"}, "wecom_userid": "active-user", "enabled": "true"},
                {"engineer_name": {"name": "离职大工"}, "wecom_userid": "inactive-user", "enabled": "false"},
                {"engineer_name": {"name": "系统账号"}, "wecom_userid": "system-user", "enabled": "false"},
            ],
            "senior_skills": [
                {"engineer_name": {"name": "在职大工"}, "mechanical": "Y"},
                {"engineer_name": {"name": "离职大工"}, "mechanical": "Y"},
            ],
            "staff_schedule": [
                {"engineer_name": {"name": "在职大工"}, "available_date": "2026-06-23"},
                {"engineer_name": {"name": "离职大工"}, "available_date": "2026-06-23"},
            ],
            "mine_engineers": [
                {"mine_name": "有效客户", "engineer_name": {"name": "在职大工"}},
                {"mine_name": "无效客户", "engineer_name": {"name": "系统账号"}},
            ],
            "history_cases": [
                {
                    "request_id": "R-1",
                    "vehicle_plate": "A001",
                    "customer_name": "无效客户",
                    "problem_desc": "故障",
                    "maintenance_members": "离职大工",
                }
            ],
        }
    )

    assert sources["engineer_userids"] == {"在职大工": "active-user"}
    assert set(sources["senior_skills"]) == {"在职大工"}
    assert set(sources["staff_schedule"]) == {"在职大工"}
    assert sources["customers"]["有效客户"]["senior_maintenance"] == "在职大工"
    assert sources["customers"]["无效客户"].get("senior_maintenance") is None


def test_without_engineer_users_keeps_legacy_derived_people() -> None:
    sources = _provider()._map_sources(
        {
            "history_cases": [
                {
                    "request_id": "R-1",
                    "vehicle_plate": "A001",
                    "customer_name": "客户A",
                    "problem_desc": "故障",
                    "maintenance_members": "历史大工",
                }
            ]
        }
    )

    assert "历史大工" in sources["senior_skills"]
    assert "历史大工" in sources["staff_schedule"]
    assert sources["customers"]["客户A"]["senior_maintenance"] == "历史大工"


def test_inactive_raw_user_objects_are_excluded_without_engineer_users() -> None:
    sources = _provider()._map_sources(
        {
            "history_cases": [
                {
                    "request_id": "R-1",
                    "vehicle_plate": "A001",
                    "customer_name": "客户A",
                    "problem_desc": "故障",
                    "maintenance_members": [
                        {"name": "在职历史大工", "username": "active", "status": 1},
                        {"name": "离职历史大工", "username": "inactive", "status": -1},
                    ],
                    "updater": {"name": "deltaev", "username": "#admin", "status": 1},
                }
            ]
        }
    )

    assert set(sources["senior_skills"]) == {"在职历史大工"}
    assert set(sources["staff_schedule"]) == {"在职历史大工"}
