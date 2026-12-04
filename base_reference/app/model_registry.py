"""Import all ORM model modules so metadata is registered before create_all."""


def import_all() -> None:
    from app.modules.system import models_users as _m_users  # noqa: F401
    from app.modules.system import models_rbac as _m_rbac  # noqa: F401
    from app.ai.memory.short_term import models_chat as _m_chat  # noqa: F401
    from app.ai.memory.short_term import models_memory as _m_memory  # noqa: F401
