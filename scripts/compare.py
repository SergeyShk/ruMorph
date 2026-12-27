# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = [
#     "pymorphy3==2.0.6",
#     "pymorphy3-dicts-ru==2.4.417150.4580142",
#     "pymystem3==0.2.0",
#     "spacy==3.8.16",
#     "ru-core-news-sm @ https://github.com/explosion/spacy-models/releases/download/ru_core_news_sm-3.8.0/ru_core_news_sm-3.8.0-py3-none-any.whl",
#     "stanza==1.15.0",
#     "slovnet==0.6.0",
#     "navec==0.10.0",
# ]
# ///
"""
Сравнение ruMorph с другими анализаторами: точность на тестовых частях трибанков UD, словоизменение
и скорость

Описание:
    Скачивает тестовые части UD_Russian-SynTagRus, UD_Russian-Taiga и UD_Russian-GSD
    закрепленного релиза UD, модели Slovnet и mystem (с проверкой SHA-256) в каталог данных
    и разбирает эталонные токены каждой системой. Анализаторы без контекста (ruMorph, pymorphy3,
    mystem без снятия омонимии) оцениваются по первому разбору и по лучшему из разборов
    (оракул), теггеры с контекстом (ruMorph с контекстом, spaCy, Stanza, Slovnet) - по своему
    ответу. Части речи
    pymorphy3 и mystem переводятся в UD простой таблицей (`PYMORPHY_POS`, `MYSTEM_POS`), падеж
    и число - тоже; признаки UD целиком сравниваются только у систем с признаками UD.
    Словоизменение - дают ли ruMorph и pymorphy3 по лемме и признакам эталона его форму
    существительного, прилагательного и глагола. Скорость -
    токены в секунду на SynTagRus test без загрузки (лучший из двух прогонов), а для графика -
    полное время с импортом и загрузкой в отдельном процессе на тексте разного объема. Пишет
    таблицы Markdown, results.json в каталог данных (прогон части систем обновляет только их
    результаты) и график SVG. Версии остальных пакетов закреплены в compare.py.lock; ruMorph -
    колесо или версия из `--with`: сборка `--with-editable` отладочная, ее скорость
    не показательна.

Пример использования:
    uv run --with rumorph==X.Y.Z scripts/compare.py build/compare --chart docs/img/speed.svg
    uv run --with dist/rumorph-*.whl scripts/compare.py build/compare --systems rumorph pymorphy3
"""

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import NamedTuple

