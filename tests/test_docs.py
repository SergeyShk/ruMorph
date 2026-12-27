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
ALL_PAGES = sorted(DOCS.rglob("*.md"))
PAGES = [path for path in ALL_PAGES if not path.name.endswith(".en.md")]
# Блок сигнатуры: ``` {.python .signature} с одним вызовом в одной строке
SIGNATURE = re.compile(r"^``` \{\.python \.signature\}\n(\w+)\((.*)\)\n```$", re.MULTILINE)
# Вкладки «Код» и «Результат»
EXAMPLES = re.compile(
    r'=== "(?:Код|Code)"\n\n    ``` python\n(.*?)    ```\n\n'
    r'=== "(?:Результат|Result)"\n\n    ```\n(.*?)    ```',
    re.DOTALL,
)
# Команда с текстом из echo или printf и ее вывод
COMMANDS = re.compile(
    r"``` bash\n((?:echo|printf) [^\n]*\| rumorph[^\n]*)\n```\n\n``` ?(\w*)\n(.*?)\n```", re.DOTALL
)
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


def every_page(test):
    ids = [str(page.relative_to(DOCS)) for page in ALL_PAGES]
    return pytest.mark.parametrize("page", ALL_PAGES, ids=ids)(test)


def close(found: float | str, shown: float | str) -> bool:
    """Последние цифры вероятностей зависят от процессора"""
    return math.isclose(float(found), float(shown), rel_tol=0, abs_tol=1e-5)


def same(found: str, shown: str) -> bool:
    fractions = zip(FRACTION.findall(found), FRACTION.findall(shown), strict=False)
    return FRACTION.split(found) == FRACTION.split(shown) and all(close(*p) for p in fractions)


def begins(found: object, shown: object) -> bool:
    """Значение JSON со страницы: списки на ней - начало настоящих"""
    if isinstance(shown, dict):
        return found.keys() == shown.keys() and all(begins(found[k], shown[k]) for k in shown)
    if isinstance(shown, list):
        return len(found) >= len(shown) and all(map(begins, found, shown))
    return close(found, shown) if isinstance(shown, float) else found == shown


def run(code: str, namespace: dict) -> str:
    """Вывод примера: значение выражения - как в интерактивном интерпретаторе"""
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        for node in ast.parse(code).body:
            exec(compile(ast.Interactive([node]), "<example>", "single"), namespace)
    return output.getvalue()


@every_page
def test_examples(page):
    namespace: dict = {}
    for code, result in EXAMPLES.findall(page.read_text(encoding="utf-8")):
        found = run(textwrap.dedent(code), namespace)
        # Длинные результаты на странице перенесены
        assert same("".join(found.split()), "".join(result.split())), (code, found)


@every_page
def test_commands(page):
    for command, kind, shown in COMMANDS.findall(page.read_text(encoding="utf-8")):
        source, text, pipe, program, *args = shlex.split(command)
        assert (pipe, program) == ("|", "rumorph"), command
        if source == "printf":
            text = text.replace("\\t", "\t").replace("\\n", "\n")
        found = subprocess.run(
            [sys.executable, "-m", "rumorph", *args],
            input=text.encode(),
            capture_output=True,
            check=True,
        ).stdout.decode()
        if kind == "json":
            assert begins(json.loads(found), json.loads(shown)), (command, found)
        else:
            assert same(found.strip(), shown), (command, found)


def test_pages_have_examples():
    for pattern in (EXAMPLES, COMMANDS):
        assert any(pattern.search(page.read_text(encoding="utf-8")) for page in PAGES)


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


@pytest.mark.parametrize("name", ["README.md", "README.en.md"])
def test_readme_examples(name):
    text = (ROOT / name).read_text(encoding="utf-8")
    blocks = re.findall(r"^```python\n(.*?)^```", text, re.DOTALL | re.MULTILINE)
    assert check_doctest(name, "\n".join(block for block in blocks if ">>>" in block)) > 0
