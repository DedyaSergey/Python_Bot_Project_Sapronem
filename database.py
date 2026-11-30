"""Восстановленный database.py.

Оригинальный исходник был случайно удалён, но сохранился скомпилированный
модуль database_compiled.pyc с последними правками (включая дневной лимит
мини-игр и лог админ-действий). Этот файл исполняет его байткод в отдельном
пространстве имён и публикует все функции как обычный модуль database.
"""

import marshal
import os

_PYC_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database_compiled.pyc")

with open(_PYC_PATH, "rb") as _fh:
    _fh.read(16)  # заголовок .pyc: magic, флаги, время и размер исходника
    _code = marshal.load(_fh)

_namespace = {
    "__name__": "database",
    "__file__": _PYC_PATH,
    "__builtins__": __builtins__,
}
exec(_code, _namespace)

globals().update({key: value for key, value in _namespace.items() if not key.startswith("__")})