# Набор, файл, коммит релиза UD 2.19 и SHA-256
DATASETS = {
    "SynTagRus": (
        "UD_Russian-SynTagRus",
        "ru_syntagrus-ud-test.conllu",
        "26a8054a4ec7262af0d962534ee69e3c47218419",
        "ba12a7acbeeeb849bd58187268ba652a429ab076b89af0d2d05c3cb2265708e3",
    ),
    "Taiga": (
        "UD_Russian-Taiga",
        "ru_taiga-ud-test.conllu",
        "25ec1a29bedcb51b8ca48f31b26f2cd8818739db",
        "1f31210b17369074d526d1ccae6d41c0f1c34ddb4868dba4c52b74bb153bd48e",
    ),
    "GSD": (
        "UD_Russian-GSD",
        "ru_gsd-ud-test.conllu",
        "486a9c07204286d630944a905bdf854a6f471f20",
        "f0154fdc5a057de719bee82ae753bce2aba9ec99873d2aff4ae6c55310374c13",
    ),
}
# Файлы моделей и программ: адрес и SHA-256
DOWNLOADS = {
    "navec_news_v1_1B_250K_300d_100q.tar": (
        "https://storage.yandexcloud.net/natasha-navec/packs/navec_news_v1_1B_250K_300d_100q.tar",
        "f07270833d78523edc5781538d67038e95b43975e4a7ae757c693b687f9cbfca",
    ),
    "slovnet_morph_news_v1.tar": (
        "https://storage.yandexcloud.net/natasha-slovnet/packs/slovnet_morph_news_v1.tar",
        "54812762a641c742dbfa9c950c4b53bbb469301983077ed01b9f074643d540d3",
    ),
    "mystem-3.1-macosx.tar.gz": (
        "https://download.cdn.yandex.net/mystem/mystem-3.1-macosx.tar.gz",
        "346e576ada01cc7c63414a9d91f6733bd418f496f073d13a4812aec3628e5693",
    ),
    "mystem-3.1-linux-64bit.tar.gz": (
        "https://download.cdn.yandex.net/mystem/mystem-3.1-linux-64bit.tar.gz",
        "4696f4ea8ce3ecda24ef5e8dfe7e4b16cfa5f1844edfcca31c34d636b73c0a62",
    ),
    "mystem-3.1-win-64bit.zip": (
        "https://download.cdn.yandex.net/mystem/mystem-3.1-win-64bit.zip",
        "03cdbe2c01661eb449e84771817096161203553fca4bca934dc17f1bc9e53bc8",
    ),
}
# Основные признаки UD: их сравнение не зависит от помет, которых нет у других систем
CORE = (
    "Case",
    "Number",
    "Gender",
    "Person",
    "Tense",
    "Aspect",
    "VerbForm",
    "Mood",
    "Voice",
    "Degree",
    "Animacy",
)
# Части речи OpenCorpora в UD; имена собственные - по граммемам `PROPER`
PYMORPHY_POS = {
    "NOUN": "NOUN",
    "ADJF": "ADJ",
    "ADJS": "ADJ",
    "COMP": "ADJ",
    "VERB": "VERB",
    "INFN": "VERB",
    "PRTF": "VERB",
    "PRTS": "VERB",
    "GRND": "VERB",
    "NUMR": "NUM",
    "ADVB": "ADV",
    "NPRO": "PRON",
    "PRED": "ADV",
    "PREP": "ADP",
    "CONJ": "CCONJ",
    "PRCL": "PART",
    "INTJ": "INTJ",
    "LATN": "X",
    "NUMB": "NUM",
    "ROMN": "NUM",
    "PNCT": "PUNCT",
    "UNKN": "X",
}
PYMORPHY_PROPER = {"Name", "Surn", "Patr", "Geox", "Orgn", "Trad"}
PYMORPHY_CASE = {
    "nomn": "Nom",
    "gent": "Gen",
    "gen2": "Gen",
    "datv": "Dat",
    "accs": "Acc",
    "acc2": "Acc",
    "ablt": "Ins",
    "loct": "Loc",
    "loc2": "Loc",
    "voct": "Voc",
}
# Граммемы OpenCorpora для признаков UD запрошенной формы (`form_feats`); наклонение и вид формы
# глагола - в `pymorphy_grammemes`
PYMORPHY_GRAMMEMES = {
    "Case": {
        "Nom": "nomn",
        "Gen": "gent",
        "Dat": "datv",
        "Acc": "accs",
        "Ins": "ablt",
        "Loc": "loct",
    },
    "Number": {"Sing": "sing", "Plur": "plur"},
    "Gender": {"Masc": "masc", "Fem": "femn", "Neut": "neut"},
    "Animacy": {"Anim": "anim", "Inan": "inan"},
    "Tense": {"Past": "past", "Pres": "pres", "Fut": "futr"},
    "Person": {"1": "1per", "2": "2per", "3": "3per"},
    "Voice": {"Act": "actv", "Pass": "pssv"},
}
# Части речи mystem в UD; имена собственные - по граммемам `MYSTEM_PROPER`
MYSTEM_POS = {
    "S": "NOUN",
    "A": "ADJ",
    "V": "VERB",
    "ADV": "ADV",
    "ADVPRO": "ADV",
    "APRO": "DET",
    "ANUM": "ADJ",
    "NUM": "NUM",
    "SPRO": "PRON",
    "PR": "ADP",
    "CONJ": "CCONJ",
    "PART": "PART",
    "INTJ": "INTJ",
    "COM": "X",
}
MYSTEM_PROPER = {"имя", "фам", "отч", "гео"}
MYSTEM_CASE = {
    "им": "Nom",
    "род": "Gen",
    "парт": "Gen",
    "дат": "Dat",
    "вин": "Acc",
    "твор": "Ins",
    "пр": "Loc",
    "местн": "Loc",
    "зват": "Voc",
}
NUMBER = {"sing": "Sing", "plur": "Plur", "ед": "Sing", "мн": "Plur"}
# Процессоры Stanza: токены даны, нужны часть речи, признаки и лемма
STANZA_PROCESSORS = "tokenize,pos,lemma"
# Словоизменение: слова из русских букв, глаголы с леммой-инфинитивом; части речи, которые
# анализаторы делят по-разному
RUSSIAN = re.compile(r"[а-яё]+(-[а-яё]+)*")
INFINITIVE = re.compile(r"(ть|ти|чь)(ся|сь)?$")
REFLEXIVE = re.compile(r"с[яь]$")
SAME_LEXEME = ({"NOUN", "PROPN"}, {"VERB", "AUX"}, {"ADJ", "DET"})
# Объем текста для графика скорости, токенов
SIZES = (10, 100, 1_000, 10_000, 100_000)


@dataclass
class Token:
    word: str
    lemma: str
    pos: str
    feats: dict[str, str]


# Разбор токена: лемма (у Slovnet ее нет), часть речи UD и признаки UD
Candidate = tuple[str | None, str, dict[str, str]]


def download(url: str, path: Path, digest: str) -> Path:
    """
    Скачивание файла с проверкой контрольной суммы

    Аргументы:
        url (str): Адрес файла
        path (Path): Куда сохранить
        digest (str): SHA-256 файла

    Вывод:
        Path: Путь к файлу

    Исключения:
        ValueError: Если контрольная сумма не совпадает
    """
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
        return path
    with urllib.request.urlopen(url, timeout=300) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{url}: контрольная сумма не совпадает")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def sentences(path: Path) -> list[list[Token]]:
    """
    Предложения CoNLL-U без многословных токенов и пустых узлов

    Аргументы:
        path (Path): Файл CoNLL-U

    Вывод:
        list[list[Token]]: Предложения
    """
    result: list[list[Token]] = [[]]
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            if result[-1]:
                result.append([])
            continue
        cols = line.split("\t")
        if line.startswith("#") or "-" in cols[0] or "." in cols[0]:
            continue
        feats = dict(f.split("=", 1) for f in cols[5].split("|")) if cols[5] != "_" else {}
        result[-1].append(Token(cols[1], cols[2], cols[3], feats))
    return [sentence for sentence in result if sentence]


