"""
У каждой русской страницы документации есть английская с теми же заголовками, якорями и ссылками;
блоки сигнатур страниц совпадают с кодом, а примеры страниц и README дают показанные результаты
"""

import ast
import contextlib
import doctest
import inspect
import io
import json
import math
import re
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import rumorph

ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs"
READMES = [ROOT / "README.md", ROOT / "README.en.md"]
ALL_PAGES = [*READMES, *sorted(DOCS.rglob("*.md"))]
PAGES = [path for path in sorted(DOCS.rglob("*.md")) if not path.name.endswith(".en.md")]
# Блок сигнатуры: ``` {.python .signature} с одним вызовом в одной строке
SIGNATURE = re.compile(r"^``` \{\.python \.signature\}\n(\w+)\((.*)\)\n```$", re.MULTILINE)
# Вкладки «Код» и «Результат»; пример, который не подошел под выражение, находит начало вкладки
CODE_TAB = re.compile(r'=== "(?:Код|Code)"')
EXAMPLES = re.compile(
    CODE_TAB.pattern + r"\n\n    ``` python\n(.*?)    ```\n\n"
    r'=== "(?:Результат|Result)"\n\n    ```\n(.*?)    ```',
    re.DOTALL,
)
# Команда с текстом из echo или printf и ее вывод: блок команды и блок вывода или один блок с `$ `
COMMAND = re.compile(r"^(?:\$ )?((?:echo|printf) [^\n]*\| rumorph[^\n]*)$", re.MULTILINE)
COMMANDS = re.compile(
    COMMAND.pattern + r"\n(?:```\n\n``` ?(\w*)\n)?(.*?)\n(?=\$ |```)", re.MULTILINE | re.DOTALL
)
# Пример с приглашением `>>>`
PROMPTS = re.compile(r"^ *``` ?python\n([^`]*?>>> .*?)^ *```", re.MULTILINE | re.DOTALL)
FRACTION = re.compile(r"\d+\.\d+")
CLASSES = [
    value
    for name in rumorph.__all__
    if isinstance(value := getattr(rumorph, name), type) and not issubclass(value, BaseException)
]


def anchors(text: str) -> set[str]:
    return set(re.findall(r"\{ #([\w-]+) \}", text))


def links(text: str) -> set[str]:
    return set(re.findall(r"\]\(([^)#\s]+\.md)", text))


@pytest.mark.parametrize("page", PAGES, ids=[str(page.relative_to(DOCS)) for page in PAGES])
def test_english_page(page):
    english = page.with_name(page.name[:-3] + ".en.md")
    assert english.is_file(), f"нет английской версии {english.relative_to(DOCS)}"
    russian_text = page.read_text(encoding="utf-8")
    english_text = english.read_text(encoding="utf-8")
    assert anchors(english_text) == anchors(russian_text)
    assert links(english_text) == links(russian_text)
    assert russian_text.count("\n## ") == english_text.count("\n## ")
    assert SIGNATURE.findall(english_text) == SIGNATURE.findall(russian_text)


def test_no_orphan_english_pages():
    english = {path.relative_to(DOCS) for path in DOCS.rglob("*.en.md")}
    assert english == {page.relative_to(DOCS).with_suffix(".en.md") for page in PAGES}


def signature_text(target: object) -> str:
    """Параметры так, как их пишет блок сигнатуры: без self и разделителя позиционных"""
    parts = []
    keyword_only = False
    for param in inspect.signature(target).parameters.values():
        if param.name == "self":
            continue
        if param.kind is param.KEYWORD_ONLY and not keyword_only:
            parts.append("*")
            keyword_only = True
        if param.kind is param.VAR_POSITIONAL:
            parts.append(f"*{param.name}")
            keyword_only = True
        elif param.kind is param.VAR_KEYWORD:
            parts.append(f"**{param.name}")
        elif param.default is param.empty:
            parts.append(param.name)
        else:
            parts.append(f"{param.name}={param.default!r}")
    return ", ".join(parts)


def target(name: str) -> object:
    """Класс пакета или метод одного из его классов"""
    if name in rumorph.__all__:
        return getattr(rumorph, name)
    methods = [vars(cls)[name] for cls in CLASSES if name in vars(cls)]
    assert len(methods) == 1, f"{name}: метод не найден или неоднозначен"
    return methods[0]


