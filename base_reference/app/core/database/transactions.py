# 导入用途说明
# sqlalchemy.ext.asyncio.AsyncSession：标注本次要提交的数据库会话。

"""写操作的提交与回滚。

Service 在写操作成功后调用这里提交事务。DAO 只做读写，不在这里提交。
提交失败时先回滚，再把原来的异常抛出去。
"""

from sqlalchemy.ext.asyncio import AsyncSession


async def commit(db: AsyncSession) -> None:
    """提交当前会话里还没落库的写入。

    成功则本次事务结束。失败时先 rollback，撤销尚未提交的改动，再把异常原样抛出。
    """
    try:
        await db.commit()
    except Exception:
        # 提交失败先回滚，避免半成品留在会话里，然后继续抛出。
        await db.rollback()
        raise