def mystem_path(data: Path) -> Path:
    """
    Путь к программе mystem в каталоге данных

    Аргументы:
        data (Path): Каталог данных

    Вывод:
        Path: Путь к программе
    """
    return data / "mystem" / ("mystem.exe" if sys.platform == "win32" else "mystem")


def prepare(name: str, data: Path) -> None:
    """
    Модели и программы системы в каталоге данных - до замеров: архивы скачиваются по HTTPS
    с проверкой SHA-256

    Аргументы:
        name (str): Имя системы
        data (Path): Каталог данных
    """
    if name == "mystem" and not mystem_path(data).exists():
        archive = {
            "darwin": "mystem-3.1-macosx.tar.gz",
            "linux": "mystem-3.1-linux-64bit.tar.gz",
            "win32": "mystem-3.1-win-64bit.zip",
        }[sys.platform]
        packed = download(DOWNLOADS[archive][0], data / archive, DOWNLOADS[archive][1])
        binary = mystem_path(data)
        binary.parent.mkdir(parents=True, exist_ok=True)
        if archive.endswith(".zip"):
            with zipfile.ZipFile(packed) as files:
                files.extract(binary.name, binary.parent)
        else:
            with tarfile.open(packed) as files:
                files.extract(binary.name, binary.parent, filter="data")
        binary.chmod(0o755)
    if name == "slovnet":
        for file in ("navec_news_v1_1B_250K_300d_100q.tar", "slovnet_morph_news_v1.tar"):
            download(DOWNLOADS[file][0], data / file, DOWNLOADS[file][1])
    if name == "stanza":
        import stanza

        directory = str(data / "stanza")
        stanza.download("ru", model_dir=directory, processors=STANZA_PROCESSORS, verbose=False)


Analyze = Callable[[list[list[str]]], object]
Convert = Callable[[list[list[str]], object], list[list[list[Candidate]]]]


class System(NamedTuple):
    """Разбор предложений системой своим API, перевод его ответа в разборы и вызов для замера
    скорости, если он другой"""

    analyze: Analyze
    convert: Convert
    timed: Analyze | None = None


def rumorph_system(data: Path) -> System:
    """ruMorph: все разборы токена по убыванию вероятности"""
    from rumorph import Analyzer

    morph = Analyzer()

    def convert(text: list[list[str]], found: object) -> list[list[list[Candidate]]]:
        analyses = iter(found)
        return [
            [[(a.lemma, a.pos, dict(a.feats)) for a in next(analyses)] for _ in s] for s in text
        ]

    return System(lambda text: morph.analyze_many([w for s in text for w in s]), convert)


def rumorph_context_system(data: Path) -> System:
    """ruMorph с контекстом: разборы токенов предложения, первый - выбранный моделью"""
    from rumorph import Analyzer

    morph = Analyzer()

    def convert(text: list[list[str]], found: object) -> list[list[list[Candidate]]]:
        return [
            [[(a.lemma, a.pos, dict(a.feats)) for a in analyses] for analyses in sentence]
            for sentence in found
        ]

    return System(lambda text: [morph.analyze_sentence(s) for s in text], convert)


def pymorphy_pos(tag) -> str:
    """Часть речи UD по тегу pymorphy3"""
    # У токенов без части речи («NUMB,intg», «LATN») - первая граммема записи тега
    pos = PYMORPHY_POS.get(tag.POS or str(tag).split(",")[0].split(" ")[0], "X")
    if pos == "NOUN" and tag.grammemes & PYMORPHY_PROPER:
        return "PROPN"
    # Местоименное прилагательное («который», «этот») - DET, как APRO у mystem
    return "DET" if pos == "ADJ" and "Apro" in tag.grammemes else pos


def pymorphy_system(data: Path) -> System:
    """pymorphy3: все разборы токена, часть речи, падеж и число - по таблицам"""
    import pymorphy3

    morph = pymorphy3.MorphAnalyzer()

    def candidate(parse) -> Candidate:
        tag = parse.tag
        feats = {}
        if tag.case in PYMORPHY_CASE:
            feats["Case"] = PYMORPHY_CASE[tag.case]
        if tag.number in NUMBER:
            feats["Number"] = NUMBER[tag.number]
        return parse.normal_form, pymorphy_pos(tag), feats

    def convert(text: list[list[str]], found: object) -> list[list[list[Candidate]]]:
        return [[[candidate(p) for p in parses] for parses in s] for s in found]

    return System(lambda text: [[morph.parse(word) for word in s] for s in text], convert)


def mystem_candidates(word: str, items: list[dict]) -> list[Candidate]:
    """Разборы mystem одного токена: каждый вариант словоизменения - отдельный разбор"""
    result: list[Candidate] = []
    for item in items:
        for analysis in item.get("analysis", []):
            lexical, _, inflection = analysis.get("gr", "").partition("=")
            grammemes = lexical.split(",")
            pos = MYSTEM_POS.get(grammemes[0], "X")
            if pos == "NOUN" and MYSTEM_PROPER & set(grammemes):
                pos = "PROPN"
            # Варианты словоизменения: «(вин,ед|им,ед)»
            for variant in inflection.strip("()").split("|"):
                feats = {}
                for mark in set(variant.split(",")) | set(grammemes):
                    if mark in MYSTEM_CASE:
                        feats["Case"] = MYSTEM_CASE[mark]
                    if mark in NUMBER:
                        feats["Number"] = NUMBER[mark]
                result.append((analysis["lex"], pos, feats))
    # Без разбора (числа, знаки, латиница) - токен как есть
    return result or [(word.lower(), "X", {})]


