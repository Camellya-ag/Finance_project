"""业务操作接口（API 2.7，FR-503 至 FR-506）：APIRouter 按接口分文件组织。

- POST /api/operation/purchase   申购（理财顾问，名下）
- POST /api/operation/redeem     赎回（理财顾问，名下）
- POST /api/operation/transfer   转账（客户经理，名下）
- PUT  /api/operation/contact    联系信息更新（客户经理，名下）
- POST /api/operation/confirm    二次确认（原经办人）
- GET  /api/operation/transaction/{transaction_no}  交易进度（客户本人、顾问经理名下、风控管理员全部）

业务逻辑都在 app/service/order.py 的 OrderService，这里只做参数校验和角色级判定。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.operation import confirm, contact, purchase, redeem, transaction, transfer

router = APIRouter(tags=["业务操作"])
for _module in (purchase, redeem, transfer, contact, confirm, transaction):
    router.include_router(_module.router)

__all__ = ["router"]
