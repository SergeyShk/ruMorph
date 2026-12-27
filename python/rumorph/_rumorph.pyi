from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from fractions import Fraction
from os import PathLike
from pathlib import Path
from typing import Literal, Protocol, SupportsIndex, TypeVar, final

from ._types import DictionaryInfo

__all__ = ["Analysis", "Analyzer", "FormNotFoundError", "__version__"]

__version__: str

class FormNotFoundError(LookupError):
    """У лексемы нет формы с запрошенными признаками или формы, согласованной с количеством"""

@final
class Analysis:
    """Разбор словоформы"""

    @property
    def word(self) -> str:
        """Словоформа в написании словаря"""

    @property
    def lemma(self) -> str:
        """Лемма"""

    @property
    def pos(self) -> str:
        """Часть речи UD"""

    @property
    def feats(self) -> dict[str, str]:
        """Признаки UD"""

    @property
    def labels(self) -> frozenset[str]:
        """Пометы OpenCorpora, для которых в UD признака нет"""

    @property
    def prob(self) -> float:
        """Вероятность разбора среди разборов слова"""

    @property
    def source(self) -> Literal["dictionary", "rule", "guess"]:
        """Откуда разбор: словарь, правило или догадка"""

    def forms(self) -> list[Analysis]:
        """Формы лексемы"""

    def inflect(self, *, labels: Iterable[str] | None = None, **feats: str) -> str:
        """Форма слова с заданными признаками"""

    def agree(self, number: SupportsIndex | float | Decimal | Fraction) -> str:
        """Форма слова, согласованная с количеством"""

    def __copy__(self) -> Analysis: ...
    def __deepcopy__(self, _memo: object) -> Analysis: ...

def _analysis(
    analyzer: Analyzer,
    state: tuple[str, str, str, str, str, float, str, tuple[int, int] | None],
) -> Analysis:
    """Восстановление разбора из pickle"""

def _analyzer(
    path: str | PathLike[str] | None, verify: bool = False, words: str | None = None
) -> Analyzer:
    """Восстановление анализатора из pickle"""

def _main(args: list[str]) -> int:
    """Команда `rumorph` с аргументами: код выхода"""

class _Word(Protocol):
    @property
    def index(self) -> int: ...

class _Sentence(Protocol):
    @property
    def words(self) -> Iterable[_Word]: ...

class _Document(Protocol):
    # Документ anyseg.Document или объект с тем же интерфейсом
    def column(self, name: Literal["form"], /) -> Iterable[str]: ...
    @property
    def sentences(self) -> Iterable[_Sentence]: ...
    def set_columns(
        self,
        *,
        lemma: Sequence[str | None],
        upos: Sequence[str | None],
        feats: Sequence[str | None],
    ) -> object: ...

_D = TypeVar("_D", bound=_Document)

@final
class Analyzer:
    """Морфологический анализатор"""

    def __new__(
        cls,
        path: str | PathLike[str] | None = None,
        *,
        verify: bool = False,
        words: Mapping[str, str | Sequence[str]] | None = None,
    ) -> Analyzer: ...
    @property
    def path(self) -> Path:
        """Путь к файлу словаря"""

    @property
    def dictionary_info(self) -> DictionaryInfo:
        """Описание словаря"""

    def analyze(self, word: str) -> list[Analysis]:
        """Разборы словоформы"""

    def analyze_many(self, words: Iterable[str]) -> list[list[Analysis]]:
        """Разборы списка словоформ"""

    def analyze_sentence(
        self, words: Iterable[str], *, line_starts: Iterable[int] | None = None
    ) -> list[list[Analysis]]:
        """Разборы слов предложения с учетом контекста"""

    def annotate(self, document: _D, *, context: bool = True) -> _D:
        """Разбор документа сегментатора anySeg"""

    def lemmatize(self, words: Iterable[str]) -> list[str]:
        """Леммы списка словоформ"""

    def is_known(self, word: str) -> bool:
        """Есть ли словоформа в словаре"""

    def __copy__(self) -> Analyzer: ...
    def __deepcopy__(self, _memo: object) -> Analyzer: ...