def mystem_system(data: Path) -> System:
    """mystem без снятия омонимии: все разборы токена, разобранного отдельно; скорость - на
    предложениях целиком: по одному слову замер мерил бы обмен с программой"""
    from pymystem3 import Mystem

    mystem = Mystem(mystem_bin=str(mystem_path(data)), disambiguation=False, entire_input=False)

    def convert(text: list[list[str]], found: object) -> list[list[list[Candidate]]]:
        return [
            [mystem_candidates(word, items) for word, items in zip(s, f, strict=True)]
            for s, f in zip(text, found, strict=True)
        ]

    return System(
        lambda text: [[mystem.analyze(word) for word in s] for s in text],
        convert,
        lambda text: [mystem.analyze(" ".join(s)) for s in text],
    )


def spacy_system(data: Path) -> System:
    """spaCy ru_core_news_sm: теггер и лемматизатор на эталонных токенах"""
    import spacy
    from spacy.tokens import Doc

    nlp = spacy.load("ru_core_news_sm", exclude=["parser", "ner", "attribute_ruler"])

    def analyze(text: list[list[str]]) -> object:
        return list(nlp.pipe(Doc(nlp.vocab, words=sentence) for sentence in text))

    def convert(text: list[list[str]], docs: object) -> list[list[list[Candidate]]]:
        return [[[(t.lemma_, t.pos_, ud_feats(t.morph.to_dict()))] for t in doc] for doc in docs]

    return System(analyze, convert)


def ud_feats(feats: dict[str, str]) -> dict[str, str]:
    """Признаки spaCy в записи UD: лицо у ru_core_news - словом («First»), в UD - цифрой"""
    person = {"First": "1", "Second": "2", "Third": "3"}
    return {
        name: person.get(value, value) if name == "Person" else value
        for name, value in feats.items()
    }


def stanza_system(data: Path) -> System:
    """Stanza: теггер и лемматизатор модели по умолчанию на эталонных токенах"""
    import stanza

    nlp = stanza.Pipeline(
        "ru",
        dir=str(data / "stanza"),
        processors=STANZA_PROCESSORS,
        tokenize_pretokenized=True,
        download_method=None,
        use_gpu=False,
        verbose=False,
    )

    def feats(word) -> dict[str, str]:
        return dict(f.split("=", 1) for f in (word.feats or "").split("|") if f)

    def convert(text: list[list[str]], doc: object) -> list[list[list[Candidate]]]:
        return [[[(w.lemma, w.upos, feats(w))] for w in s.words] for s in doc.sentences]

    return System(nlp, convert)


def slovnet_system(data: Path) -> System:
    """Slovnet, морфология Natasha: часть речи и признаки, без лемм"""
    from navec import Navec
    from slovnet import Morph

    morph = Morph.load(str(data / "slovnet_morph_news_v1.tar"), batch_size=32)
    morph.navec(Navec.load(str(data / "navec_news_v1_1B_250K_300d_100q.tar")))

    def candidate(tag: str) -> Candidate:
        pos, *feats = tag.split("|")
        return None, pos, dict(f.split("=", 1) for f in feats if "=" in f)

    def convert(text: list[list[str]], markups: object) -> list[list[list[Candidate]]]:
        return [[[candidate(t.tag)] for t in m.tokens] for m in markups]

    return System(lambda text: list(morph.map(text)), convert)


SYSTEMS = {
    "rumorph": rumorph_system,
    "rumorph-context": rumorph_context_system,
    "pymorphy3": pymorphy_system,
    "mystem": mystem_system,
    "spacy": spacy_system,
    "stanza": stanza_system,
    "slovnet": slovnet_system,
}


CONTEXT_FREE = ("rumorph", "pymorphy3", "mystem")
UD_SYSTEMS = ("rumorph", "rumorph-context", "spacy", "stanza", "slovnet")
CONTEXTUAL = ("rumorph-context", "spacy", "stanza", "slovnet")
TITLES = {
    "rumorph": "ruMorph",
    "rumorph-context": "ruMorph с контекстом",
    "pymorphy3": "pymorphy3",
    "mystem": "mystem",
    "spacy": "spaCy ru_core_news_sm",
    "stanza": "Stanza",
    "slovnet": "Slovnet (Natasha)",
}


TITLES_EN = {**TITLES, "rumorph-context": "ruMorph in context"}


def norm(lemma: str) -> str:
    return lemma.lower().replace("ё", "е")


