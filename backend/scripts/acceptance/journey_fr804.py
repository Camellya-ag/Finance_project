"""FR-804 两个专用客户真实旅程；失败即停止该客户，响应证据去掉令牌。"""
from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.core.mask import mask_text  # noqa: E402
from app.service.assessment import answers_for_total  # noqa: E402

ROOT = Path(__file__).resolve().parents[3] / "output/05-验收/FR-804旅程证据"
CUSTOMERS = [
    ("旅程甲", "zz_d9_journey_a", 239467, 70, "R5", "R4", {
        "investment_experience": "10年以上", "occupation": "民营企业主", "annual_income_range": "200万以上",
        "annual_income": "2000000", "total_assets": "30000000"}),
    ("旅程乙", "zz_d9_journey_b", 239468, 18, "R2", "R1", {
        "investment_experience": "3-5年", "occupation": "退休教师", "annual_income_range": "10-20万",
        "annual_income": "138000", "total_assets": "1200000"}),
]


def clean(value):
    if isinstance(value, dict):
        return {k: ("[已隐藏]" if "token" in k.lower() or "password" in k.lower() else clean(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [clean(x) for x in value]
    if isinstance(value, str):
        return mask_text(value)
    return value


class Journey:
    def __init__(self, client, name):
        self.client, self.name = client, name
        self.step = 0
        self.events = []
        self.folder = ROOT / name
        self.folder.mkdir(parents=True, exist_ok=True)

    def start(self, number, name):
        self.step, self.step_name, self.events = number, name, []

    def save(self):
        path = self.folder / f"{self.step:02d}-{self.step_name}.json"
        path.write_text(json.dumps(clean(self.events), ensure_ascii=False, indent=2), encoding="utf-8")

    def call(self, method, path, token, *, expected=200, **kwargs):
        headers = kwargs.pop("headers", {})
        response = self.client.request(method, path, headers={**headers, "Authorization": f"Bearer {token}"}, **kwargs)
        try:
            body = response.json()
        except ValueError:
            body = {"error": "响应非 JSON", "http_status": response.status_code}
        self.events.append({"method": method, "path": path, "http_status": response.status_code, "body": body})
        self.save()
        if body.get("code") != expected:
            raise RuntimeError(f"第 {self.step} 步 {path} 返回 HTTP {response.status_code}，code={body.get('code')}")
        return body.get("data")


def login(client, username):
    response = client.post("/api/auth/login", json={"username": username, "password": "Test@1234"})
    data = response.json()
    if data.get("code") != 200:
        raise RuntimeError(f"账号 {username} 登录失败：HTTP {response.status_code}, code={data.get('code')}")
    return data["data"]["access_token"]


def run_one(client, spec, tokens):
    name, username, cid, score, reject_level, pass_level, fields = spec
    journey = Journey(client, name)
    try:
        customer = login(client, username)
        advisor, risk, admin = tokens["advisor_li"], tokens["risk_qian"], tokens["admin"]
        journey.start(1, "开户画像")
        journey.call("POST", "/api/profile/create", advisor, json={"customer_id": cid, "fields": fields})
        journey.start(2, "风险评估")
        questionnaire = journey.call("GET", "/api/risk/questionnaire", customer)
        assessment = journey.call("POST", f"/api/profile/{cid}/assessment", customer, json={
            "request_id": f"d9-{cid}-assessment", "questionnaire_version": questionnaire["questionnaire_version"],
            "answers": answers_for_total(score)})
        if assessment["risk_level_code"] != ("C4" if score == 70 else "C1"):
            raise RuntimeError("问卷等级与预期不符")
        journey.start(3, "客服咨询")
        journey.call("POST", "/api/chat/customer", customer, json={"session_id": uuid.uuid4().hex,
                     "customer_id": cid, "message": "购买理财产品前需要做风险评估吗？"})
        journey.start(4, "适当性与申购")
        products = {}
        for level in (reject_level, pass_level):
            result = journey.call("GET", "/api/product/list", advisor,
                                  params={"risk_level": level, "status": "在售", "page_size": 100})
            candidates = [p for p in result["items"] if float(p["min_amount"]) <= 200000]
            if not candidates:
                raise RuntimeError(f"没有符合金额要求的 {level} 产品")
            products[level] = candidates[0]["id"]
        for level, expected in ((reject_level, 1005), (pass_level, 200)):
            result = journey.call("POST", "/api/operation/purchase", advisor, expected=expected,
                                  headers={"Idempotency-Key": uuid.uuid4().hex},
                                  json={"customer_id": cid, "product_id": products[level], "amount": "200000"})
        if result["status"] != "pending_confirm":
            raise RuntimeError("申购未进入二次确认")
        accepted = journey.call("POST", "/api/operation/confirm", advisor,
                                json={"confirm_token": result["pending_confirm"]["confirm_token"]})
        txn = accepted["transaction_no"]
        journey.start(5, "交易与持仓")
        deadline = time.monotonic() + 180
        while True:
            progress = journey.call("GET", f"/api/operation/transaction/{txn}", advisor)
            if progress.get("status") == "已确认" or progress.get("transaction_status") == "已确认":
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("等待份额确认超时")
            time.sleep(10)
        holdings = journey.call("POST", "/api/chat/customer", customer, json={"session_id": uuid.uuid4().hex,
                                "customer_id": cid, "message": "查询我的持仓"})
        if not holdings.get("holdings"):
            raise RuntimeError("客服未返回持仓")
        journey.start(6, "风控触发")
        monitor = journey.call("POST", "/api/risk/monitor", risk, json={"customer_id": cid,
                               "transaction_type": "转账", "direction": "转出", "amount": "200000"})
        if not monitor.get("alert") or not monitor.get("hits"):
            raise RuntimeError("交易没有触发预警")
        alert_id = monitor["alert"]["alert_id"]
        journey.start(7, "预警处置与工单")
        journey.call("PUT", f"/api/risk/alert/{alert_id}/handle", risk,
                     json={"action": "confirm", "handle_result": "验收测试：交易线索已核查"})
        detail = journey.call("GET", f"/api/risk/alert/{alert_id}", risk)
        order = detail.get("work_order")
        if not order:
            raise RuntimeError("预警未关联工单")
        journey.call("PUT", f"/api/workorder/{order['id']}", admin, json={"action": "approve", "note": "验收审核"})
        print(f"{name}: 七步完成", flush=True)
    except Exception as exc:
        print(f"{name}: 第 {journey.step} 步停止：{exc}", flush=True)
        return False
    return True


def main():
    with httpx.Client(base_url="http://127.0.0.1:8010", timeout=120) as client:
        tokens = {username: login(client, username) for username in ("advisor_li", "risk_qian", "admin")}
        results = [run_one(client, spec, tokens) for spec in CUSTOMERS]
    if not all(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
