"""知识库上传、列表、检索、版本切换、删除的真实环境实测（D9 实测，API 2.4，FR-101 至 FR-108）。

- 只往已在运行的 8010 发真实请求，不启动、不停止任何服务进程。
- 测试文档标题以"【D9实测】"开头，正文含专用暗号，测试结束全部处于"过期"状态。
- 不删除、不修改任何已有文档；数据库只做只读查询（核对话归档编号），不写库。
- 每步证据（去掉令牌）存 output/05-验收/知识库实测证据/NN-步骤名.json。

用法（在 backend/ 下，设好 WEALTH_ENV_FILE 后）：
    python -I scripts/acceptance/knowledge_live.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.core.mask import mask_text  # noqa: E402

ROOT = Path(__file__).resolve().parents[2].parent / "output/05-验收/知识库实测证据"
BASE_URL = "http://127.0.0.1:8010"
PASSWORD = "Test@1234"
DEMO_CUSTOMER_ID = 239469  # zz_d9_demo_a（演示甲）

# 测试文档内容：暗号与口令是知识库中不存在的虚构内容
CIPHER_MAIN = "青柚七号"
CIPHER_INTERNAL = "绛珠三号"
KEYNUM_V1 = "8472913"
KEYNUM_V2 = "2519604"
DOC_TITLE_V1 = f"【D9实测】{CIPHER_MAIN}操作规程"
INTERNAL_TITLE = f"【D9实测】{CIPHER_INTERNAL}内部规程"
QA_QUESTION = f"{CIPHER_MAIN}操作规程里规定的核验口令是多少？"
NONEXISTENT_ID = 99999999


def v1_text() -> str:
    return (
        f"# {DOC_TITLE_V1}\n\n"
        f"本文为验收测试文档，不代表真实业务。\n\n"
        f"## 总则\n\n"
        f"{CIPHER_MAIN}规程是一套虚构的内部核验流程。执行{CIPHER_MAIN}核验时，"
        f"柜面人员必须先核对授权暗号“{CIPHER_MAIN}”，再读取核验口令。"
        f"当前版本（v1）的核验口令是 {KEYNUM_V1}，仅供验收测试检索验证使用。\n\n"
        f"## 操作步骤\n\n"
        f"第一步，登录虚构核验台；第二步，输入暗号{CIPHER_MAIN}；第三步，系统回显核验口令 {KEYNUM_V1}，"
        f"操作员复述后完成核验。整个流程为虚构场景，不涉及任何真实账户、产品或客户。\n"
    )


def v2_text() -> str:
    return v1_text().replace(KEYNUM_V1, KEYNUM_V2).replace("（v1）", "（v2）")


def internal_text() -> str:
    return (
        f"# {INTERNAL_TITLE}\n\n"
        f"本文为验收测试文档，不代表真实业务。\n\n"
        f"## 内部规程说明\n\n"
        f"{CIPHER_INTERNAL}规程是一条虚构的内部操作指引，仅供内部员工查阅。执行{CIPHER_INTERNAL}核验时，"
        f"内部员工使用的回执编号是 6405。客户渠道不应检索到本规程的任何内容。\n"
    )


def clean(value):
    if isinstance(value, dict):
        return {k: ("[已隐藏]" if "token" in k.lower() or "password" in k.lower() else clean(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [clean(x) for x in value]
    if isinstance(value, str):
        return mask_text(value)
    return value



def hc(http, body):
    """证据里的状态简述：HTTP 状态码 + 业务码。"""
    return f"HTTP {http}, code={body.get('code')}"


def hcm(http, body):
    """hc 加上 message 字段。"""
    return f"{hc(http, body)}, message={body.get('message')}"


class StepFailure(RuntimeError):
    pass


class Recorder:
    """一个步骤的证据：所有请求与断言，随时写盘，失败也留痕。"""

    def __init__(self, number: int, name: str):
        self.number = number
        self.name = name
        self.events: list = []
        self.assertions: list[dict] = []
        self.notes: list[str] = []
        self.result = "未执行"
        self.detail = ""

    def save(self):
        ROOT.mkdir(parents=True, exist_ok=True)
        path = ROOT / f"{self.number:02d}-{self.name}.json"
        payload = {
            "step": self.number,
            "name": self.name,
            "result": self.result,
            "detail": self.detail,
            "assertions": self.assertions,
            "notes": self.notes,
            "events": self.events,
        }
        path.write_text(json.dumps(clean(payload), ensure_ascii=False, indent=2), encoding="utf-8")

    def check(self, label: str, ok: bool, detail: str = ""):
        self.assertions.append({"assertion": label, "pass": bool(ok), "detail": detail})
        if not ok:
            raise StepFailure(f"断言失败：{label}" + (f"（{detail}）" if detail else ""))

    def expect(self, label: str, ok: bool, detail: str = ""):
        """记录断言但不中断步骤（用于末尾的汇总结论）。"""
        self.assertions.append({"assertion": label, "pass": bool(ok), "detail": detail})
        return ok


class Live:
    def __init__(self):
        self.client = httpx.Client(base_url=BASE_URL, timeout=180)
        self.tokens: dict[str, str] = {}
        self.step: Recorder | None = None
        self.state: dict = {"uploaded_ids": [], "sessions": {}}
        self.summary: list[dict] = []

    # ------------------------------------------------------------ 基础
    def login(self, username: str) -> str:
        response = self.client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        data = response.json()
        if data.get("code") != 200:
            raise RuntimeError(f"账号 {username} 登录失败：HTTP {response.status_code}, code={data.get('code')}")
        return data["data"]["access_token"]

    def call(self, method, path, token, **kwargs):
        """发请求并记录证据，返回 (http_status, body)。不做任何断言。"""
        headers = kwargs.pop("headers", {})
        if token:
            headers = {**headers, "Authorization": f"Bearer {token}"}
        response = self.client.request(method, path, headers=headers, **kwargs)
        try:
            body = response.json()
        except ValueError:
            body = {"error": "响应非 JSON", "http_status": response.status_code}
        if self.step:
            self.step.events.append({"method": method, "path": path, "http_status": response.status_code, "body": body})
            self.step.save()
        return response.status_code, body

    def upload(self, token, filename, content: bytes, **form):
        files = {"file": (filename, content)}
        return self.call("POST", "/api/knowledge/upload", token, files=files, data=form)

    def list_docs(self, token, **params):
        params.setdefault("page_size", 100)
        return self.call("GET", "/api/knowledge/list", token, params=params)

    def search(self, token, query, **body):
        return self.call("POST", "/api/knowledge/search", token, json={"query": query, **body})

    def chat(self, token, session_key: str, message: str):
        session_id = self.state["sessions"].setdefault(session_key, uuid.uuid4().hex)
        return self.call("POST", "/api/chat/customer", token, json={
            "session_id": session_id, "customer_id": DEMO_CUSTOMER_ID, "message": message})

    def active_total(self, token) -> int:
        _, body = self.list_docs(token, status="有效")
        return int(body.get("data", {}).get("total", -1))

    # ------------------------------------------------------------ 步骤
    def run_step(self, number: int, name: str, func):
        self.step = Recorder(number, name)
        outcome = "通过"
        try:
            func()
            self.step.result = "通过"
        except Exception as exc:  # noqa: BLE001 - 实测脚本：任何失败都记录并停止
            outcome = "失败"
            self.step.result = "失败"
            self.step.detail = str(exc)
        finally:
            self.step.save()
            self.summary.append({"step": number, "name": name, "result": self.step.result,
                                 "detail": self.step.detail})
            print(f"第 {number} 步 {name}: {self.step.result}" +
                  (f"（{self.step.detail}）" if self.step.detail else ""), flush=True)
            self.step = None
        return outcome == "通过"

    # ---- 第 0 步：基线统计
    def step0(self):
        st = self.state
        st["baseline_active_total"] = self.active_total(self.tokens["admin"])
        self.step.notes.append(f"基线有效文档总数：{st['baseline_active_total']}")
        self.step.check("基线有效文档数为非负整数", st["baseline_active_total"] >= 0)

    # ---- 第 1 步：权限
    def step1(self):
        advisor, admin = self.tokens["advisor_li"], self.tokens["admin"]
        content = v1_text().encode("utf-8")
        http, body = self.upload(advisor, "d9_test_probe.md", content,
                                 knowledge_type="操作指南", title="【D9实测】权限探针")
        self.step.check("顾问上传返回 403", http == 403 and body.get("code") == 403, hc(http, body))
        http, body = self.list_docs(advisor)
        self.step.check("顾问列表返回 403", http == 403 and body.get("code") == 403, hc(http, body))
        http, body = self.call("DELETE", f"/api/knowledge/{NONEXISTENT_ID}", advisor)
        self.step.check("顾问删除返回 403", http == 403 and body.get("code") == 403, hc(http, body))
        http, body = self.list_docs(admin)
        self.step.check("管理员列表返回 200", http == 200 and body.get("code") == 200, hc(http, body))

    # ---- 第 2 步：上传 v1
    def step2(self):
        admin = self.tokens["admin"]
        http, body = self.upload(admin, "d9_test_qingyou_v1.md", v1_text().encode("utf-8"),
                                 knowledge_type="操作指南", title=DOC_TITLE_V1, access_scope="公开")
        self.step.check("上传返回 200", http == 200 and body.get("code") == 200, hc(http, body))
        data = body.get("data") or {}
        st = self.state
        st["v1_id"], st["doc_key"] = data.get("id"), data.get("doc_key")
        st["uploaded_ids"].append(st["v1_id"])
        self.step.check("返回版本为 v1", data.get("version") == "v1", f"version={data.get('version')}")
        self.step.check("返回状态为有效", data.get("status") == "有效", f"status={data.get('status')}")
        self.step.check("返回 chunk_count 大于 0", (data.get("chunk_count") or 0) > 0,
                        f"chunk_count={data.get('chunk_count')}")
        self.step.check("doc_key 非空", bool(st["doc_key"]))
        http, body = self.list_docs(admin, doc_key=st["doc_key"])
        items = (body.get("data") or {}).get("items") or []
        actives = [x for x in items if x.get("status") == "有效"]
        self.step.check("按 doc_key 查询共 1 条", len(items) == 1, f"条数={len(items)}")
        self.step.check("该条状态为有效", len(actives) == 1 and actives[0].get("id") == st["v1_id"])
        self.step.check("标题为上传标题", items and items[0].get("title") == DOC_TITLE_V1,
                        f"title={items[0].get('title') if items else None}")
        self.step.check("访问范围为公开", items and items[0].get("access_scope") == "公开")
        self.step.check("知识类型为操作指南", items and items[0].get("knowledge_type") == "操作指南")

    # ---- 第 3 步：检索
    def step3(self):
        st = self.state
        for role in ("admin", "zz_d9_demo_a"):
            http, body = self.search(self.tokens[role], f"{CIPHER_MAIN}核验口令", top_k=10, min_score=0)
            self.step.check(f"{role} 检索返回 200", http == 200 and body.get("code") == 200,
                            hc(http, body))
            results = (body.get("data") or {}).get("results") or []
            mine = [r for r in results if r.get("source_id") == st["v1_id"]]
            self.step.check(f"{role} 检索命中 v1 文档", len(mine) > 0,
                            f"source_id 集合={sorted({r.get('source_id') for r in results})}")
            hit_text = "".join(r.get("content") or "" for r in mine)
            self.step.check(f"{role} 命中内容含 v1 关键数字", KEYNUM_V1 in hit_text)

    # ---- 第 4 步：客服问答
    def step4(self):
        st = self.state
        http, body = self.chat(self.tokens["zz_d9_demo_a"], "qa_first", QA_QUESTION)
        self.step.check("客服对话返回 200", http == 200 and body.get("code") == 200,
                        hc(http, body))
        data = body.get("data") or {}
        reply = data.get("reply") or ""
        refs = data.get("source_references") or []
        self.step.notes.append(f"回答前 200 字：{reply[:200]}")
        self.step.check("回答含 v1 关键数字", KEYNUM_V1 in reply, f"reply 含口令={KEYNUM_V1 in reply}")
        self.step.check("来源引用指向 v1 文档", any(r.get("source_id") == st["v1_id"] for r in refs),
                        f"refs={[(r.get('source'), r.get('source_id')) for r in refs]}")
        st["qa1_reply"] = reply

    # ---- 第 5 步：上传 v2
    def step5(self):
        st, admin = self.state, self.tokens["admin"]
        http, body = self.upload(admin, "d9_test_qingyou_v2.md", v2_text().encode("utf-8"),
                                 knowledge_type="操作指南", doc_key=st["doc_key"])
        self.step.check("上传 v2 返回 200", http == 200 and body.get("code") == 200, hc(http, body))
        data = body.get("data") or {}
        st["v2_id"] = data.get("id")
        st["uploaded_ids"].append(st["v2_id"])
        self.step.check("返回版本为 v2", data.get("version") == "v2", f"version={data.get('version')}")
        self.step.check("doc_key 与 v1 一致", data.get("doc_key") == st["doc_key"])
        http, body = self.list_docs(admin, doc_key=st["doc_key"])
        items = (body.get("data") or {}).get("items") or []
        self.step.check("按 doc_key 查询共 2 条", len(items) == 2, f"条数={len(items)}")
        status_by_id = {x.get("id"): x.get("status") for x in items}
        self.step.check("v1 状态为过期", status_by_id.get(st["v1_id"]) == "过期", f"状态={status_by_id}")
        self.step.check("v2 状态为有效", status_by_id.get(st["v2_id"]) == "有效", f"状态={status_by_id}")
        http, body = self.search(admin, f"{CIPHER_MAIN}核验口令", top_k=10, min_score=0)
        results = (body.get("data") or {}).get("results") or []
        ids = {r.get("source_id") for r in results}
        mine = [r for r in results if r.get("source_id") in (st["v1_id"], st["v2_id"])]
        self.step.check("检索命中 v2", st["v2_id"] in ids, f"source_id 集合={sorted(x for x in ids if x)}")
        self.step.check("检索结果不再出现 v1", st["v1_id"] not in ids)
        hit_text = "".join(r.get("content") or "" for r in mine)
        self.step.check("命中内容含 v2 关键数字", KEYNUM_V2 in hit_text)
        self.step.check("命中内容不含 v1 关键数字", KEYNUM_V1 not in hit_text)

    # ---- 第 6 步：访问范围（内部文档）
    def step6(self):
        st, admin = self.state, self.tokens["admin"]
        http, body = self.upload(admin, "d9_test_jiangzhu.md", internal_text().encode("utf-8"),
                                 knowledge_type="操作指南", title=INTERNAL_TITLE, access_scope="内部")
        self.step.check("上传内部文档返回 200", http == 200 and body.get("code") == 200,
                        hc(http, body))
        data = body.get("data") or {}
        st["internal_id"] = data.get("id")
        st["uploaded_ids"].append(st["internal_id"])
        st["internal_key"] = data.get("doc_key")
        query = f"{CIPHER_INTERNAL}回执编号"
        http, body = self.search(admin, query, top_k=10, min_score=0)
        results = (body.get("data") or {}).get("results") or []
        self.step.check("员工（管理员）检索命中内部文档",
                        any(r.get("source_id") == st["internal_id"] for r in results),
                        f"source_id 集合={sorted({r.get('source_id') for r in results})}")
        http, body = self.search(self.tokens["zz_d9_demo_a"], query, top_k=10, min_score=0)
        results = (body.get("data") or {}).get("results") or []
        self.step.check("客户检索命中不到内部文档",
                        not any(r.get("source_id") == st["internal_id"] for r in results),
                        f"HTTP {http}, 集合={sorted(r.get('source_id') for r in results if r.get('source_id'))}")

    # ---- 第 7 步：删除
    def step7(self):
        st, admin = self.state, self.tokens["admin"]
        for label, doc_id in (("v2", st["v2_id"]), ("内部文档", st["internal_id"])):
            http, body = self.call("DELETE", f"/api/knowledge/{doc_id}", admin)
            data = body.get("data") or {}
            self.step.check(f"删除{label}返回 200 且状态为过期",
                            http == 200 and body.get("code") == 200 and data.get("status") == "过期",
                            f"HTTP {http}, data={data}")
            self.step.check(f"删除{label}的向量数大于 0", (data.get("deleted_vectors") or 0) > 0,
                            f"deleted_vectors={data.get('deleted_vectors')}")
        http, body = self.list_docs(admin, doc_key=st["doc_key"])
        items = (body.get("data") or {}).get("items") or []
        status_by_id = {x.get("id"): x.get("status") for x in items}
        self.step.check("列表中 v1、v2 均为过期",
                        all(s == "过期" for s in status_by_id.values()), f"状态={status_by_id}")
        http, body = self.list_docs(admin, doc_key=st["internal_key"])
        internal_items = (body.get("data") or {}).get("items") or []
        self.step.check("列表中内部文档为过期",
                        len(internal_items) == 1 and internal_items[0].get("status") == "过期",
                        f"items={[(x.get('id'), x.get('status')) for x in internal_items]}")
        st["archive_paths"] = {str(x.get("id")): x.get("minio_path") for x in items + internal_items}
        for label, cipher in (("主文档", CIPHER_MAIN), ("内部文档", CIPHER_INTERNAL)):
            http, body = self.search(admin, f"{cipher}核验口令 回执编号", top_k=10, min_score=0)
            results = (body.get("data") or {}).get("results") or []
            ids = {r.get("source_id") for r in results}
            gone = not ids.intersection({st["v1_id"], st["v2_id"], st["internal_id"]})
            self.step.check(f"{label}暗号检索命中不到已删文档", gone,
                            f"HTTP {http}, code={body.get('code')}, source_id 集合={sorted(x for x in ids if x)}")
        http, body = self.chat(self.tokens["zz_d9_demo_a"], "qa_after_delete", QA_QUESTION)
        self.step.check("删除后客服对话返回 200", http == 200 and body.get("code") == 200,
                        hc(http, body))
        data = body.get("data") or {}
        reply = data.get("reply") or ""
        refs = data.get("source_references") or []
        self.step.notes.append(f"删除后再问回答前 200 字：{reply[:200]}")
        no_number = KEYNUM_V1 not in reply and KEYNUM_V2 not in reply
        no_ref = not any(r.get("source_id") in (st["v1_id"], st["v2_id"]) for r in refs)
        self.step.check("删除后回答不含关键数字（或为兜底话术）", no_number,
                        f"fallback={data.get('fallback')}, 含 v1={KEYNUM_V1 in reply}, 含 v2={KEYNUM_V2 in reply}")
        self.step.check("删除后不再引用该文档", no_ref,
                        f"refs={[(r.get('source'), r.get('source_id')) for r in refs]}")

    # ---- 第 8 步：异常输入
    def step8(self):
        admin = self.tokens["admin"]
        # PNG 文件头改名 .md：内容不是文本，应返回 400
        png = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
               b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89")
        http, body = self.upload(admin, "d9_test_fake.png.md", png,
                                 knowledge_type="操作指南", title="【D9实测】类型探针")
        self.step.check("png 内容改名 .md 返回 400", http == 400 and body.get("code") == 400,
                        hcm(http, body))
        big = ("超体积测试行" * 600000).encode("utf-8")  # 6×3×600000 ≈ 10.8 MB
        self.step.check("构造的超限文件确实超过 10 MB", len(big) > 10 * 1024 * 1024, f"字节数={len(big)}")
        http, body = self.upload(admin, "d9_test_oversize.md", big,
                                 knowledge_type="操作指南", title="【D9实测】体积探针")
        self.step.check("超过 10 MB 返回 400", http == 400 and body.get("code") == 400,
                        hcm(http, body))
        http, body = self.call("DELETE", f"/api/knowledge/{NONEXISTENT_ID}", admin)
        self.step.check("删除不存在的编号返回 404", http == 404 and body.get("code") == 404,
                        hcm(http, body))

    # ---- 第 9 步：其他文档不受影响
    def step9(self):
        st = self.state
        final_total = self.active_total(self.tokens["admin"])
        st["final_active_total"] = final_total
        self.step.notes.append(f"结束后有效文档总数：{final_total}（基线 {st['baseline_active_total']}）")
        http, body = self.list_docs(self.tokens["admin"], status="有效")
        items = (body.get("data") or {}).get("items") or []
        mine_alive = [x for x in items if (x.get("title") or "").startswith("【D9实测】")]
        self.step.check("有效文档数与基线一致", final_total == st["baseline_active_total"],
                        f"基线={st['baseline_active_total']}, 结束={final_total}")
        self.step.check("自己的文档没有一条仍处于有效", len(mine_alive) == 0,
                        f"残留={[(x.get('id'), x.get('title')) for x in mine_alive]}")

    # ------------------------------------------------------------ 收尾
    def cleanup(self):
        """无论中途成败，把已上传的测试文档全部删成过期。"""
        recorder = Recorder(97, "清理删除")
        self.step = recorder
        deleted = []
        for doc_id in list(dict.fromkeys(self.state["uploaded_ids"])):
            try:
                http, body = self.call("DELETE", f"/api/knowledge/{doc_id}", self.tokens["admin"])
                data = body.get("data") or {}
                deleted.append({"id": doc_id, "http_status": http, "status": data.get("status"),
                                "deleted_vectors": data.get("deleted_vectors")})
            except Exception as exc:  # noqa: BLE001
                recorder.notes.append(f"删除 {doc_id} 异常：{exc}")
        recorder.notes.append(f"清理删除结果：{json.dumps(deleted, ensure_ascii=False)}")
        recorder.result = "完成"
        recorder.save()
        self.step = None
        return deleted

    async def collect_archive_ids(self) -> dict:
        """只读查询：本次客服问答写入 conversation_archive 的行编号。"""
        from sqlalchemy import text

        from app.core.database import get_engine

        sessions = self.state["sessions"]
        result = {}
        async with get_engine().connect() as conn:
            for _key, session_id in sessions.items():
                rows = (await conn.execute(
                    text("SELECT id FROM conversation_archive WHERE session_id = :sid ORDER BY id"),
                    {"sid": session_id})).scalars().all()
                result[session_id] = [int(x) for x in rows]
        return result

    def write_summary(self, archive_ids: dict, cleanup_result: list):
        payload = {
            "summary": self.summary,
            "state": {k: v for k, v in self.state.items() if k != "sessions"},
            "sessions": self.state["sessions"],
            "conversation_archive_ids": archive_ids,
            "cleanup": cleanup_result,
        }
        path = ROOT / "98-汇总.json"
        path.write_text(json.dumps(clean(payload), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"汇总已写入 {path}", flush=True)


def main():
    live = Live()
    try:
        for username in ("admin", "advisor_li", "zz_d9_demo_a"):
            live.tokens[username] = live.login(username)
        print("三个账号登录成功", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"登录失败，停止：{exc}", flush=True)
        raise SystemExit(1) from None

    steps = [
        (0, "基线统计", live.step0),
        (1, "权限", live.step1),
        (2, "上传v1", live.step2),
        (3, "检索", live.step3),
        (4, "客服问答", live.step4),
        (5, "上传v2版本切换", live.step5),
        (6, "访问范围", live.step6),
        (7, "删除", live.step7),
        (8, "异常输入", live.step8),
        (9, "其他文档不受影响", live.step9),
    ]
    failed_at = None
    for number, name, func in steps:
        if not live.run_step(number, name, func):
            failed_at = number
            print(f"第 {number} 步失败，按任务要求停止后续步骤", flush=True)
            break

    print("开始清理：删除本次上传的全部测试文档", flush=True)
    cleanup_result = live.cleanup()
    # 清理后再统计一次有效文档数，作为第 9 步之外的旁证
    try:
        recorder = Recorder(96, "清理后有效文档统计")
        live.step = recorder
        total = live.active_total(live.tokens["admin"])
        baseline = live.state.get("baseline_active_total", -1)
        recorder.notes.append(f"清理后有效文档总数：{total}（基线 {baseline}）")
        recorder.expect("清理后有效文档数不多于基线", total <= baseline or baseline < 0)
        recorder.result = "完成"
        recorder.save()
        live.step = None
    except Exception as exc:  # noqa: BLE001
        print(f"清理后统计失败：{exc}", flush=True)

    try:
        archive_ids = asyncio.run(live.collect_archive_ids())
    except Exception as exc:  # noqa: BLE001
        print(f"只读查询会话归档编号失败：{exc}", flush=True)
        archive_ids = {"error": str(exc)}
    live.write_summary(archive_ids, cleanup_result)
    if failed_at is not None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