def check(token: Token, candidate: Candidate) -> dict[str, bool]:
    """
    Верные ответы разбора токена по метрикам

    Аргументы:
        token (Token): Эталонный токен
        candidate (Candidate): Разбор

    Вывод:
        dict[str, bool]: Метрика - верна ли
    """
    lemma, pos, feats = candidate
    core = {k: v for k, v in feats.items() if k in CORE}
    gold = {k: v for k, v in token.feats.items() if k in CORE}
    lemma_ok = lemma is not None and norm(lemma) == norm(token.lemma)
    return {
        "lemma": lemma_ok,
        "pos": pos == token.pos,
        "pos+lemma": lemma_ok and pos == token.pos,
        "case": feats.get("Case") == token.feats.get("Case"),
        "number": feats.get("Number") == token.feats.get("Number"),
        "feats": core == gold,
        "all": lemma_ok and pos == token.pos and core == gold,
    }


def scores(
    gold: list[list[Token]], found: list[list[list[Candidate]]], ud: bool
) -> dict[str, float | None]:
    """
    Доли верных ответов первого разбора и оракула, без знаков препинания

    Аргументы:
        gold (list[list[Token]]): Эталонные предложения
        found (list[list[list[Candidate]]]): Разборы токенов
        ud (bool): Признаки системы - признаки UD: иначе сравниваются только падеж и число

    Вывод:
        dict[str, float | None]: Метрика - доля в процентах; `None`, если система ее не дает
    """
    hits: dict[str, int] = {}
    total = 0
    lemmas = all(c[0] is not None for s in found for t in s for c in t[:1])
    for sentence, analyses in zip(gold, found, strict=True):
        for token, candidates in zip(sentence, analyses, strict=True):
            if token.pos == "PUNCT":
                continue
            total += 1
            for key, ok in check(token, candidates[0]).items():
                hits[key] = hits.get(key, 0) + ok
            oracle = any(check(token, candidate)["pos+lemma"] for candidate in candidates)
            hits["oracle"] = hits.get("oracle", 0) + oracle
    result: dict[str, float | None] = {key: 100 * value / total for key, value in hits.items()}
    if not lemmas:
        for key in ("lemma", "pos+lemma", "all", "oracle"):
            result[key] = None
    if not ud:
        result["feats"] = result["all"] = None
    return result


def form_feats(token: Token) -> dict[str, str] | None:
    """
    Признаки, которые задают форму слова среди форм лексемы

    Аргументы:
        token (Token): Эталонный токен

    Вывод:
        dict[str, str] | None: Признаки UD; `None`, если слово не изменяется или это форма леммы:
            именительный падеж единственного числа (у прилагательного - мужского рода), инфинитив
    """
    feats, lemma = token.feats, token.lemma.lower()

    def pick(*names: str) -> dict[str, str]:
        return {name: feats[name] for name in names if name in feats}

    def agreement() -> dict[str, str]:
        """Признаки прилагательного и причастия: род - в единственном числе, одушевленность -
        в винительном падеже мужского рода и множественного числа, у кратких форм падежа нет (GSD
        его пишет)"""
        singular = feats.get("Number") == "Sing"
        gender = ("Gender",) if singular else ()
        if "Variant" in feats:
            return pick("Variant", "Number", *gender)
        animate = feats.get("Case") == "Acc" and not (singular and feats.get("Gender") != "Masc")
        return pick("Case", "Number", *gender, *(("Animacy",) if animate else ()))

    if feats.get("Case", "Nom") not in PYMORPHY_GRAMMEMES["Case"]:
        return None
    if token.pos in ("NOUN", "PROPN"):
        ask = pick("Case", "Number")
        return ask if len(ask) == 2 and ask != {"Case": "Nom", "Number": "Sing"} else None
    if token.pos == "ADJ":
        if feats.get("Degree") == "Cmp":
            return {"Degree": "Cmp"}
        ask = agreement()
        base = {"Case": "Nom", "Number": "Sing", "Gender": "Masc"}
        return ask if "Number" in ask and ask != base else None
    if token.pos not in ("VERB", "AUX") or not INFINITIVE.search(lemma):
        return None
    form = feats.get("VerbForm")
    if form == "Conv":
        return pick("VerbForm", "Tense")
    if form == "Part":
        # У возвратного глагола залог один, но в трибанках он помечен по-разному
        voice = ("Voice",) if feats.get("Voice") in ("Act", "Pass") else ()
        voice = () if REFLEXIVE.search(lemma) else voice
        return pick("VerbForm", "Tense", *voice) | agreement()
    if form != "Fin":
        return None
    if feats.get("Mood") == "Imp":
        return pick("VerbForm", "Mood", "Number", "Person")
    if feats.get("Tense") == "Past":
        gender = ("Gender",) if feats.get("Number") == "Sing" else ()
        return pick("VerbForm", "Mood", "Tense", "Number", *gender)
    ask = pick("VerbForm", "Mood", "Tense", "Number", "Person")
    # В SynTagRus «будет» - настоящее время, как «есть»
    future = lemma == "быть" and token.word.lower().startswith("буд")
    return ask | {"Tense": "Fut"} if future else ask