def test_signatures_match_the_code():
    found = set()
    for page in PAGES:
        for name, written in SIGNATURE.findall(page.read_text(encoding="utf-8")):
            assert written == signature_text(target(name)), (
                f"{page.relative_to(DOCS)}: {name}({written}) расходится с кодом"
            )
            found.add(name)
    # Сигнатура нужна классу с конструктором и каждому публичному методу
    required = {cls.__name__ for cls in CLASSES if "__new__" in vars(cls)} | {
        name
        for cls in CLASSES
        for name, value in vars(cls).items()
        if callable(value) and not name.startswith("_")
    }
    assert found >= required, f"нет блоков сигнатур: {sorted(required - found)}"


def pages_with(pattern: re.Pattern[str]):
    pages = [page for page in ALL_PAGES if pattern.search(page.read_text(encoding="utf-8"))]
    ids = [str(page.relative_to(ROOT)) for page in pages]
    return pytest.mark.parametrize("page", pages, ids=ids)


def close(found: float | str, shown: float | str) -> bool:
    """Последние цифры вероятностей зависят от процессора"""
    return math.isclose(float(found), float(shown), rel_tol=0, abs_tol=1e-5)


def same(found: str, shown: str) -> bool:
    fractions = zip(FRACTION.findall(found), FRACTION.findall(shown), strict=False)
    return FRACTION.split(found) == FRACTION.split(shown) and all(close(*p) for p in fractions)


def same_json(found: object, shown: object) -> bool:
    """Значение JSON со страницы: из разборов на ней первые"""
    if isinstance(shown, dict):
        if "analyses" in shown:
            found = {**found, "analyses": found["analyses"][: len(shown["analyses"])]}
        return found.keys() == shown.keys() and all(same_json(found[k], shown[k]) for k in shown)
    if isinstance(shown, list):
        return len(found) == len(shown) and all(map(same_json, found, shown))
    return close(found, shown) if isinstance(shown, float) else found == shown


def run(code: str, namespace: dict) -> str:
    """Вывод примера: значение выражения - как в интерактивном интерпретаторе"""
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        for node in ast.parse(code).body:
            exec(compile(ast.Interactive([node]), "<example>", "single"), namespace)
    return output.getvalue()


@pages_with(CODE_TAB)
def test_examples(page):
    text = page.read_text(encoding="utf-8")
    examples = EXAMPLES.findall(text)
    assert len(examples) == len(CODE_TAB.findall(text))
    namespace: dict = {}
    for code, result in examples:
        found = run(textwrap.dedent(code), namespace)
        # Длинные результаты на странице перенесены
        assert same("".join(found.split()), "".join(result.split())), (code, found)


@pages_with(COMMAND)
def test_commands(page):
    text = page.read_text(encoding="utf-8")
    commands = COMMANDS.findall(text)
    assert len(commands) == len(COMMAND.findall(text))
    for command, kind, shown in commands:
        source, sentence, pipe, program, *args = shlex.split(command)
        assert (pipe, program) == ("|", "rumorph"), command
        if source == "printf":
            sentence = sentence.replace("\\t", "\t").replace("\\n", "\n")
        found = subprocess.run(
            [sys.executable, "-m", "rumorph", *args],
            input=sentence.encode(),
            capture_output=True,
            check=True,
        ).stdout.decode()
        if kind == "json":
            assert same_json(json.loads(found), json.loads(shown)), (command, found)
        else:
            assert same(found.strip(), shown), (command, found)


def check_doctest(name: str, text: str) -> int:
    test = doctest.DocTestParser().get_doctest(text, {}, name, None, 0)
    output = io.StringIO()
    runner = doctest.DocTestRunner(optionflags=doctest.NORMALIZE_WHITESPACE)
    failed, attempted = runner.run(test, out=output.write)
    assert failed == 0, output.getvalue()
    return attempted


def test_property_docstring_examples():
    # Методы модуля расширения проверяет сбор doctest в pytest, свойства он не видит
    texts = [
        value.__doc__
        for cls in CLASSES
        for name, value in vars(cls).items()
        if not name.startswith("_") and not callable(value) and value.__doc__
    ]
    assert sum(check_doctest("property", text) for text in texts) > 0


@pages_with(PROMPTS)
def test_prompts(page):
    # Примеры pymorphy3 на странице перехода не выполняются
    blocks = [
        textwrap.dedent(block)
        for block in PROMPTS.findall(page.read_text(encoding="utf-8"))
        if "pymorphy3" not in block
    ]
    assert check_doctest(page.name, "\n".join(blocks)) > 0
