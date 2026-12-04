# 导入用途说明
# datetime.datetime、timezone、timedelta：生成北京时间的创建时间和更新时间。
# logging：数据库异常回滚时记下堆栈。异常继续抛出，由全局处理器收成 500。
# sqlalchemy.exc.SQLAlchemyError：在 get_db 中捕获数据库异常并回滚事务。
# sqlalchemy.Integer、DateTime、text：定义公共删除标记、时间字段及数据库默认值。
# sqlalchemy.ext.asyncio.create_async_engine、async_sessionmaker、AsyncSession：异步引擎、会话工厂和会话。
# sqlalchemy.engine.URL：创建数据库连接地址。
# sqlalchemy.orm.DeclarativeBase、Mapped、mapped_column：定义统一模型基类及公共列。
# model（init_db 内部导入）：注册全部表模型，再创建数据库中缺失的表。

"""配置数据库连接、创建异步引擎和会话工厂，提供统一建表入口和 FastAPI 会话依赖。"""

import logging
import os
from datetime import datetime, timezone, timedelta
from sqlalchemy.exc import SQLAlchemyError

from sqlalchemy import Integer, DateTime, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# 加载项目根目录的 .env 文件，数据库连接信息统一从环境变量读取；
# 未找到 .env 或变量未定义时回退到默认值。
from dotenv import load_dotenv

from app.core.logging.sql_logging import register_sql_execution_logging

load_dotenv()

logger = logging.getLogger(__name__)

# 北京时间使用固定东八区，不依赖操作系统时区。
beijing = timezone(timedelta(hours=8))

# 1. 分项填写 MySQL 连接信息，从 .env 读取，缺省时使用团队默认配置。
database_url = URL.create(
    drivername="mysql+asyncmy",  # 数据库使用 mysql，连接驱动使用 asyncmy。
    username=os.getenv("DB_USER", "root"),  # 登录 MySQL 的用户名。
    password=os.getenv("DB_PASSWORD", "123456"),  # 对应用户的密码，原样填写即可，无需手动 URL 编码。
    port=int(os.getenv("DB_PORT", "3306")),  # MySQL 服务端口，使用整数，默认是 3306。
    host=os.getenv("DB_HOST", "127.0.0.1"),  # 数据库服务器地址，127.0.0.1 表示本机。
    database=os.getenv("DB_NAME", "student_system"),  # 要连接的数据库名，与建库 SQL 中的库名一致。
    query={"charset": "utf8mb4"},  # 附加连接参数；charset 指定连接字符集，支持中文和表情。
)


# 2. 创建异步数据库引擎，实际执行 SQL 时才会连接数据库。
engine = create_async_engine(
    database_url,  # 第一个参数是上方创建的连接地址。
    echo=False,  # SQL 日志由 core/sql_logging.py 记录；默认不展开参数。
    pool_pre_ping=True,  # 取出连接前先探测，避开 MySQL 空闲断开后的失效连接。
    pool_recycle=3600,  # 一小时回收连接，短于 MySQL 默认 wait_timeout。
    connect_args={  # 传递给 asyncmy 的连接参数。
        "init_command": "set time_zone = '+08:00'",  # 每次建连后执行此 SQL，将连接时区设为北京时间。
    },
)

# 3. 创建异步会话工厂，每次调用都会得到一个独立会话。
# 绑定上面创建的引擎，所有会话通过它连接数据库。
# expire_on_commit=False：提交后组装响应时读取已加载属性，不再触发刷新查询。
session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)

# 每条 SQL 执行前写入 logs/sql/；是否展开参数见 core/sql_logging.py。
register_sql_execution_logging(engine.sync_engine)


# 4. 定义公共基类，业务模型继承后自动拥有删除标记、创建和更新时间。
# beijing 表示北京时间；lambda 让取时间的动作在写入时执行。
class Base(DeclarativeBase):
    is_deleted: Mapped[int] = mapped_column(
        Integer,  # 字段类型为整数，0 表示已删除，1 表示存在。
        default=1,  # 通过 ORM 插入且未传此字段时，默认存在。
        server_default=text("1"),  # 直接执行 SQL 插入且未传此字段时，也默认存在。
        nullable=False,  # 删除标记不能为空。
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,  # 第一个参数指定数据库字段类型为日期时间。
        #sqlalchemy调用此函数必须零参调用,所以必须要用lambda包一层
        default=lambda: datetime.now(beijing),  # 插入时未指定该字段，就生成当前北京时间。
        server_default=text("current_timestamp"),  # 直接 SQL 插入省略时间时，由数据库补值。
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,  # 第一个参数指定数据库字段类型为日期时间。
        default=lambda: datetime.now(beijing),  # 插入记录时生成初始更新时间。
        server_default=text("current_timestamp"),  # 直接 SQL 插入省略时间时，由数据库补值。
        onupdate=lambda: datetime.now(beijing),  # 更新记录且未指定该字段时，生成新的北京时间。
    )


# 5. 启动时统一创建所有已注册模型的表，各模块禁止自行调用 create_all()。
async def init_db():
    # 导入模型使其注册到统一元数据，再为当前连接创建缺失的表。
    """只补建缺失的表；数据库须提前创建，已有表结构不会自动升级。"""
    from app import model_registry

    model_registry.import_all()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Task input is deliberately not persisted; an interrupted task cannot
        # be replayed blindly after a process restart.
        from sqlalchemy import update
        from app.ai.memory.short_term.models_memory import AiMemoryTask
        await conn.execute(update(AiMemoryTask).where(AiMemoryTask.state == "pending").values(
            state="failed", message="服务重启导致记忆更新中断，请重新发送消息"))
    from app.core.security.security import init_security
    from app.modules.system.repository_rbac import RbacRepository

    init_security()
    db = session_factory()
    try:
        await RbacRepository.bootstrap(db)
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


# 6. 每个请求一个会话。接口不直接 Depends(get_db)，由 service 依赖函数取得。
async def get_db():
    # 每个请求创建独立会话，通过 yield 交给 service，请求结束后关闭。
    """请求结束后关闭会话"""
    # 会话独立于其他请求；事务提交由 service 执行。
    db = session_factory()
    try:
        yield db
    except SQLAlchemyError:
        await db.rollback()
        logger.exception("数据库操作失败")
        raise
    finally:
        # 无论请求成功或出错都释放会话，未提交事务随关闭回滚。
        await db.close()