def inflection_tasks(text: list[list[Token]]) -> list[tuple[str, str, dict[str, str], str]]:
    """
    Задачи словоизменения: изменяемые слова (`form_feats`) из русских букв без опечаток и форм
    страдательного залога на -ся с леммой без него («строится» - «строить»): `inflect`
    невозвратного глагола их не дает ни у одной из систем. Сокращения с полной леммой («млн» -
    «миллион») остаются: признаков, по которым их можно отсеять, в трибанках нет

    Аргументы:
        text (list[list[Token]]): Эталонные предложения

    Вывод:
        list[tuple[str, str, dict[str, str], str]]: Лемма, часть речи, признаки формы и форма
    """
    result = []
    for token in (token for sentence in text for token in sentence):
        lemma, form = token.lemma.lower(), token.word.lower()
        ask = form_feats(token)
        if not ask or "Typo" in token.feats:
            continue
        if not RUSSIAN.fullmatch(lemma) or not RUSSIAN.fullmatch(form):
            continue
        passive = token.feats.get("Voice") == "Pass"
        if passive and REFLEXIVE.search(form) and not REFLEXIVE.search(lemma):
            continue
        result.append((lemma, token.pos, ask, form))
    return result


# Форма слова по лемме, части речи и признакам; `None`, если системе она неизвестна
Inflect = Callable[[str, str, dict[str, str]], str | None]


def lexemes(candidates: list[tuple[str, str, object]], lemma: str, pos: str) -> list:
    """Разборы слова-леммы той же или близкой части речи: сначала те, у которых оно и есть лемма,
    затем - той же части речи"""
    near = next((group for group in SAME_LEXEME if pos in group), {pos})
    found = [c for c in candidates if c[1] in near]
    found.sort(key=lambda c: (norm(c[0]) != norm(lemma), c[1] != pos))
    return [value for _, _, value in found]


def rumorph_inflector() -> Inflect:
    """ruMorph: `inflect` первого разбора леммы, у которого есть форма"""
    from rumorph import Analyzer, FormNotFoundError

    morph = Analyzer()

    def inflect(lemma: str, pos: str, feats: dict[str, str]) -> str | None:
        for lexeme in lexemes([(a.lemma, a.pos, a) for a in morph.analyze(lemma)], lemma, pos):
            with contextlib.suppress(FormNotFoundError):
                return lexeme.inflect(**feats)
        return None

    return inflect


def pymorphy_grammemes(feats: dict[str, str]) -> set[str]:
    """Признаки формы граммемами OpenCorpora"""
    result = {
        PYMORPHY_GRAMMEMES[name][value]
        for name, value in feats.items()
        if name in PYMORPHY_GRAMMEMES
    }
    short = "Variant" in feats
    form = feats.get("VerbForm")
    if form == "Part":
        result.add("PRTS" if short else "PRTF")
    elif form == "Conv":
        result.add("GRND")
    elif form == "Fin":
        if feats["Mood"] == "Imp":
            # Лица у повелительных форм нет: «пойди» - `excl`, «пойдем» - `incl`
            who = "incl" if feats.get("Person") == "1" else "excl"
            result = result - {"1per", "2per"} | {"impr", who}
        result.add("VERB")
    elif short:
        result.add("ADJS")
    elif feats.get("Degree") == "Cmp":
        result.add("COMP")
    return result


def pymorphy_inflector() -> Inflect:
    """pymorphy3: `inflect` первого разбора леммы, у которого есть форма"""
    import pymorphy3

    morph = pymorphy3.MorphAnalyzer()

    def inflect(lemma: str, pos: str, feats: dict[str, str]) -> str | None:
        candidates = [(p.normal_form, pymorphy_pos(p.tag), p) for p in morph.parse(lemma)]
        grammemes = pymorphy_grammemes(feats)
        # У форм безличного глагола лица нет: «хочется»
        forms = (
            lexeme.inflect(grammemes - {"3per"} if "Impe" in lexeme.tag else grammemes)
            for lexeme in lexemes(candidates, lemma, pos)
        )
        return next((form.word for form in forms if form), None)

    return inflect


INFLECTORS = {"rumorph": rumorph_inflector, "pymorphy3": pymorphy_inflector}


def inflection(name: str, gold: dict[str, list[list[Token]]]) -> dict[str, float]:
    """
    Доля слов, форму которых система дает по лемме и признакам эталона

    Аргументы:
        name (str): Система
        gold (dict[str, list[list[Token]]]): Набор - эталонные предложения

    Вывод:
        dict[str, float]: Набор - доля в процентах
    """
    inflect = INFLECTORS[name]()
    result = {}
    for dataset, text in gold.items():
        tasks = inflection_tasks(text)
        hits = sum(norm(inflect(*task) or "") == norm(form) for *task, form in tasks)
        result[dataset] = 100 * hits / len(tasks)
    return result


def speed_run(name: str, data: Path, size: int) -> None:
    """
    Замер в чистом процессе: время импорта и загрузки системы, первого разбора первых `size`
    токенов SynTagRus test (0 - всех) и лучшего из двух разборов

    Аргументы:
        name (str): Имя системы
        data (Path): Каталог данных
        size (int): Число токенов
    """
    text: list[list[str]] = []
    count = 0
    for sentence in sentences(data / DATASETS["SynTagRus"][1]):
        words = [token.word for token in sentence][: size - count if size else None]
        text.append(words)
        count += len(words)
        if size and count >= size:
            break
    start = time.perf_counter()
    system = SYSTEMS[name](data)
    analyze = system.timed or system.analyze
    loaded = time.perf_counter()
    analyze(text)
    first = time.perf_counter()
    analyze(text)
    best = min(first - loaded, time.perf_counter() - first)
    result = {"tokens": count, "load": loaded - start, "first": first - loaded, "best": best}
    print(json.dumps(result))


