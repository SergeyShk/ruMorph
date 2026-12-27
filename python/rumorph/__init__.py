# Морфологический анализатор русского языка (ruMorph)
#
# Copyright (C) 2026
# Автор: Шкарин Сергей <kouki.sergey@gmail.com>
# URL: <https://github.com/SergeyShk/ruMorph>

from ._rumorph import Analysis, Analyzer, FormNotFoundError, __version__

# Типы описания словаря нужны только для аннотаций: модуль typing не грузится при импорте пакета
TYPE_CHECKING = False
if TYPE_CHECKING:
    from ._types import ContextInfo, DictionaryInfo, ParadigmsInfo
else:
    # Тайпчекеры этой функции не видят: опечатки в именах пакета они находят
    def __getattr__(name: str) -> object:
        """
        Типы описания словаря по первому обращению

        Аргументы:
            name (str): Имя атрибута пакета

        Вывод:
            object: Тип

        Исключения:
            AttributeError: Атрибута нет
        """
        if name in ("ContextInfo", "DictionaryInfo", "ParadigmsInfo"):
            from . import _types

            return getattr(_types, name)
        raise AttributeError(f"module 'rumorph' has no attribute {name!r}")


__description__ = """Быстрый морфологический анализатор русского языка на Rust с API для Python.
Требует версию Python 3.11 и выше"""
__author__ = "Шкарин Сергей"
__author_email__ = "kouki.sergey@gmail.com"

__all__ = [
    "Analysis",
    "Analyzer",
    "ContextInfo",
    "DictionaryInfo",
    "FormNotFoundError",
    "ParadigmsInfo",
    "__version__",
]