def measure(name: str, data: Path, size: int) -> dict[str, float]:
    """
    Замер `speed_run` в отдельном процессе

    Аргументы:
        name (str): Имя системы
        data (Path): Каталог данных
        size (int): Число токенов, 0 - все

    Вывод:
        dict[str, float]: Токены и время в секундах
    """
    run = subprocess.run(
        [sys.executable, __file__, str(data), "--speed-run", name, str(size)],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONWARNINGS": "ignore"},
    )
    return json.loads(run.stdout.strip().splitlines()[-1])


def chart(curves: dict[str, list[tuple[int, float]]], path: Path, english: bool = False) -> None:
    """
    График SVG: время разбора текста с загрузкой от объема текста, обе оси логарифмические

    Аргументы:
        curves (dict[str, list[tuple[int, float]]]): Система - точки «токенов, секунд»
        path (Path): Файл SVG
        english (bool): Подписи и числа по-английски
    """
    width, height, left, right, top, bottom = 780, 420, 70, 240, 20, 50
    xs = [x for points in curves.values() for x, _ in points]
    ys = [y for points in curves.values() for _, y in points]
    x_range = (math.log10(min(xs)), math.log10(max(xs)))
    y_range = (math.floor(math.log10(min(ys))), math.ceil(math.log10(max(ys))))
    plot = (width - left - right, height - top - bottom)

    def to_x(value: float) -> float:
        return left + (math.log10(value) - x_range[0]) / (x_range[1] - x_range[0]) * plot[0]

    def to_y(value: float) -> float:
        share = (math.log10(value) - y_range[0]) / (y_range[1] - y_range[0])
        return height - bottom - share * plot[1]

    def number(value: float) -> str:
        text = f"{value:,}" if value >= 1 else f"{value:.{-math.floor(math.log10(value))}f}"
        return text if english else text.replace(",", " ").replace(".", ",")

    colors = ["#1e88e5", "#e53935", "#43a047", "#fb8c00", "#8e24aa", "#00acc1", "#3949ab"]
    style = 'font-family="sans-serif" font-size="13" fill="#888"'
    grid = 'stroke="#888" stroke-opacity="0.3"'
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}">'
    ]
    for power in range(y_range[0], y_range[1] + 1):
        y = to_y(10**power)
        value = number(10**power if power >= 0 else 10.0**power)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" {grid}/>')
        parts.append(
            f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" {style}>{value}</text>'
        )
    for size in sorted(set(xs)):
        x = to_x(size)
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{height - bottom}" {grid}/>')
        y = height - bottom + 18
        parts.append(
            f'<text x="{x:.1f}" y="{y}" text-anchor="middle" {style}>{number(size)}</text>'
        )
    tokens, seconds = ("tokens", "seconds") if english else ("токенов", "секунд")
    middle = (top + height - bottom) / 2
    parts.append(
        f'<text x="{left + plot[0] / 2}" y="{height - 8}" text-anchor="middle" {style}>{tokens}</text>'
    )
    parts.append(
        f'<text x="16" y="{middle}" transform="rotate(-90 16 {middle})" '
        f'text-anchor="middle" {style}>{seconds}</text>'
    )
    for index, (name, points) in enumerate(curves.items()):
        color = colors[index % len(colors)]
        line = " ".join(f"{to_x(x):.1f},{to_y(y):.1f}" for x, y in points)
        parts.append(
            f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="2.5"/>'
        )
        for x, y in points:
            parts.append(f'<circle cx="{to_x(x):.1f}" cy="{to_y(y):.1f}" r="3.5" fill="{color}"/>')
        y = top + 14 + index * 22
        x = width - right + 16
        parts.append(
            f'<line x1="{x}" y1="{y - 4}" x2="{x + 24}" y2="{y - 4}" stroke="{color}" stroke-width="2.5"/>'
        )
        title = (TITLES_EN if english else TITLES)[name]
        parts.append(f'<text x="{x + 32}" y="{y}" {style}>{title}</text>')
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def table(results: dict, names: list[str], keys: list[tuple[str, str]]) -> Iterator[str]:
    """
    Строки таблицы Markdown: системы по строкам, метрики по наборам по столбцам

    Аргументы:
        results (dict): Метрики систем по наборам
        names (list[str]): Системы
        keys (list[tuple[str, str]]): Метрики и их заголовки
    """
    header = ["Система"] + [f"{title}, {dataset}" for dataset in DATASETS for _, title in keys]
    yield "| " + " | ".join(header) + " |"
    yield "| " + " | ".join(":--" for _ in header) + " |"
    for name in names:
        cells = [TITLES[name]]
        for dataset in DATASETS:
            for key, _ in keys:
                value = results[name]["quality"][dataset].get(key)
                cells.append("-" if value is None else f"{value:.1f}".replace(".", ","))
        yield "| " + " | ".join(cells) + " |"


def evaluate(systems: list[str], data: Path) -> dict:
    """
    Точность, словоизменение систем на трех наборах и их скорость

    Аргументы:
        systems (list[str]): Системы
        data (Path): Каталог данных

    Вывод:
        dict: Метрики качества и словоизменение по наборам, токены в секунду и время на тексте
            разного объема
    """
    gold = {}
    for dataset, (treebank, name, commit, digest) in DATASETS.items():
        url = f"https://raw.githubusercontent.com/UniversalDependencies/{treebank}/{commit}/{name}"
        gold[dataset] = sentences(download(url, data / name, digest))
    results: dict = {}
    for name in systems:
        prepare(name, data)
        analyze, convert, _ = SYSTEMS[name](data)
        quality = {}
        for dataset, text in gold.items():
            words = [[token.word for token in sentence] for sentence in text]
            quality[dataset] = scores(text, convert(words, analyze(words)), name in UD_SYSTEMS)
        # Время с загрузкой на тексте разного объема и скорость без загрузки - в чистом процессе
        curve = []
        for size in SIZES:
            run = measure(name, data, size)
            curve.append((size, run["load"] + run["first"]))
        full = measure(name, data, 0)
        speed = full["tokens"] / full["best"]
        results[name] = {"quality": quality, "speed": speed, "curve": curve}
        if name in INFLECTORS:
            results[name]["inflection"] = inflection(name, gold)
        print(f"{TITLES[name]}: {speed:,.0f} токенов/с", file=sys.stderr)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("data", type=Path, help="каталог данных")
    parser.add_argument(
        "--systems",
        nargs="+",
        default=list(CONTEXT_FREE + CONTEXTUAL),
        choices=CONTEXT_FREE + CONTEXTUAL,
    )
    parser.add_argument(
        "--chart", type=Path, help="файл графика SVG; рядом - английский вариант с .en.svg"
    )
    parser.add_argument(
        "--report", action="store_true", help="таблицы и график из results.json без замеров"
    )
    parser.add_argument("--speed-run", nargs=2, metavar=("SYSTEM", "SIZE"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    data: Path = args.data
    if args.speed_run:
        speed_run(args.speed_run[0], data, int(args.speed_run[1]))
        return
    saved = data / "results.json"
    if args.report:
        results = json.loads(saved.read_text(encoding="utf-8"))
    else:
        # Прогон части систем обновляет только их результаты
        results = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
        results |= evaluate(args.systems, data)
        # Версии Python и пакетов окружения - для описания замера
        packages = ["rumorph", "pymorphy3", "pymorphy3-dicts-ru", "pymystem3", "spacy"]
        packages += ["ru-core-news-sm", "stanza", "torch", "slovnet", "navec"]
        used = data / "environment.json"
        environment = json.loads(used.read_text(encoding="utf-8")) if used.exists() else {}
        environment["python"] = sys.version.split()[0]
        for package in packages:
            # В lock-файле нет ruMorph: при прогоне других систем он может быть не установлен
            with contextlib.suppress(metadata.PackageNotFoundError):
                environment[package] = metadata.version(package)
        used.write_text(json.dumps(environment, indent=2), encoding="utf-8")
        saved.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    free = [name for name in CONTEXT_FREE if name in results]
    contextual = [name for name in CONTEXTUAL if name in results]
    print("## Без контекста\n")
    print(
        "\n".join(
            table(results, free, [("pos+lemma", "часть речи и лемма"), ("oracle", "оракул")])
        )
    )
    print("\n## С контекстом\n")
    print(
        "\n".join(
            table(
                results,
                contextual,
                [("pos", "часть речи"), ("lemma", "лемма"), ("feats", "признаки")],
            )
        )
    )
    print("\n## Подробно\n")
    keys = [
        ("lemma", "лемма"),
        ("pos", "часть речи"),
        ("case", "падеж"),
        ("number", "число"),
        ("feats", "признаки"),
        ("all", "все вместе"),
    ]
    for dataset in DATASETS:
        print(f"\n### {dataset}\n")
        print("| Система | " + " | ".join(title for _, title in keys) + " |")
        print("| :-- | " + " | ".join(":--" for _ in keys) + " |")
        for name in results:
            values = [results[name]["quality"][dataset].get(key) for key, _ in keys]
            cells = ["-" if v is None else f"{v:.1f}".replace(".", ",") for v in values]
            print(f"| {TITLES[name]} | " + " | ".join(cells) + " |")
    print("\n## Словоизменение\n")
    print("| Система | " + " | ".join(DATASETS) + " |")
    print("| :-- | " + " | ".join(":--" for _ in DATASETS) + " |")
    for name in (name for name in results if "inflection" in results[name]):
        shares = [f"{results[name]['inflection'][dataset]:.1f}" for dataset in DATASETS]
        print(f"| {TITLES[name]} | " + " | ".join(shares).replace(".", ",") + " |")
    print("\n## Скорость\n")
    sizes = " | ".join(f"{size:,}".replace(",", " ") for size in SIZES)
    print(f"| Система | токенов/с | {sizes} |")
    print("| :-- | :-- | " + " | ".join(":--" for _ in SIZES) + " |")
    for name, result in results.items():
        times = " | ".join(f"{seconds:.3g}".replace(".", ",") for _, seconds in result["curve"])
        speed = f"{result['speed']:,.0f}".replace(",", " ")
        print(f"| {TITLES[name]} | {speed} | {times} |")
    if args.chart:
        curves = {name: result["curve"] for name, result in results.items()}
        chart(curves, args.chart)
        chart(curves, args.chart.with_suffix(".en.svg"), english=True)


if __name__ == "__main__":
    main()
